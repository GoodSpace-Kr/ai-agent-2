"""Versioned, append-only Live decisions. Raw mappings stay compatible with Spring."""

from datetime import datetime, timezone
from itertools import groupby

from app import database
from app.forecast import forecast
from research.overnight import DELTA_POLICY, LIVE_RUN
from scripts.novelty import KEY, decide_change, record, snapshot, tied_conflicts


def clock():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def save_changes(conn, changes, decided_at):
    conn.execute(
        """INSERT INTO agent2.novelty_runs(run_id,timeline,config)
           VALUES (%s,'live',jsonb_build_object('score_policy',%s::text))
           ON CONFLICT DO NOTHING""",
        (LIVE_RUN, DELTA_POLICY),
    )
    for row, judgment, change in changes:
        record(conn, LIVE_RUN, row, judgment, change, decided_at=decided_at)


def compare_bucket(conn, rows):
    held = tied_conflicts(rows)
    peers = []
    for row in sorted(rows, key=lambda r: tuple(r[k] for k in KEY)):
        judgment, change = decide_change(conn, LIVE_RUN, row, held, True, peers=peers)
        if change["classification"] in ("NEW", "UPDATE", "REVERSAL"):
            # Match other events in this article before any of them is persisted.
            for peer in peers:
                if peer["group_id"] == change["group_id"]:
                    peer["is_latest"] = False
            peers.append(dict(row, **change, is_latest=True, similarity=None))
        yield row, judgment, change


def lock_session(conn, rows, persist):
    conn.autocommit = True
    conn.execute(
        "SELECT pg_advisory_lock_shared(hashtextextended('agent2:bootstrap',0))"
    )
    if persist:
        for key in sorted({r["ticker"] + ":" + r["factor_id"] for r in rows}):
            conn.execute(
                "SELECT pg_advisory_lock(hashtextextended(%s,0))",
                ("agent2:delta:" + key,),
            )


def finish_live(article, result, pending):
    extracted = {e.event_id: (vec, facts) for e, vec, facts in pending}
    rows = []
    for event in result["events"]:
        for m in event["mappings"]:
            if m["status"] != "SCORED":
                continue
            eid = event["eventId"]
            vector, facts = extracted[eid]
            rows.append(
                dict(
                    event_id=eid,
                    ticker=m["ticker"],
                    factor_id=m["factor_id"],
                    factor_value=m["value"],
                    batch_id=result["batchId"],
                    facts=facts,
                    vector=vector,
                    base_at=result["availableAt"],
                )
            )
    # Session locks cover the comparison through commit, including across API replicas.
    # Autocommit avoids open transactions during a remote comparison. Closing releases locks.
    with database.connection() as conn:
        lock_session(conn, rows, result["persisted"])
        if result["persisted"]:
            cached = database.get_article(article)
            if cached is not None:
                return cached
        now = clock()
        for r in rows:
            r["ready_at"] = now
        changes = list(compare_bucket(conn, rows))
        # Do not backdate the decision if a comparison crosses the signal cutoff.
        result["scoredAt"] = clock()
        result["factorDeltas"] = []
        for row, _, change in changes:
            row["ready_at"] = result["scoredAt"]
            result["factorDeltas"].append(
                dict(
                    eventId=row["event_id"],
                    ticker=row["ticker"],
                    factorId=row["factor_id"],
                    classification=change["classification"],
                    previousEventId=change["previous_event_id"],
                    previousState=change["previous_state"],
                    stateScore=change["state_score"],
                    deltaScore=change["delta_score"],
                )
            )
        result["returnForecast"] = forecast(result)
        if result["persisted"]:
            return database.commit_article(article, result, pending, changes=changes)
        return result


def bootstrap():
    """Bring pre-upgrade Live observations forward without mutating cached responses."""
    with database.connection() as conn:
        conn.autocommit = True
        conn.execute("SELECT pg_advisory_lock(hashtextextended('agent2:bootstrap',0))")
        if not conn.execute(
            """SELECT 1 FROM factor_api.observations o
               LEFT JOIN agent2.novelty_decisions d ON d.run_id=%s AND
                  (d.event_id,d.ticker,d.factor_id)=(o.event_id,o.ticker,o.factor_id)
               WHERE o.state='SCORED' AND d.event_id IS NULL LIMIT 1""",
            (LIVE_RUN,),
        ).fetchone():
            return 0
        done = set(
            conn.execute(
                "SELECT event_id,ticker,factor_id FROM agent2.novelty_decisions WHERE run_id=%s",
                (LIVE_RUN,),
            ).fetchall()
        )
        missing = (
            r
            for r in snapshot(conn, "live")
            if r["state"] == "SCORED" and tuple(r[k] for k in KEY) not in done
        )
        count = 0
        for _, bucket in groupby(missing, key=lambda r: r["ready_at"]):
            changes = list(compare_bucket(conn, list(bucket)))
            with conn.transaction():
                save_changes(conn, changes, clock())
            count += len(changes)
        return count
