"""The agreed extract-v1 is accepted verbatim. Time metadata is independent of event periods."""

import hashlib
import json
import re
from datetime import datetime, timezone
from decimal import Decimal
from typing import Literal

from pydantic import AwareDatetime, Field, model_validator
from app import database, rag
from app.catalog import RELATIONS, available
from app.mapping import customer_capex, validate_proposals
from app.openai_chat import MODEL
from app.schemas import Event, Mapping, Revision, StrictModel, Text


class Record(StrictModel):
    kind: Literal[
        "CAPEX_CHANGE",
        "PURCHASE_CHANGE",
        "DELIVERY_CHANGE",
        "FACILITY_EXPANSION",
        "EARNINGS",
        "PRODUCT",
        "REGULATION",
        "SUPPLY",
        "OTHER",
    ]
    subject: Text
    related: list[Text] = Field(max_length=32)
    status: Literal["PLANNED", "OBSERVED", "RUMOR", "UNKNOWN"]
    direction: Literal["UP", "DOWN", "UNCHANGED", "UNKNOWN"]
    topic: Text | None
    previousText: Text | None
    newText: Text | None
    periodText: Text | None
    evidence: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def spans(self):
        for s in [
            self.subject,
            *self.related,
            self.topic,
            self.previousText,
            self.newText,
            self.periodText,
        ]:
            if s and s not in self.evidence:
                raise ValueError("각 추출 문자열은 evidence에 포함되어야 합니다.")
        return self


class Article(StrictModel):
    newsId: Text
    source: Text
    version: Literal["extract-v1"]
    model: Text
    events: list[Record] = Field(max_length=8)
    publishedAt: AwareDatetime | None = None
    availableAt: AwareDatetime | None = None
    inputHash: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")

    @model_validator(mode="after")
    def timing(self):
        if (
            self.publishedAt
            and self.availableAt
            and self.publishedAt > self.availableAt
        ):
            raise ValueError("availableAt은 publishedAt보다 빠를 수 없습니다.")
        return self

    @property
    def synthetic(self):
        return self.source.casefold() in {"synthetic", "demo", "sample", "test"}

    def key(self, timeline="live"):
        identity = [self.source, self.newsId, self.version]
        # Preserve pre-existing live IDs and isolate replay caches and vectors.
        return digest(identity if timeline == "live" else [timeline, *identity])


def digest(x):
    return hashlib.sha256(
        json.dumps(
            x, sort_keys=True, ensure_ascii=False, separators=(",", ":")
        ).encode()
    ).hexdigest()


ALIASES = {
    "meta": "META",
    "meta platforms": "META",
    "meta platforms, inc.": "META",
    "메타": "META",
    "nvda": "NVDA",
    "nvidia": "NVDA",
    "nvidia corporation": "NVDA",
    "엔비디아": "NVDA",
    "tsla": "TSLA",
    "tesla": "TSLA",
    "tesla, inc.": "TSLA",
    "테슬라": "TSLA",
    "msft": "MSFT",
    "microsoft": "MSFT",
    "마이크로소프트": "MSFT",
}
TOPICS = {
    "ai infrastructure": "ai_infrastructure",
    "ai datacenter": "ai_infrastructure",
    "ai data center": "ai_infrastructure",
    "ai 인프라": "ai_infrastructure",
    "gpu": "gpu",
    "gpus": "gpu",
    "nvidia gpus": "gpu",
}
SCALES = {
    "": 1,
    "k": 1000,
    "million": 10**6,
    "m": 10**6,
    "billion": 10**9,
    "b": 10**9,
    "bn": 10**9,
    "trillion": 10**12,
    "t": 10**12,
    "억": 10**8,
    "조": 10**12,
}


def money(text):
    m = re.fullmatch(
        r"(US\$|\$|USD|EUR|€|KRW|₩)?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*(million|billion|trillion|bn|[kmbt억조])?\s*(USD|EUR|KRW|달러|원)?",
        text or "",
        re.I,
    )
    if not m:
        return None
    pre, number, scale, post = m.groups()
    aliases = {
        "$": "USD",
        "US$": "USD",
        "달러": "USD",
        "₩": "KRW",
        "원": "KRW",
        "€": "EUR",
    }
    codes = {aliases.get(c.upper(), c.upper()) for c in [pre, post] if c}
    if len(codes) != 1:
        return None
    amount = Decimal(number.replace(",", "")) * SCALES[(scale or "").lower()]
    return (codes.pop(), amount) if amount < 10**25 else None


def revision(r):
    if r.kind != "CAPEX_CHANGE" or r.status != "PLANNED" or not r.periodText:
        return None
    old, new = money(r.previousText), money(r.newText)
    if not old or not new or old[0] != new[0] or old[1] <= 0:
        return None
    direction = "UP" if new[1] > old[1] else "DOWN" if new[1] < old[1] else "UNCHANGED"
    if direction != r.direction:
        return None
    # Do not confuse cross-year changes with revisions of the same plan.
    years = set(re.findall(r"\b(?:19|20)\d{2}\b", r.evidence))
    if r.evidence.find(r.previousText) > r.evidence.find(r.newText):
        # A reversed quote can still be valid ("to ... from ..."). Require review unless explicit.
        if not re.search(
            r"\bto\s+"
            + re.escape(r.newText)
            + r"\s+from\s+"
            + re.escape(r.previousText),
            r.evidence,
            re.I,
        ):
            return None
    if len(years) > 1 or len(set(re.findall(r"\bQ[1-4]\b", r.evidence, re.I))) > 1:
        return None
    return Revision(
        period=r.periodText, unit=old[0], previous=float(old[1]), current=float(new[1])
    )


def normalize(article, record, stamp, timeline="live"):
    symbol = ALIASES.get(record.subject.casefold())
    topic = (record.topic or "unknown").casefold().replace("_", " ")
    topic = TOPICS.get(topic, topic.replace(" ", "_"))
    kind = {
        "CAPEX_CHANGE": "capex_guidance_revision",
        "PURCHASE_CHANGE": "purchase_change",
    }.get(record.kind, record.kind.lower())
    source_id = "news:" + article.key(timeline)
    return Event(
        event_id=source_id + ":" + digest(record.model_dump()),
        source_ids=[source_id],
        published_at=article.publishedAt or stamp,
        available_at=stamp,
        as_of=stamp,
        companies=[symbol] if symbol else [],
        event_type=kind,
        topic=topic,
        summary=record.evidence,
        metric=revision(record),
    )


def applicable(event, r, relations):
    counterpart = {ALIASES.get(x.casefold()) for x in r.related}
    return [
        d
        for d in relations
        if d["customer"] in event.companies
        and d["topic"] == event.topic
        and available(d, event.as_of)
        and (r.kind != "PURCHASE_CHANGE" or d["supplier"] in counterpart)
    ]


def scoring_facts(r, links):
    facts = r.model_dump()
    if r.kind == "PURCHASE_CHANGE":
        facts["scoring_targets"] = [
            dict(ticker=d["supplier"], factor_id="F76", relationship_doc_id=d["doc_id"])
            for d in links
            if r.status in {"PLANNED", "OBSERVED"}
        ]
    return facts


def decide(event, r, relations, proposals, docs):
    links = applicable(event, r, relations)
    rows = []
    if r.kind == "CAPEX_CHANGE":
        rows = customer_capex(event, links)
    elif r.kind == "PURCHASE_CHANGE" and r.status in {"PLANNED", "OBSERVED"}:
        for d in links:
            rows.append(
                Mapping(
                    ticker=d["supplier"],
                    factor_id="F76",
                    evidence_ids=[*event.source_ids, d["doc_id"]],
                    reason=f"{d['customer']} 고객사의 {r.topic} 구매 관련 사건 ({r.status}, {r.direction}). 검증된 점수가 없어 검토가 필요합니다.",
                )
            )
    if proposals is not None:
        for item in validate_proposals(event, docs, proposals):
            if item.factor_id == "F76":
                if r.kind == "CAPEX_CHANGE":
                    continue
                if r.kind == "PURCHASE_CHANGE" and (
                    r.status not in {"PLANNED", "OBSERVED"}
                    or not any(
                        d["supplier"] == item.ticker
                        and d["doc_id"] in item.evidence_ids
                        for d in links
                    )
                ):
                    continue
            if r.kind in {"CAPEX_CHANGE", "PURCHASE_CHANGE"} and item.factor_id in {
                "F57",
                "F58",
                "F60",
                "F77",
            }:
                continue
            rows.append(item)
    rows = list({(m.ticker, m.factor_id): m for m in rows}.values())
    return rows


def process(article, mode, persist=False, now=None, *, timeline="live"):
    if mode not in {"rag", "rules"}:
        raise ValueError("AGENT_MODE는 rag 또는 rules로 설정하세요.")
    if timeline not in {"live", "backfill"}:
        raise ValueError("timeline must be live or backfill")
    received = (article.availableAt or now or datetime.now(timezone.utc)).astimezone(
        timezone.utc
    )
    stamp = received
    if timeline == "backfill":
        if article.publishedAt is None:
            raise ValueError("Backfill에는 publishedAt이 필요합니다.")
        # All retrieval, financial context and history use publication time.
        stamp = article.publishedAt.astimezone(timezone.utc)
    if article.publishedAt and article.publishedAt > received:
        raise ValueError("발행 시각이 수신 시각보다 늦습니다.")
    if persist and (mode != "rag" or article.synthetic):
        raise ValueError("저장은 실제 기사와 rag 모드에서만 가능합니다.")
    if persist and max(received, stamp) > datetime.now(timezone.utc):
        raise ValueError("미래 시점의 기사는 저장할 수 없습니다.")
    if persist:
        cached = database.get_article(article, timeline)
        if cached is not None:
            return cached
    results, pending, seen = [], [], set()
    attention_seen = set()
    for i, r in enumerate(article.events):
        event = normalize(article, r, stamp, timeline)
        if event.event_id in seen:
            results.append(
                {
                    "index": i,
                    "eventId": event.event_id,
                    "status": "DUPLICATE",
                    "mappings": [],
                }
            )
            continue
        seen.add(event.event_id)
        proposals = None
        docs = []
        related = RELATIONS
        if mode == "rag":
            vector = rag.embed(database.event_text(event))
            related = database.relationships(event)
            hits = database.search(event, vector, timeline)
            links = applicable(event, r, related)
            docs = list({d["doc_id"]: d for d in [*hits, *links]}.values())
            facts = scoring_facts(r, links)
            if not article.synthetic:
                facts["financial_context"] = database.financials_at(
                    set(event.companies) | {d["supplier"] for d in links},
                    event.as_of,
                )
            proposals = rag.propose(event, docs, facts)
            pending.append((event, vector, r.model_dump()))
        rows = decide(event, r, related, proposals, docs)
        if mode == "rag" and not article.synthetic:
            for metric in database.news_stats(event, vector, timeline):
                if metric.factor_id == "F63":
                    if metric.ticker in attention_seen:
                        continue
                    attention_seen.add(metric.ticker)
                rows.append(metric)
        state = (
            "MAPPED"
            if rows
            else (
                "PENDING_EVIDENCE"
                if r.kind in {"CAPEX_CHANGE", "PURCHASE_CHANGE"}
                else "UNMAPPED"
            )
        )
        results.append(
            dict(
                index=i,
                eventId=event.event_id,
                kind=r.kind,
                subject=r.subject,
                ticker=event.companies[0] if event.companies else None,
                topic=event.topic,
                status=state,
                eventStatus=r.status,
                direction=r.direction,
                evidence=r.evidence,
                metric=event.metric.model_dump() if event.metric else None,
                documents=[d["doc_id"] for d in docs],
                proposedCount=(
                    len(proposals.mappings) if proposals is not None else None
                ),
                mappings=[m.model_dump() for m in rows],
            )
        )
    result = dict(
        newsId=article.newsId,
        source=article.source,
        version=article.version,
        batchId=article.key(timeline),
        extractorModel=article.model,
        mapperModel=MODEL if mode == "rag" else None,
        embeddingModel=rag.MODEL if mode == "rag" else None,
        scoringVersion="semantic-v1" if mode == "rag" else None,
        mode=mode,
        timeline=timeline,
        synthetic=article.synthetic,
        publishedAt=article.publishedAt.isoformat() if article.publishedAt else None,
        availableAt=received.isoformat(),
        scoredAt=datetime.now(timezone.utc).isoformat(),
        contextAsOf=stamp.isoformat(),
        timeBasis="provided" if article.availableAt else "received",
        persisted=persist,
        events=results,
    )
    if timeline == "live":
        from app.forecast import forecast

        if (
            mode == "rag"
            and not article.synthetic
            and any(m["status"] == "SCORED" for e in results for m in e["mappings"])
        ):
            from app.live_delta import finish_live

            return finish_live(article, result, pending)
        result["returnForecast"] = forecast(result)
    if persist:
        return database.commit_article(article, result, pending)
    return result
