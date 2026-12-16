import os
from threading import Lock
from fastapi import FastAPI, HTTPException
from app.catalog import FACTORS, SYMBOLS
from app import database, rag
from app.mapping import map_event
from app.schemas import Event, Result
from app.extract import Article, process, MODEL

app = FastAPI(title="AI Agent 2 · extract-v1", version="1.0.0")
MODE = os.getenv("AGENT_MODE", "rag")
_locks = [Lock() for _ in range(64)]


@app.get("/health")
def health():
    return {
        "mode": MODE,
        "symbols": sorted(SYMBOLS),
        "factor_count": len(FACTORS),
        "chat": MODEL if MODE == "rag" else None,
        "embedding": rag.MODEL,
    }


@app.get("/v1/factors")
def factors():
    return list(FACTORS.values())


@app.post("/v1/news")
def news(article: Article, persist: bool = False):
    """Preview by default. A stored real article is also enqueued for the backend."""
    try:
        with _locks[int(article.key()[:2], 16) % len(_locks)]:
            return process(article, MODE, persist)
    except database.EventConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post("/v1/factor-mappings")
def factor_mappings(event: Event | Article) -> Result | dict:
    if isinstance(event, Article):
        return news(event)
    try:
        return map_event(event, MODE)
    except database.EventConflict as exc:
        raise HTTPException(409, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.get("/v1/research/reopen")
def latest_reopen():
    import json
    from app.catalog import ROOT

    file = ROOT / "results/live/latest.json"
    if not file.exists():
        raise HTTPException(404, "야간 거래 재개 연구 결과가 없습니다.")
    result = json.loads(file.read_text())
    if result.get("synthetic") is not False:
        raise HTTPException(404, "실데이터 결과가 없습니다.")
    return result
