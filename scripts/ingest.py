"""Send extract-v1 from stdin/file or ask the existing Agent 1 service to extract raw news."""

import argparse, json, sys, os
from pathlib import Path
import httpx
from app.extract import Article, process
from app import database


def extract_raw(raw):
    res = httpx.post(
        os.getenv("AGENT1_URL", "http://127.0.0.1:8000/v1/extract"),
        json=raw,
        timeout=200,
        trust_env=False,
    )
    res.raise_for_status()
    return res.json()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("input", nargs="?", default="data/samples/extract-v1.json")
    parser.add_argument("--raw", action="store_true", help="call Agent 1 /v1/extract")
    parser.add_argument(
        "--live",
        action="store_true",
        help="use OpenAI embeddings, PostgreSQL and OpenAI scoring",
    )
    parser.add_argument(
        "--persist",
        action="store_true",
        help="store real news and forward it to Spring",
    )
    args = parser.parse_args()
    raw = json.loads(
        sys.stdin.read() if args.input == "-" else Path(args.input).read_text()
    )
    if args.raw:
        raw = extract_raw(raw)
    article = Article.model_validate(raw)
    result = process(article, "rag" if args.live else "rules", args.persist)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.persist:
        print("Spring 전송 건수", database.dispatch(), file=sys.stderr)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, httpx.HTTPError, database.EventConflict) as exc:
        raise SystemExit(str(exc)) from None
