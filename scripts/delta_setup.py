"""One-time production cutover. Never replace manual CSV inputs or historical outputs."""

import argparse
import shutil
from datetime import datetime, timezone

from app import database
from app.catalog import ROOT
from app.forecast import WEIGHTS
from app.live_delta import bootstrap
from research.overnight import DELTA_POLICY
from scripts.research_db import export, export_market, store


def readiness(conn):
    now = datetime.now(timezone.utc)
    if conn.execute(WEIGHTS, (now.date(), now, now)).fetchone():
        return "READY"
    if not conn.execute(
        """SELECT 1 FROM agent2.articles a,
             LATERAL jsonb_array_elements(a.result->'events') e,
             LATERAL jsonb_array_elements(e->'mappings') m
           WHERE a.result->>'timeline'='backfill' AND a.result->>'synthetic'='false'
             AND m->>'status'='SCORED' LIMIT 1"""
    ).fetchone():
        return "NO_BACKFILL_SCORES"
    if not conn.execute("SELECT 1 FROM agent2.minute_prices LIMIT 1").fetchone():
        return "NO_MINUTE_DATA"
    return "TRAIN"


def prepare(conn, dest):
    state = readiness(conn)
    if state != "TRAIN":
        return state
    src = ROOT / "data/backfill"
    if (src / "SYNTHETIC").exists():
        return "SYNTHETIC_INPUT"
    dest.mkdir(mode=0o700)
    for name in ("calendar.csv", "coverage.csv"):
        if (src / name).is_file():
            shutil.copyfile(src / name, dest / name)
    export(conn, dest, "backfill")
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        export_market(conn, dest)
    return state


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["prepare", "publish", "live"])
    parser.add_argument("folder", nargs="?")
    args = parser.parse_args()
    if args.action == "live":
        print("Live decisions migrated", bootstrap())
        return
    if not args.folder or not args.folder.startswith("delta-") or "/" in args.folder:
        parser.error("Use a new delta- directory name")
    with database.connection() as conn:
        if args.action == "prepare":
            conn.autocommit = True
            print(prepare(conn, ROOT / "data/backfill" / args.folder))
        else:
            run = store(conn, ROOT / "results/backfill" / args.folder, "backfill")
            summary = conn.execute(
                "SELECT summary FROM agent2.research_runs WHERE run_id=%s", (run,)
            ).fetchone()[0]
            if summary.get("score_policy") != DELTA_POLICY:
                raise RuntimeError("Unversioned model output")
            print("READY" if readiness(conn) == "READY" else "INSUFFICIENT_SAMPLES")


if __name__ == "__main__":
    main()
