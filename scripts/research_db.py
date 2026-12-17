"""CSV exchange between the Agent 2 database and the isolated research process."""

import argparse, csv, hashlib, json, math, os, io
from research.overnight import DELTA_POLICY, LIVE_RUN
from datetime import datetime
from psycopg.types.json import Jsonb
from app.database import connection
from app.catalog import ROOT, SYMBOLS
from app.market import Financials


def read_csv(path):
    with path.open(encoding="utf-8-sig", newline="") as stream:
        yield from csv.DictReader(stream)


def financials(conn, src):
    for row in read_csv(src / "financials.csv"):
        symbol = row.pop("ticker")
        ts = datetime.fromisoformat(row.pop("available_at").replace("Z", "+00:00"))
        body = {k: float(v) for k, v in row.items() if v}
        if (
            symbol not in SYMBOLS
            or ts.tzinfo is None
            or not body
            or not all(map(math.isfinite, body.values()))
        ):
            raise ValueError("Invalid financials.csv row")
        saved = conn.execute(
            """INSERT INTO agent2.financials AS f VALUES (%s,%s,%s)
        ON CONFLICT (ticker,available_at) DO UPDATE SET body=f.body WHERE f.body=EXCLUDED.body RETURNING ticker""",
            (symbol, ts, Jsonb(body)),
        ).fetchone()
        if not saved:
            raise ValueError("A different financial report exists at this timestamp")


# JSON timestamp formatting keeps the UTC offset (+00:00) even in COPY output.
LIVE_SQL = """
    SELECT o.ticker,o.event_id,to_jsonb(o.available_at) #>> '{}' AS available_at,
           coalesce(a.result->>'scoredAt', to_jsonb(a.stored_at) #>> '{}') AS scored_at,
           o.factor_id,o.factor_value,o.state,a.original->>'publishedAt' AS published_at,
           'live' AS timeline
    FROM factor_api.observations o JOIN agent2.articles a ON a.batch_id=o.batch_id
    WHERE coalesce(a.result->>'timeline','live')='live'
    ORDER BY o.available_at,o.event_id,o.factor_id,o.ticker
"""
BACKFILL_SQL = """
    SELECT m->>'ticker' AS ticker,e->>'eventId' AS event_id,
           a.result->>'availableAt' AS available_at,a.result->>'scoredAt' AS scored_at,
           m->>'factor_id' AS factor_id,m->>'value' AS factor_value,m->>'status' AS state,
           a.original->>'publishedAt' AS published_at,'backfill' AS timeline
    FROM agent2.articles a
    CROSS JOIN LATERAL jsonb_array_elements(a.result->'events') AS e
    CROSS JOIN LATERAL jsonb_array_elements(e->'mappings') AS m
    WHERE a.result->>'timeline'='backfill'
    ORDER BY (a.original->>'publishedAt')::timestamptz,event_id,factor_id,ticker
"""


def write_events(conn, out, mode="live", delay=3):
    """DB exports carry the raw mapping plus a separate, versioned model input."""
    from scripts.novelty import FIELDS, snapshot, replay, project

    rows = snapshot(conn, mode, delay)
    run = LIVE_RUN
    if mode == "backfill" and rows:
        run = replay(conn, rows, mode, use_llm=True, delay=delay, revision=DELTA_POLICY)
    text = io.StringIO()
    writer = csv.DictWriter(text, fieldnames=(*FIELDS, "score_policy", "delay_minutes"))
    writer.writeheader()
    for row in project(conn, run, rows):
        writer.writerow(
            dict(
                row,
                score_policy=DELTA_POLICY,
                delay_minutes=delay if mode == "backfill" else None,
            )
        )
        if text.tell() >= 65536:
            out.write(text.getvalue().encode())
            text.seek(0)
            text.truncate()
    out.write(text.getvalue().encode())


def export(conn, src, mode="live", delay=3):
    src.mkdir(exist_ok=True, parents=True)
    tmp = src / "events.csv.staging"
    with tmp.open("wb") as out:
        write_events(conn, out, mode, delay)
    if (src / "events.csv").exists() and (
        src / "events.csv"
    ).read_bytes() != tmp.read_bytes():
        original = (src / "events.csv").read_bytes()
        (
            src / ("events-" + hashlib.sha256(original).hexdigest()[:16] + ".backup")
        ).write_bytes(original)
    os.replace(tmp, src / "events.csv")


def export_market(conn, src):
    """Read one shared snapshot without overwriting manually supplied CSV files."""
    dest = src / "market"
    dest.mkdir(exist_ok=True, parents=True)
    fields = [
        key for key in Financials.model_fields if key not in {"ticker", "available_at"}
    ]
    metrics = ", ".join(f"body->>'{key}' AS {key}" for key in fields)
    ohlcv = ", ".join(
        f"body->>'{key}' AS {key}" for key in ("open", "high", "low", "close", "volume")
    )
    stamp = "to_jsonb(available_at) #>> '{}' AS available_at"
    queries = {
        "financials": f"SELECT ticker,{stamp},{metrics} FROM agent2.financials ORDER BY ticker,available_at",
        "prices": f"SELECT ticker,date,{stamp},{ohlcv} FROM agent2.daily_prices ORDER BY ticker,date,available_at",
        "bars": f"""SELECT ticker,to_jsonb(timestamp) #>> '{{}}' AS timestamp,{stamp},{ohlcv}
                    FROM agent2.minute_prices ORDER BY ticker,timestamp,available_at""",
    }
    for name, query in queries.items():
        tmp = dest / (name + ".csv.staging")
        with (
            conn.cursor().copy(f"COPY ({query}) TO STDOUT WITH CSV HEADER") as stream,
            tmp.open("wb") as out,
        ):
            for chunk in stream:
                out.write(chunk)
    for name in queries:
        os.replace(dest / (name + ".csv.staging"), dest / (name + ".csv"))


def store(conn, src, mode="live"):
    summary = json.loads((src / "summary.json").read_text())
    if "novelty_variant" in summary:
        raise ValueError("Experimental novelty weights cannot be published")
    if summary.get("synthetic") is not False:
        raise ValueError("Synthetic study cannot be stored")
    if summary.get("mode", "live") != mode:
        raise ValueError("Study mode does not match the requested output")
    names = [
        "daily_factors",
        "weights",
        "path_estimates",
        "validation",
        "predictions",
        "contributions",
        "windows",
    ]
    if summary.get("factors_only"):
        names = ["daily_factors"]
    if mode == "backfill":
        names.append("event_timing")
    digest = hashlib.sha256((src / "summary.json").read_bytes())
    for name in names:
        with (src / (name + ".csv")).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(chunk)
    run = digest.hexdigest()
    if not summary.get("factors_only"):
        summary["evaluation"] = list(read_csv(src / "validation.csv"))
    if not conn.execute(
        "INSERT INTO agent2.research_runs(run_id,summary) VALUES (%s,%s) ON CONFLICT DO NOTHING RETURNING run_id",
        (run, Jsonb(summary)),
    ).fetchone():
        return run

    def number(v):
        return float(v) if v else None

    with conn.cursor() as cur:
        cur.executemany(
            "INSERT INTO agent2.daily_factors VALUES (%s,%s,%s,%s,%s)",
            (
                (
                    run,
                    r["trade_date"],
                    r["ticker"],
                    r["cutoff_at"],
                    Jsonb(
                        {
                            k: number(v)
                            for k, v in r.items()
                            if k.startswith("F") or k == "event_count"
                        }
                        | (
                            {"news_complete": r["news_complete"] == "True"}
                            if "news_complete" in r
                            else {}
                        )
                    ),
                )
                for r in read_csv(src / "daily_factors.csv")
            ),
        )
        if mode == "backfill":
            with cur.copy(
                """COPY agent2.research_events
                    (run_id,ticker,event_id,factor_id,published_at,available_at,
                     scored_at,ready_at,state,factor_value) FROM STDIN"""
            ) as stream:
                for r in read_csv(src / "event_timing.csv"):
                    stream.write_row(
                        (
                            run,
                            r["ticker"],
                            r["event_id"],
                            r["factor_id"],
                            r["published_at"],
                            r["available_at"],
                            r["scored_at"],
                            r["ready_at"],
                            r["state"],
                            number(r["factor_value"]),
                        )
                    )
        if summary.get("factors_only"):
            return run
        cur.executemany(
            "INSERT INTO agent2.factor_weights VALUES (%s,%s,%s,%s,%s,%s)",
            (
                (
                    run,
                    r["trade_date"],
                    r["factor_id"],
                    r["model"],
                    float(r["coefficient"]),
                    Jsonb(r),
                )
                for r in read_csv(src / "weights.csv")
            ),
        )
        cur.executemany(
            "INSERT INTO agent2.reopen_predictions VALUES (%s,%s,%s,%s,%s,%s)",
            (
                (
                    run,
                    r["trade_date"],
                    r["ticker"],
                    int(r["horizon_min"]),
                    number(r["expected_return"]),
                    number(r["actual_return"]),
                )
                for r in read_csv(src / "path_estimates.csv")
            ),
        )
    return run


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["financials", "export", "market", "store"])
    parser.add_argument("--delay-minutes", type=int, default=3)
    parser.add_argument("--mode", choices=["live", "backfill"], default="live")
    args = parser.parse_args()
    src = ROOT / "data" / args.mode
    if (src / "SYNTHETIC").exists():
        raise SystemExit("Refusing demo data")
    with connection() as conn:
        if args.action == "market":
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
            export_market(conn, src)
            return
        conn.execute((ROOT / "db/schema.sql").read_text())
        if args.action == "financials":
            financials(conn, src)
        if args.action == "export":
            conn.commit()
            conn.autocommit = True
            export(conn, src, args.mode, args.delay_minutes)
        if args.action == "store":
            print(store(conn, ROOT / "results" / args.mode, args.mode))


if __name__ == "__main__":
    main()
