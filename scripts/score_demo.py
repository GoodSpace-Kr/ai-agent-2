"""Single OpenAI call with a synthetic purchase and a local relationship. No DB writes."""

from datetime import datetime, timezone
import json
from app.catalog import DATA, RELATIONS, read_json
from app.extract import Article, applicable, decide, normalize, scoring_facts
from app.openai_chat import MODEL, propose


def main():
    article = Article.model_validate(read_json(DATA / "samples/extract-v1.json"))
    if not article.synthetic:
        raise SystemExit("합성 데모 자료만 허용합니다.")
    record = next(r for r in article.events if r.kind == "PURCHASE_CHANGE")
    event = normalize(article, record, datetime.now(timezone.utc))
    docs = applicable(event, record, RELATIONS)
    if not docs:
        raise SystemExit("현재 시점에 사용할 수 있는 GPU 공급 관계가 없습니다.")
    try:
        proposals = propose(event, docs, scoring_facts(record, docs))
    except RuntimeError as exc:
        raise SystemExit(str(exc)) from None
    rows = decide(event, record, RELATIONS, proposals, docs)
    print(
        json.dumps(
            dict(model=MODEL, mappings=[m.model_dump() for m in rows]),
            ensure_ascii=False,
            indent=2,
        )
    )
    if not any(
        m.ticker == "NVDA" and m.factor_id == "F76" and m.status == "SCORED"
        for m in rows
    ):
        raise SystemExit("유효한 NVDA F76 점수가 없어 검토가 필요합니다.")


if __name__ == "__main__":
    main()
