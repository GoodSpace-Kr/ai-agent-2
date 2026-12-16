"""OpenAI embeddings. All vector lookups are scoped to the embedding model."""

import json
import math
import os

import httpx
from app import catalog, openai_chat
from app.schemas import Event, Proposals

MODEL = "text-embedding-3-small"
DIMENSIONS = 1536


def setting(key):
    if key == "EMBEDDING_MODEL":
        return MODEL
    value = os.getenv(key)
    if not value:
        raise RuntimeError(f".env의 {key}를 설정하세요.")
    return value


def embed(text):
    if not text.strip():
        raise ValueError("빈 문서를 임베딩할 수 없습니다.")
    try:
        response = httpx.post(
            "https://api.openai.com/v1/embeddings",
            json={
                "input": text,
                "model": MODEL,
                "encoding_format": "float",
                "dimensions": DIMENSIONS,
            },
            headers={"Authorization": "Bearer " + openai_chat.read_key()},
            timeout=75,
            trust_env=False,
            follow_redirects=False,
        )
    except httpx.RequestError:
        raise RuntimeError("OpenAI 임베딩 API 연결 실패") from None
    if response.status_code != 200:
        raise RuntimeError(f"OpenAI 임베딩 HTTP {response.status_code}")
    try:
        obj = response.json()
        values = obj["data"][0]["embedding"]
        if (
            obj["model"] != MODEL
            or not isinstance(values, list)
            or len(values) != DIMENSIONS
            or not any(values)
            or not all(type(x) in (float, int) and math.isfinite(x) for x in values)
        ):
            raise ValueError()
        return json.dumps(values, allow_nan=False)
    except (KeyError, IndexError, ValueError, TypeError, OverflowError):
        raise RuntimeError("OpenAI 임베딩 모델 또는 차원 검증 실패") from None


def propose(event: Event, docs: list[dict], facts=None) -> Proposals:
    return openai_chat.propose(event, docs, facts)
