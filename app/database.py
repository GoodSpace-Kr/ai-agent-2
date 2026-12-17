from contextlib import contextmanager
from datetime import datetime
import json
import re

from app.catalog import ROOT, search_documents, FACTORS, SYMBOLS
from app.rag import embed, setting
from app.schemas import Event, Mapping


@contextmanager
def connection():
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError("requirements.txt의 psycopg 패키지를 설치하세요.") from exc
    try:
        with psycopg.connect(setting("DATABASE_URL"), connect_timeout=5) as conn:
            yield conn
    except psycopg.Error as exc:
        raise RuntimeError(
            "PostgreSQL 연결, 스키마 및 임베딩 모델을 확인하세요."
        ) from exc


def write_chunk(conn, doc_id, text, vector, *, profile=None, relation=None, event=None):
    conn.execute(
        """
        INSERT INTO agent2.document_chunks
            (doc_id, model, profile_id, relation_id, event_id, content, embedding)
        VALUES (%s, %s, %s, %s, %s, %s, %s::vector)
        ON CONFLICT (doc_id, model) DO NOTHING
    """,
        (doc_id, setting("EMBEDDING_MODEL"), profile, relation, event, text, vector),
    )


def initialize():
    docs = search_documents()
    with connection() as conn:
        conn.execute((ROOT / "db/schema.sql").read_text(encoding="utf-8"))
        cached = {
            r[0]
            for r in conn.execute(
                "SELECT doc_id FROM agent2.document_chunks WHERE model=%s AND doc_id=ANY(%s)",
                (setting("EMBEDDING_MODEL"), [d["doc_id"] for d in docs]),
            ).fetchall()
        }
    vectors = [None if doc["doc_id"] in cached else embed(doc["text"]) for doc in docs]
    with connection() as conn:
        from psycopg.types.json import Jsonb

        for doc, vector in zip(docs, vectors):
            key = doc["doc_id"]
            if doc["kind"] == "profile":
                saved = conn.execute(
                    """
                    INSERT INTO agent2.company_profiles AS p VALUES (%s, %s, %s, %s)
                    ON CONFLICT (profile_id) DO UPDATE SET body = p.body
                    WHERE p.body = EXCLUDED.body RETURNING profile_id
                """,
                    (key, doc["ticker"], doc["available_at"], Jsonb(doc)),
                ).fetchone()
                foreign_key = {"profile": key}
            else:
                saved = conn.execute(
                    """
                    INSERT INTO agent2.company_relationships AS r VALUES (%s, %s, %s, %s, %s, %s)
                    ON CONFLICT (relation_id) DO UPDATE SET body = r.body
                    WHERE r.body = EXCLUDED.body RETURNING relation_id
                """,
                    (
                        key,
                        doc["customer"],
                        doc["supplier"],
                        doc["topic"],
                        doc["available_at"],
                        Jsonb(doc),
                    ),
                ).fetchone()
                foreign_key = {"relation": key}
            if not saved:
                raise ValueError(f"자료를 변경하면 새 doc_id를 부여하세요. {key}")
            if vector is not None:
                write_chunk(conn, key, doc["text"], vector, **foreign_key)


def event_text(event: Event):
    return " ".join([event.event_type, event.topic, *event.companies, event.summary])


def save_event(event, vector):
    with connection() as conn:
        from psycopg.types.json import Jsonb

        payload = event.model_dump(mode="json", exclude={"as_of"})
        saved = conn.execute(
            """
            INSERT INTO agent2.events AS e VALUES (%s, %s, %s, %s)
            ON CONFLICT (event_id) DO UPDATE SET body = e.body
            WHERE e.body = EXCLUDED.body RETURNING event_id
        """,
            (event.event_id, event.event_type, event.available_at, Jsonb(payload)),
        ).fetchone()
        if not saved:
            raise EventConflict("같은 event_id에 다른 내용이 저장되어 있습니다.")
        write_chunk(
            conn,
            "event:" + event.event_id,
            event_text(event),
            vector,
            event=event.event_id,
        )


class EventConflict(Exception):
    pass


def relationships(event):
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT body FROM agent2.company_relationships
            WHERE topic = %s AND available_at <= %s
            ORDER BY available_at DESC, relation_id
        """,
            (event.topic, event.as_of),
        ).fetchall()
    return [row[0] for row in rows]


def search(event, vector, timeline="live"):
    with connection() as conn:
        rows = conn.execute(
            """
            SELECT c.doc_id, coalesce(p.body, r.body, e.body)
            FROM agent2.document_chunks c
            LEFT JOIN agent2.company_profiles p USING (profile_id)
            LEFT JOIN agent2.company_relationships r USING (relation_id)
            LEFT JOIN agent2.events e USING (event_id)
            WHERE c.model = %s AND c.event_id IS DISTINCT FROM %s
              AND coalesce(p.available_at, r.available_at, e.available_at) <= %s
              AND (e.event_id IS NULL OR e.available_at < %s)
              AND (NOT (e.body ? 'batch_id') OR e.body IS NULL
                   OR coalesce(e.body->>'timeline', 'live') = %s)
            ORDER BY c.embedding <=> %s::vector, c.doc_id
            LIMIT 8
        """,
            (
                setting("EMBEDDING_MODEL"),
                event.event_id,
                event.as_of,
                event.available_at,
                timeline,
                vector,
            ),
        ).fetchall()
    return [{**body, "doc_id": doc_id} for doc_id, body in rows]


def get_article(article, timeline="live"):
    with connection() as conn:
        row = conn.execute(
            "SELECT original, result FROM agent2.articles WHERE batch_id=%s",
            (article.key(timeline),),
        ).fetchone()
    if row and row[0] != article.model_dump(mode="json"):
        raise EventConflict(
            "동일한 source/newsId/version에 서로 다른 내용이 들어왔습니다."
        )
    return row[1] if row else None


def commit_article(article, result, pending, *, changes=()):
    from psycopg.types.json import Jsonb

    with connection() as conn:
        inserted = conn.execute(
            """INSERT INTO agent2.articles(batch_id,original,result)
            VALUES (%s,%s,%s) ON CONFLICT DO NOTHING RETURNING batch_id""",
            (result["batchId"], Jsonb(article.model_dump(mode="json")), Jsonb(result)),
        ).fetchone()
        if not inserted:
            return get_article(article, result["timeline"])
        for event, vector, fields in pending:
            body = event.model_dump(mode="json", exclude={"as_of"})
            body.update(
                extracted=fields,
                batch_id=result["batchId"],
                timeline=result["timeline"],
            )
            conn.execute(
                "INSERT INTO agent2.events VALUES (%s,%s,%s,%s)",
                (event.event_id, event.event_type, event.available_at, Jsonb(body)),
            )
            write_chunk(
                conn,
                "event:" + event.event_id,
                event_text(event),
                vector,
                event=event.event_id,
            )
        if result["timeline"] == "live":
            store_observations(conn, result)
            if changes:
                from app.live_delta import save_changes

                save_changes(conn, changes, result["scoredAt"])
    return result


def observation_rows(result):
    """Validate the same boundaries for new articles and pre-upgrade Live batches."""
    batch = result["batchId"]
    if (
        not re.fullmatch(r"[a-f0-9]{64}", batch)
        or result["version"] != "extract-v1"
        or result.get("timeline", "live") != "live"
        or result["synthetic"] is not False
        or result["persisted"] is not True
    ):
        raise ValueError("Invalid persisted Live batch")
    available = datetime.fromisoformat(result["availableAt"].replace("Z", "+00:00"))
    if available.tzinfo is None:
        raise ValueError("Missing timestamp offset")
    for event in result["events"]:
        eid = event["eventId"]
        if not eid.startswith(f"news:{batch}:") or len(eid) > 160:
            raise ValueError("Invalid event ID")
        for raw in event["mappings"]:
            m = Mapping.model_validate(raw)
            if m.ticker not in SYMBOLS or m.factor_id not in FACTORS:
                raise ValueError("Unknown ticker or factor")
            semantic = FACTORS[m.factor_id]["route"] == "semantic"
            if m.status != "REVIEW" and (m.status == "SCORED") != semantic:
                raise ValueError("Incompatible factor state")
            yield (
                batch,
                eid,
                m.ticker,
                m.factor_id,
                available,
                m.value,
                m.status,
                json.dumps(m.evidence_ids, ensure_ascii=False),
            )


def store_observations(conn, result):
    """Use the caller's transaction. Never overwrite an earlier, different batch."""
    rows = list(observation_rows(result))
    batch = result["batchId"]
    body = json.dumps(result, ensure_ascii=False, allow_nan=False)
    inserted = conn.execute(
        """INSERT INTO factor_api.batches(batch_id, body) VALUES (%s,%s)
           ON CONFLICT DO NOTHING RETURNING batch_id""",
        (batch, body),
    ).fetchone()
    if inserted:
        if rows:
            with conn.cursor() as cur:
                cur.executemany(
                    """INSERT INTO factor_api.observations
                       (batch_id,event_id,ticker,factor_id,available_at,factor_value,state,evidence)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s)""",
                    rows,
                )
    elif not conn.execute(
        "SELECT 1 FROM factor_api.batches WHERE batch_id=%s AND body::jsonb=%s::jsonb",
        (batch, body),
    ).fetchone():
        raise EventConflict("기존 팩터 배치와 기사 결과가 다릅니다.")
    # Also makes this release safe to roll back to a legacy outbox reader.
    conn.execute(
        "UPDATE agent2.articles SET delivered_at=now() WHERE batch_id=%s AND delivered_at IS NULL",
        (batch,),
    )


def recover_live():
    """Drain the legacy backlog on upgrade, without new inference or HTTP calls."""
    count = 0
    while True:
        with connection() as conn:
            pending = conn.execute(
                """SELECT batch_id,result FROM agent2.articles
                   WHERE delivered_at IS NULL AND coalesce(result->>'timeline','live')='live'
                   AND result->>'synthetic'='false' AND result->>'persisted'='true'
                   ORDER BY stored_at, batch_id LIMIT 100 FOR UPDATE"""
            ).fetchall()
            for batch, result in pending:
                if batch != result["batchId"]:
                    raise EventConflict("기사와 팩터 배치 ID가 다릅니다.")
                store_observations(conn, result)
                count += 1
            if len(pending) < 100:
                return count


def observations(ticker):
    from psycopg.rows import dict_row
    from research.overnight import LIVE_RUN

    with connection() as conn, conn.cursor(row_factory=dict_row) as cur:
        return cur.execute(
            """SELECT o.*, d.classification, f.delta_score, f.state_score
               FROM factor_api.observations o
               LEFT JOIN agent2.novelty_decisions d ON d.run_id=%s AND
                 (d.event_id,d.ticker,d.factor_id)=(o.event_id,o.ticker,o.factor_id)
               LEFT JOIN agent2.factor_deltas f ON (f.run_id,f.event_id,f.ticker,f.factor_id)=(d.run_id,d.event_id,d.ticker,d.factor_id)
               WHERE o.ticker=%s
               ORDER BY o.available_at DESC, o.batch_id, o.event_id, o.factor_id LIMIT 500""",
            (LIVE_RUN, ticker),
        ).fetchall()


def news_stats(event, vector, timeline="live"):
    """F62/63. Use only earlier, non-synthetic ingested articles, never reference seeds."""
    if len(event.companies) != 1:
        return []
    with connection() as conn:
        row = conn.execute(
            """
          WITH history AS (
           SELECT e.body->>'batch_id' AS batch_id, e.event_id, e.available_at,
                  c.embedding <=> %s::vector AS distance
           FROM agent2.events e JOIN agent2.document_chunks c ON e.event_id=c.event_id
           WHERE e.body ? 'batch_id' AND (e.body->'companies') ? %s
             AND coalesce(e.body->>'timeline', 'live') = %s
             AND e.available_at < %s AND c.model=%s AND e.body->>'batch_id' <> %s
          )
          SELECT min(distance) FILTER(WHERE available_at >= %s::timestamptz - interval '30 days'),
             count(DISTINCT batch_id) FILTER(WHERE available_at >= %s::timestamptz - interval '1 day'),
             count(DISTINCT batch_id) FILTER(WHERE available_at >= %s::timestamptz - interval '21 days'
                            AND available_at < %s::timestamptz - interval '1 day'),
             min(available_at)
          FROM history""",
            (
                vector,
                event.companies[0],
                timeline,
                event.available_at,
                setting("EMBEDDING_MODEL"),
                event.source_ids[0].removeprefix("news:"),
                *([event.available_at] * 4),
            ),
        ).fetchone()
    return history_metrics(event, row)


def history_metrics(event, row):
    from datetime import timedelta
    from app.schemas import Mapping

    distance, recent, prior, start = row
    metrics = []

    def add(fid, value, reason):
        metrics.append(
            Mapping(
                ticker=event.companies[0],
                factor_id=fid,
                value=value,
                unit="ratio",
                status="CALCULATED",
                reason=reason,
                evidence_ids=event.source_ids,
            )
        )

    if distance is not None:
        add(
            "F62",
            max(0.0, min(1.0, distance / 2)),
            "직전 30일 동일 주체 사건과 최소 코사인 거리 / 2",
        )
    if prior and start and event.available_at - start >= timedelta(days=21):
        add(
            "F63",
            (recent + 1) / (prior / 20),
            "현재 기사 포함 24시간 기사 수 / 앞선 20일 일평균",
        )
    return metrics


def reindex_missing():
    """Retain old vector rows. Resume after an interruption, including archived events."""
    model = setting("EMBEDDING_MODEL")
    with connection() as conn:
        rows = conn.execute(
            """
        SELECT DISTINCT ON (c.doc_id) c.doc_id,c.content,c.profile_id,c.relation_id,c.event_id
        FROM agent2.document_chunks c
        WHERE NOT EXISTS (SELECT 1 FROM agent2.document_chunks n WHERE n.doc_id=c.doc_id AND n.model=%s)
        ORDER BY c.doc_id,c.model""",
            (model,),
        ).fetchall()
    for doc_id, content, p, r, e in rows:
        vector = embed(content)
        with connection() as conn:
            write_chunk(conn, doc_id, content, vector, profile=p, relation=r, event=e)
    return len(rows)


def financials_at(symbols, stamp):
    with connection() as conn:
        rows = conn.execute(
            """SELECT DISTINCT ON(ticker) ticker,available_at,body
            FROM agent2.financials WHERE ticker=ANY(%s) AND available_at<=%s
            ORDER BY ticker,available_at DESC""",
            (sorted(symbols), stamp),
        ).fetchall()
    return {k: dict(available_at=t.isoformat(), metrics=b) for k, t, b in rows}


def insert_versions(table, records):
    """One transaction per request. Verify conflicts against a fresh READ COMMITTED snapshot."""
    from psycopg.types.json import Jsonb

    columns = {
        "daily_prices": {"date": "date"},
        "minute_prices": {"timestamp": "timestamptz"},
        "financials": {},
    }[table]
    columns.update(ticker="text", available_at="timestamptz")
    keys = ", ".join(columns)
    types = ", ".join(f"{name} {kind}" for name, kind in columns.items())
    incoming = f"jsonb_to_recordset(%s) AS incoming({types}, body jsonb)"
    payload = (Jsonb(records),)
    with connection() as conn:
        inserted = conn.execute(
            f"""INSERT INTO agent2.{table} ({keys},body)
                SELECT {keys}, body FROM {incoming} ORDER BY {keys}
                ON CONFLICT ({keys}) DO NOTHING""",
            payload,
        ).rowcount
        if (
            inserted < len(records)
            and conn.execute(
                f"""SELECT 1 FROM {incoming} JOIN agent2.{table} saved USING ({keys})
                WHERE saved.body IS DISTINCT FROM incoming.body LIMIT 1""",
                payload,
            ).fetchone()
        ):
            raise EventConflict(
                "이미 저장된 버전과 값이 다릅니다. 정정본은 새 availableAt을 사용하세요."
            )
    return inserted
