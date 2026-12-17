"""Write events.csv to stdout with publication and actual scoring times."""

import argparse
import sys
from app.database import connection
from scripts.research_db import write_events

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--mode", choices=["live", "backfill"], default="live")
    args = parser.parse_args()
    with connection() as conn:
        conn.autocommit = True
        write_events(conn, sys.stdout.buffer, args.mode)
