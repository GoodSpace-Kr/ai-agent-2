"""CSV exchange between the Agent 2 database and the isolated research process."""

import argparse, csv, hashlib, json, math, os
from datetime import datetime
from pathlib import Path
from psycopg.types.json import Jsonb
from app.database import connection
from app.catalog import ROOT, SYMBOLS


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


def export(conn, src):
    src.mkdir(exist_ok=True, parents=True)
    tmp = src / "events.csv.staging"
    with conn.cursor().copy(
        """COPY (
      SELECT o.ticker,o.event_id,o.available_at,a.stored_at AS scored_at,
             o.factor_id,o.factor_value,o.state
      FROM factor_api.observations o JOIN agent2.articles a ON a.batch_id=o.batch_id
      ORDER BY o.available_at,o.event_id,o.factor_id,o.ticker
      ) TO STDOUT WITH CSV HEADER"""
    ) as stream, tmp.open("wb") as out:
        for chunk in stream:
            out.write(chunk)
    if (src / "events.csv").exists() and (
        src / "events.csv"
    ).read_bytes() != tmp.read_bytes():
        original = (src / "events.csv").read_bytes()
        (
            src / ("events-" + hashlib.sha256(original).hexdigest()[:16] + ".backup")
        ).write_bytes(original)
    os.replace(tmp, src / "events.csv")


def store(conn, src):
    summary = json.loads((src / "summary.json").read_text())
    if summary.get("synthetic") is not False:
        raise ValueError("Synthetic study cannot be stored")
    names = [
        "daily_factors",
        "weights",
        "path_estimates",
        "validation",
        "predictions",
        "contributions",
        "windows",
    ]
    run = hashlib.sha256(
        (src / "summary.json").read_bytes()
        + b"".join((src / (name + ".csv")).read_bytes() for name in names)
    ).hexdigest()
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
                    ),
                )
                for r in read_csv(src / "daily_factors.csv")
            ),
        )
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
    parser.add_argument("action", choices=["financials", "export", "store"])
    args = parser.parse_args()
    src = ROOT / "data/live"
    if (src / "SYNTHETIC").exists():
        raise SystemExit("Refusing demo data")
    with connection() as conn:
        conn.execute((ROOT / "db/schema.sql").read_text())
        if args.action == "financials":
            financials(conn, src)
        if args.action == "export":
            export(conn, src)
        if args.action == "store":
            print(store(conn, ROOT / "results/live"))


if __name__ == "__main__":
    main()
