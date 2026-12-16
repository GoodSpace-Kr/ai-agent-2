import json
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "data"
load_dotenv(ROOT / ".env")


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8"))


catalog = read_json(DATA / "factor_definitions.json")
FACTORS = {row["factor_id"]: row for row in catalog["factors"]}
SYMBOLS = set(catalog["initial_symbols"])
RELATIONS = read_json(DATA / "relationships.json")


def available(document, as_of):
    timestamp = datetime.fromisoformat(document["available_at"].replace("Z", "+00:00"))
    return timestamp <= as_of


def search_documents():
    documents = []
    for ticker in sorted(SYMBOLS):
        profile = read_json(DATA / "companies" / f"{ticker}.json")
        for doc in profile["documents"]:
            documents.append({**doc, "ticker": ticker, "kind": "profile"})
    for row in RELATIONS:
        documents.append({**row, "kind": "relationship"})
    return documents
