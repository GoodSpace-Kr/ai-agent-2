"""Shared novelty ledger, classification and immutable historical replay."""

import argparse
import csv
import hashlib
import json
import math
import os
import shutil
from collections import Counter
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from itertools import groupby
from pathlib import Path

from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from app import database, novelty, openai_chat, rag
from app.catalog import FACTORS, ROOT
from app.extract import digest
from scripts.research_db import BACKFILL_SQL, LIVE_SQL, export_market

REVISIONS = {"UPDATE", "REVERSAL"}
KEY = ("event_id", "ticker", "factor_id")
FIELDS = (
    "ticker",
    "event_id",
    "available_at",
    "scored_at",
    "factor_id",
    "factor_value",
    "state",
    "published_at",
    "timeline",
    "delta_score",
    "classification",
    "novelty_ready_at",
    "run_id",
)
UTC = timezone.utc


def transition(current, candidates, decision):
    """Only validated states may advance a group. Differences are NOT clipped to [-1,1]."""

    def hold(reason):
        return dict(
            classification="UNRESOLVED",
            reason=reason,
            group_id=None,
            previous_event_id=None,
            previous_state=None,
            state_score=None,
            delta_score=None,
        )

    kind = decision["classification"]
    value = decision.get("state_score")
    if kind == "UNRESOLVED":
        return hold(decision.get("reason", "검증 보류"))
    if (
        not isinstance(value, (float, int))
        or isinstance(value, bool)
        or not -1 <= value <= 1
    ):
        return hold("상태 점수 범위 오류")
    if kind == "NEW":
        group = digest([current[k] for k in KEY])
        previous, old = None, 0.0
    else:
        match = next(
            (
                c
                for c in candidates
                if c["event_id"] == decision.get("matched_event_id")
            ),
            None,
        )
        if not match or kind not in REVISIONS | {"REPEAT", "STALE"}:
            return hold("근거 사건을 확인할 수 없음")
        group = match["group_id"]
        head = next(
            (c for c in candidates if c["group_id"] == group and c["is_latest"]), None
        )
        if not head:
            return hold("최신 상태를 확인할 수 없음")
        if kind in REVISIONS and (
            match != head or current["ready_at"] <= head["ready_at"]
        ):
            return hold("최신 버전과 변경 순서를 검증할 수 없음")
        previous, old = head["event_id"], head["state_score"]
        if kind in {"REPEAT", "STALE"}:
            value = old
    delta = float(Decimal(str(value)) - Decimal(str(old)))
    return dict(
        classification=kind,
        group_id=group,
        previous_event_id=previous,
        previous_state=old,
        state_score=value,
        delta_score=delta,
    )


def instant(s):
    stamp = datetime.fromisoformat(s.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("Timezone required")
    return stamp.astimezone(UTC)


def snapshot(conn, mode, delay=3):
    """One statement sees exactly the existing research input for this timeline."""
    if mode not in {"live", "backfill"} or delay < 0:
        raise ValueError("Invalid mode or delay")
    source = BACKFILL_SQL if mode == "backfill" else LIVE_SQL
    with conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            f"""
          SELECT s.*,e.body->'extracted' AS facts,e.body->>'batch_id' AS batch_id
          FROM ({source}) s LEFT JOIN agent2.events e ON e.event_id=s.event_id
        """
        )
        rows = cursor.fetchall()
    for row in rows:
        if row["factor_value"] is not None:
            row["factor_value"] = float(row["factor_value"])
        if mode == "backfill":
            base = instant(row["published_at"])
            ready = base + timedelta(minutes=delay)
        else:
            base = instant(row["available_at"])
            ready = max(base, instant(row["scored_at"]))
        row.update(
            ready_at=ready.isoformat(timespec="microseconds"), base_at=base.isoformat()
        )
        if row["state"] == "SCORED" and (
            not row["facts"]
            or not row["batch_id"]
            or FACTORS[row["factor_id"]]["route"] != "semantic"
            or not -1 <= row["factor_value"] <= 1
        ):
            raise ValueError("Missing or invalid persisted scoring evidence")
    return sorted(rows, key=lambda r: (r["ready_at"], *(r[k] for k in KEY)))


# Filter by run (which already fixes timeline), target and factor BEFORE ranking.
# An explicit contract or an exact earlier record can be older than 30 days.
# A superseded version must always be compared alongside its latest state.
CANDIDATES = """
WITH near AS (
 SELECT d.group_id, d.event_id, d.ready_at, d.facts_hash=%(hash)s AS exact_match,
        d.contract_ids && %(contracts)s::text[] AS same_id,
        d.subject=%(subject)s AND d.related=%(related)s::text[] AS same_parties,
        d.subject=%(subject)s OR d.subject=ANY(%(related)s::text[]) OR %(subject)s=ANY(d.related) AS same_actor,
        (c.embedding <=> coalesce(%(vector)s::vector, q.embedding)) AS distance
 FROM agent2.novelty_decisions d
 LEFT JOIN agent2.document_chunks c ON c.doc_id='event:'||d.event_id AND c.model=%(model)s
 LEFT JOIN agent2.document_chunks q ON q.doc_id='event:'||%(event)s AND q.model=%(model)s
 WHERE d.run_id=%(run)s AND d.ticker=%(ticker)s AND d.factor_id=%(factor)s
   AND d.classification IN ('NEW','UPDATE','REVERSAL')
   AND d.ready_at<=%(ready)s::timestamptz
   AND (d.ready_at >= %(ready)s::timestamptz - interval '30 days'
        OR d.contract_ids && %(contracts)s::text[] OR d.facts_hash=%(hash)s)
 ORDER BY exact_match DESC,same_id DESC,same_parties DESC,same_actor DESC,distance NULLS LAST,d.ready_at DESC,d.event_id
 LIMIT 8
), heads AS (
 SELECT DISTINCT ON (d.group_id) d.group_id,d.event_id
 FROM agent2.novelty_decisions d
 WHERE d.run_id=%(run)s AND d.ticker=%(ticker)s AND d.factor_id=%(factor)s
   AND d.group_id IN (SELECT group_id FROM near)
   AND d.classification IN ('NEW','UPDATE','REVERSAL') AND d.ready_at<=%(ready)s::timestamptz
 ORDER BY d.group_id,d.ready_at DESC,d.event_id
)
SELECT d.event_id,e.body->'extracted' AS facts,d.ticker,d.factor_id,d.group_id,d.ready_at,
       f.raw_score,f.state_score,1-n.distance AS similarity, d.event_id=h.event_id AS is_latest
FROM agent2.novelty_decisions d
JOIN heads h USING(group_id)
JOIN agent2.events e ON e.event_id=d.event_id
JOIN agent2.factor_deltas f ON (f.run_id,f.event_id,f.ticker,f.factor_id) =
                                (d.run_id,d.event_id,d.ticker,d.factor_id)
LEFT JOIN near n ON n.event_id=d.event_id
WHERE d.run_id=%(run)s AND d.ticker=%(ticker)s AND d.factor_id=%(factor)s
 AND (d.event_id=h.event_id OR n.event_id IS NOT NULL)
ORDER BY n.exact_match DESC NULLS LAST,n.same_id DESC NULLS LAST,n.distance NULLS LAST,d.event_id
"""


def candidates(conn, run, current):
    _, subject, related, _, _ = novelty.scope(current["facts"])
    args = dict(
        subject=subject,
        related=list(related),
        run=run,
        ticker=current["ticker"],
        factor=current["factor_id"],
        event=current["event_id"],
        model=rag.MODEL,
        vector=current.get("vector"),
        ready=current["ready_at"],
        contracts=sorted(novelty.contract_ids(current["facts"])),
        hash=digest(current["facts"]),
    )
    with conn.cursor(row_factory=dict_row) as cur:
        rows = cur.execute(CANDIDATES, args).fetchall()
    for row in rows:
        row["ready_at"] = (
            row["ready_at"].astimezone(UTC).isoformat(timespec="microseconds")
        )
        if row["similarity"] is not None and not math.isfinite(row["similarity"]):
            row["similarity"] = None
    return rows


def record(conn, run, row, decision, change, *, decided_at=None):
    key = (run, *(row[k] for k in KEY))
    _, subject, related, _, _ = novelty.scope(row["facts"])
    if change["classification"] == "NEW":
        conn.execute(
            "INSERT INTO agent2.event_groups VALUES (%s,%s,%s)",
            (run, change["group_id"], row["event_id"]),
        )
    conn.execute(
        """
        INSERT INTO agent2.novelty_decisions
        (run_id,event_id,ticker,factor_id,group_id,batch_id,base_at,ready_at,facts_hash,
         contract_ids,subject,related,classification,decision,decided_at)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,coalesce(%s::timestamptz,clock_timestamp()))""",
        (
            *key,
            change["group_id"],
            row["batch_id"],
            row["base_at"],
            row["ready_at"],
            digest(row["facts"]),
            sorted(novelty.contract_ids(row["facts"])),
            subject,
            list(related),
            change["classification"],
            Jsonb({**decision, **change}),
            decided_at,
        ),
    )
    conn.execute(
        """INSERT INTO agent2.factor_deltas
        (run_id,event_id,ticker,factor_id,previous_event_id,raw_score,previous_state,state_score,delta_score)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (
            *key,
            change["previous_event_id"],
            row["factor_value"],
            change["previous_state"],
            change["state_score"],
            change["delta_score"],
        ),
    )


def tied_conflicts(batch):
    """Never resolve contradictory quantities in one time bucket by article ID."""
    groups = {}
    for row in batch:
        facts = row["facts"]
        ids = novelty.contract_ids(facts)
        for identity in ids or {novelty.scope(facts)}:
            groups.setdefault((row["ticker"], row["factor_id"], identity), []).append(
                row
            )
    held = set()
    for group in groups.values():
        if len({novelty.state_signature(x["facts"]) for x in group}) > 1:
            held.update(tuple(r[k] for k in KEY) for r in group)
    return held


def copy_prefix(conn, run, prefixes):
    """Reuse the longest completed, byte-identical sequence of whole time buckets."""
    if not prefixes:
        return
    found = conn.execute(
        """
        SELECT run_id FROM agent2.novelty_runs
        WHERE completed_at IS NOT NULL AND run_id=ANY(%s::text[])""",
        (prefixes,),
    ).fetchall()
    completed = {item[0] for item in found}
    source = next((p for p in reversed(prefixes) if p in completed), None)
    if not source:
        return
    # Preserve the original decision clock, including for late live arrivals.
    with conn.transaction():
        conn.execute(
            """INSERT INTO agent2.event_groups
            SELECT %s,group_id,first_event_id FROM agent2.event_groups WHERE run_id=%s""",
            (run, source),
        )
        conn.execute(
            """INSERT INTO agent2.novelty_decisions
            SELECT %s,event_id,ticker,factor_id,group_id,batch_id,base_at,ready_at,decided_at,
            facts_hash,contract_ids,subject,related,classification,decision
            FROM agent2.novelty_decisions WHERE run_id=%s""",
            (run, source),
        )
        conn.execute(
            """INSERT INTO agent2.factor_deltas
            SELECT %s,event_id,ticker,factor_id,previous_event_id,raw_score,previous_state,state_score,delta_score
            FROM agent2.factor_deltas WHERE run_id=%s""",
            (run, source),
        )


def decide_change(conn, run, r, held, use_llm, usage=None, peers=()):
    current = {k: r[k] for k in (*KEY, "facts", "ready_at")}
    current["raw_score"] = r["factor_value"]
    current["vector"] = r.get("vector")
    if tuple(r[k] for k in KEY) in held:
        matches = []
        result = dict(classification="UNRESOLVED", reason="동일 시각에 상충하는 사건")
    else:
        matches = candidates(conn, run, current)
        # An in-article update supersedes the persisted head for later comparisons.
        superseded = {m["group_id"] for m in peers if m["is_latest"]}
        for match in matches:
            if match["group_id"] in superseded:
                match["is_latest"] = False
        matches.extend(
            m
            for m in peers
            if (m["ticker"], m["factor_id"]) == (r["ticker"], r["factor_id"])
        )
        result = novelty.classify(current, matches, use_llm=use_llm)
    if usage is not None and "usage" in result:
        usage["attempts"] += 1
        usage.update(result["usage"])
    result["candidates"] = [
        dict(event_id=m["event_id"], similarity=m["similarity"]) for m in matches
    ]
    change = transition(current, matches, result)
    return result, change


def replay(conn, rows, mode, *, use_llm=False, delay=3, revision="1", usage=None):
    """Session lock covers the snapshot's decisions. Only short writes hold transactions."""
    config = dict(
        version=novelty.CLASSIFIER_VERSION,
        mode=mode,
        embedding=rag.MODEL,
        llm=openai_chat.MODEL if use_llm else None,
        delay=delay,
        revision=revision,
    )
    if not rows or any(r["timeline"] != mode for r in rows):
        raise ValueError("Expected non-empty single-timeline snapshot")
    hash_state = hashlib.sha256(digest(config).encode())
    prefixes = []
    for _, bucket in groupby(rows, key=lambda r: r["ready_at"]):
        for r in bucket:
            hash_state.update(digest(r).encode())
        prefixes.append(hash_state.hexdigest())
    run = prefixes.pop()
    conn.execute("SELECT pg_advisory_lock(hashtextextended(%s,0))", (run,))
    try:
        conn.execute(
            """INSERT INTO agent2.novelty_runs(run_id,timeline,config)
          VALUES (%s,%s,%s) ON CONFLICT DO NOTHING""",
            (run, mode, Jsonb(config)),
        )
        if not conn.execute(
            "SELECT 1 FROM agent2.novelty_decisions WHERE run_id=%s LIMIT 1", (run,)
        ).fetchone():
            copy_prefix(conn, run, prefixes)
        done = set(
            conn.execute(
                """SELECT event_id,ticker,factor_id FROM agent2.novelty_decisions
            WHERE run_id=%s""",
                (run,),
            ).fetchall()
        )
        scored = (r for r in rows if r["state"] == "SCORED")
        for _, bucket in groupby(scored, key=lambda r: r["ready_at"]):
            batch = list(bucket)
            held = tied_conflicts(batch)
            for r in batch:
                key = tuple(r[k] for k in KEY)
                if key in done:
                    continue
                result, change = decide_change(conn, run, r, held, use_llm, usage)
                with conn.transaction():
                    record(conn, run, r, result, change)
        conn.execute(
            """UPDATE agent2.novelty_runs SET completed_at=clock_timestamp()
                        WHERE run_id=%s AND completed_at IS NULL""",
            (run,),
        )
        return run
    finally:
        conn.execute("SELECT pg_advisory_unlock(hashtextextended(%s,0))", (run,))


def project(conn, run, rows):
    from research.overnight import LIVE_RUN

    decisions = conn.execute(
        """
      SELECT d.event_id,d.ticker,d.factor_id,d.classification,f.delta_score,
        CASE WHEN r.timeline='live' THEN greatest(d.decided_at,d.ready_at) ELSE d.ready_at END
      FROM agent2.novelty_decisions d JOIN agent2.factor_deltas f
        USING(run_id,event_id,ticker,factor_id)
      JOIN agent2.novelty_runs r USING(run_id)
      WHERE d.run_id=%s AND (r.completed_at IS NOT NULL OR r.run_id=%s)""",
        (run, LIVE_RUN),
    ).fetchall()
    lookup = {tuple(d[:3]): d[3:] for d in decisions}
    for row in rows:
        out = {k: row.get(k) for k in FIELDS}
        out["run_id"] = run
        if row["state"] == "SCORED":
            label, value, ready = lookup[tuple(row[k] for k in KEY)]
            out.update(
                classification=label,
                delta_score=value,
                novelty_ready_at=ready.isoformat(),
            )
        yield out


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("live", "backfill"), required=True)
    parser.add_argument(
        "--out",
        type=Path,
        required=True,
        help="New isolated experiment input directory",
    )
    parser.add_argument(
        "--llm",
        action="store_true",
        help="Allow billable calls for ambiguous comparisons",
    )
    parser.add_argument(
        "--revision", default="1", help="Change only for a deliberate fresh replay"
    )
    parser.add_argument("--delay-minutes", type=int, default=3)
    parser.add_argument("--market-db", action="store_true")
    args = parser.parse_args()
    src = ROOT / "data" / args.mode
    dest = args.out.resolve()
    if dest.exists() or dest in [
        (ROOT / "data" / m).resolve() for m in ("live", "backfill")
    ]:
        parser.error("Provide a new dedicated output directory")
    with database.connection() as conn:
        conn.autocommit = True
        conn.execute("SET TIME ZONE 'UTC'")
        rows = snapshot(conn, args.mode, args.delay_minutes)
        if not any(r["state"] == "SCORED" for r in rows):
            raise SystemExit("No scored events on this timeline")
        usage = Counter(attempts=0)
        run = replay(
            conn,
            rows,
            args.mode,
            use_llm=args.llm,
            delay=args.delay_minutes,
            revision=args.revision,
            usage=usage,
        )
        counts = Counter()
        dest.mkdir(mode=0o700, parents=True)
        with (dest / "events.csv.staging").open(
            "x", encoding="utf-8", newline=""
        ) as handle:
            writer = csv.DictWriter(handle, fieldnames=FIELDS)
            writer.writeheader()
            for item in project(conn, run, rows):
                writer.writerow(item)
                if item["classification"]:
                    counts[item["classification"]] += 1
        if args.market_db:
            with conn.transaction():
                conn.execute(
                    "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                )
                export_market(conn, dest)
        names = ["calendar.csv", "coverage.csv", "SYNTHETIC"]
        if not args.market_db:
            names += ["prices.csv", "financials.csv", "bars.csv"]
        for name in names:
            if (src / name).is_file():
                shutil.copyfile(src / name, dest / name)
        metadata = dict(
            run_id=run,
            timeline=args.mode,
            delay_minutes=args.delay_minutes,
            counts=counts,
            llm_usage_this_export=usage,
            classifier=novelty.CLASSIFIER_VERSION,
            model=openai_chat.MODEL if args.llm else None,
        )
        (dest / "novelty.json").write_text(json.dumps(metadata, indent=2) + "\n")
        os.replace(dest / "events.csv.staging", dest / "events.csv")
        print(json.dumps(metadata, ensure_ascii=False))


if __name__ == "__main__":
    main()
