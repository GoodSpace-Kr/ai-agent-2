"""Validate a JSONL archive before scoring. Replay in publication order, one commit per article."""

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from pydantic import AwareDatetime, TypeAdapter

from app.database import connection, EventConflict
from app.extract import Article, digest, process
from app.catalog import ROOT
from scripts.ingest import extract_raw
from scripts.research_db import export, financials


def replay(path, raw=False):
    timestamps = TypeAdapter(AwareDatetime)
    now = datetime.now(timezone.utc)
    index = {}
    # Keep only offsets and digests in memory, even for a multi-year archive.
    with path.open("rb") as stream:
        while True:
            offset = stream.tell()
            line = stream.readline()
            if not line:
                break
            if not line.strip():
                continue
            data = json.loads(line)
            if raw:
                if not all(
                    isinstance(data.get(k), str) and data[k].strip()
                    for k in ("newsId", "source", "title", "content")
                ):
                    raise ValueError("Missing raw news fields")
                published = timestamps.validate_python(data.get("publishedAt"))
                identity = (data["source"], data["newsId"])
            else:
                article = Article.model_validate(data)
                published = article.publishedAt
                if article.availableAt and article.availableAt > now:
                    raise ValueError("Future availableAt in archive")
                identity = (article.source, article.newsId)
            if not published or published > now:
                raise ValueError("Backfill requires a past publishedAt with timezone")
            if identity[0].strip().casefold() in {
                "synthetic",
                "demo",
                "sample",
                "test",
            }:
                raise ValueError("Synthetic news cannot be persisted")
            checksum = digest(data)
            if identity in index and index[identity][2] != checksum:
                raise EventConflict(f"Conflicting input for {identity}")
            index[identity] = (published, offset, checksum)
        if not index:
            raise ValueError("Empty news archive")
        for i, (published, offset, checksum) in enumerate(sorted(index.values()), 1):
            stream.seek(offset)
            data = json.loads(stream.readline())
            if digest(data) != checksum:
                raise ValueError("News archive changed during replay")
            article = Article.model_validate(extract_raw(data) if raw else data)
            if raw and (article.publishedAt, article.source, article.newsId) != (
                published,
                data["source"],
                data["newsId"],
            ):
                raise ValueError(
                    "Agent 1 changed the article identity or publication time"
                )
            process(article, "rag", persist=True, timeline="backfill")
            if i % 100 == 0 or i == len(index):
                print(f"Backfill {i}/{len(index)}", flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("news", type=Path, help="One extract-v1 article per JSONL line")
    parser.add_argument(
        "--raw", action="store_true", help="Extract raw JSONL via Agent 1"
    )
    parser.add_argument(
        "--market-db",
        action="store_true",
        help="Use shared DB financials without importing CSV",
    )
    parser.add_argument("--delay-minutes", type=int, default=3)
    args = parser.parse_args()
    src = ROOT / "data/backfill"
    if (src / "SYNTHETIC").exists():
        raise SystemExit("Refusing demo data")
    with connection() as conn:
        conn.execute((ROOT / "db/schema.sql").read_text())
        if not args.market_db and (src / "financials.csv").exists():
            financials(conn, src)
    replay(args.news, args.raw)
    with connection() as conn:
        conn.autocommit = True
        export(conn, src, "backfill", args.delay_minutes)


if __name__ == "__main__":
    main()
