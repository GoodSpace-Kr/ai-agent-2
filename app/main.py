import os
from typing import Literal
from threading import Lock
from fastapi import FastAPI, HTTPException
from app.catalog import FACTORS, SYMBOLS
from research.overnight import DELTA_POLICY
from app import database, rag, market
from app.mapping import map_event
from app.schemas import Event, Result, NewsResponse, Symbol, Observation
from app.extract import Article, process, MODEL

app = FastAPI(title="AI Agent 2 · 뉴스, 주가, 재무제표", version="1.3.0")
app.include_router(market.router)
MODE = os.getenv("AGENT_MODE", "rag")
_locks = [Lock() for _ in range(64)]


@app.get("/health")
def health():
    return {
        "scorePolicy": DELTA_POLICY,
        "mode": MODE,
        "symbols": sorted(SYMBOLS),
        "factor_count": len(FACTORS),
        "chat": MODEL if MODE == "rag" else None,
        "embedding": rag.MODEL,
    }


@app.get("/v1/factors")
def factors():
    return list(FACTORS.values())


@app.get("/v1/factors/{ticker}", summary="종목별 최신 Live 팩터 관측값 최대 500건")
def ticker_factors(ticker: Symbol) -> list[Observation]:
    try:
        return database.observations(ticker)
    except RuntimeError as exc:
        raise HTTPException(503, str(exc)) from exc


@app.post(
    "/v1/news",
    summary="Agent 1의 extract-v1 기사 분석",
    responses={
        200: {
            "model": NewsResponse,
            "description": "분석 결과 및 Live 종목별 예상 수익률",
        },
        409: {"description": "같은 기사 ID에 다른 원본이 저장되어 있음"},
        503: {"description": "DB 또는 모델 호출 실패"},
    },
)
def news(
    article: Article,
    persist: bool = False,
    timeline: Literal["live", "backfill"] = "live",
):
    """기본값은 미리보기입니다. 저장은 persist=true로 요청합니다. Backfill에는 publishedAt이 필수이며 Live 기사와 팩터 관측값은 한 트랜잭션에서 저장합니다.

    Live 정성 점수의 변경분은 factorDeltas에 담고 mappings.value에는 원점수를 보존합니다.
    Live의 returnForecast.predictions는 다음 야간 거래 재개 후 15분간의 종목별 예상 수익률입니다.
    expectedReturn은 소수 단위(0.012 = +1.2%)이며 계산할 수 없으면 null과 사유를 반환합니다.
    """
    try:
        with _locks[int(article.key(timeline)[:2], 16) % len(_locks)]:
            return process(article, MODE, persist, timeline=timeline)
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
    if result.get("synthetic") is not False or result.get("mode", "live") != "live":
        raise HTTPException(404, "실데이터 결과가 없습니다.")
    return result
