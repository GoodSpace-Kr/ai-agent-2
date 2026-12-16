from app.catalog import FACTORS, RELATIONS, SYMBOLS, available
from app.schemas import Event, Mapping, Proposals, Result

DIRECT = {
    "contract_signed": "F57",
    "contract_terminated": "F57",
    "product_launch": "F58",
    "management_change": "F59",
    "share_buyback": "F60",
}


def direct_candidates(event: Event) -> list[Mapping]:
    factor_id = DIRECT.get(event.event_type)
    if factor_id is None:
        return []
    return [
        Mapping(
            ticker=ticker,
            factor_id=factor_id,
            evidence_ids=event.source_ids,
            reason=event.event_type,
        )
        for ticker in sorted(SYMBOLS.intersection(event.companies))
    ]


def customer_capex(event: Event, relations: list[dict]) -> list[Mapping]:
    metric = event.metric
    if not metric or metric.previous == 0 or len(event.companies) != 1:
        return []
    customer = event.companies[0]
    outputs = []
    seen = set()
    for relation in relations:
        supplier = relation["supplier"]
        if (
            relation["customer"] != customer
            or supplier not in SYMBOLS
            or supplier in seen
            or relation["topic"] != event.topic
            or not available(relation, event.as_of)
        ):
            continue
        outputs.append(
            Mapping(
                ticker=supplier,
                factor_id="F80",
                evidence_ids=[*event.source_ids, relation["doc_id"]],
                reason=f"{customer}의 {metric.period} {event.topic} 투자 전망 수정률",
                value=(metric.current - metric.previous) / metric.previous,
                unit="ratio",
                status="CALCULATED",
            )
        )
        seen.add(supplier)
    return outputs


def validate_proposals(
    event: Event, docs: list[dict], proposals: Proposals
) -> list[Mapping]:
    allowed = {d["doc_id"]: d for d in docs if available(d, event.as_of)}
    outputs = []
    seen = set()
    for item in proposals.mappings:
        key = (item.ticker, item.factor_id)
        if key in seen or item.ticker not in SYMBOLS:
            continue
        if FACTORS.get(item.factor_id, {}).get("route") != "semantic":
            continue
        ids = set(item.evidence_ids)
        if not ids.intersection(event.source_ids) or ids.difference(
            allowed, event.source_ids
        ):
            continue
        evidence = [allowed[i] for i in ids.intersection(allowed)]
        direct = item.ticker in event.companies
        if item.factor_id in {"F76", "F77", "F78"}:
            role = {
                "F76": ("supplier", "customer"),
                "F77": ("customer", "supplier"),
                "F78": ("competitor", "company"),
            }[item.factor_id]
            if not any(
                d.get(role[0]) == item.ticker
                and d.get(role[1]) in event.companies
                and d.get("topic") == event.topic
                for d in evidence
            ):
                continue
        elif not direct and not any(d.get("ticker") == item.ticker for d in evidence):
            continue
        seen.add(key)
        scored = item.value is not None
        outputs.append(
            Mapping(
                **item.model_dump(),
                status="SCORED" if scored else "REVIEW",
                unit="score" if scored else None,
            )
        )
    return outputs


def map_event(event: Event, mode: str) -> Result:
    if mode not in {"rules", "rag"}:
        raise ValueError("AGENT_MODE must be rules or rag")
    status = "UNMAPPED"
    if mode == "rag":
        from app import database
        from app.rag import embed, propose

        vector = embed(database.event_text(event))
    if event.event_type == "capex_guidance_revision":
        relations = database.relationships(event) if mode == "rag" else RELATIONS
        mappings = customer_capex(event, relations)
        status = "PENDING_EVIDENCE"
    elif mode == "rag":
        docs = database.search(event, vector)
        proposals = propose(event, docs)
        mappings = validate_proposals(event, docs, proposals)
        if proposals.mappings and not mappings:
            status = "PENDING_EVIDENCE"
    else:
        mappings = direct_candidates(event)
    if mode == "rag":
        database.save_event(event, vector)
    return Result(
        event_id=event.event_id,
        as_of=event.as_of,
        mode=mode,
        status="MAPPED" if mappings else status,
        mappings=mappings,
    )
