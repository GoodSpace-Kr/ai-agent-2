"""Insert sourced historical examples, separate from synthetic test news."""

from app import database, rag
from app.schemas import Event
from app.catalog import DATA, read_json


def main():
    entries = read_json(DATA / "history.json")
    for d in entries:
        event = Event.model_validate(d)
        with database.connection() as conn:
            found = conn.execute(
                "SELECT 1 FROM agent2.document_chunks WHERE model=%s AND event_id=%s",
                (rag.MODEL, event.event_id),
            ).fetchone()
        if not found:
            database.save_event(event, rag.embed(database.event_text(event)))
    print("기존 문서 추가 색인", database.reindex_missing())
    print("공식 발표 기반 과거 사건", len(entries), "건 색인 완료")


if __name__ == "__main__":
    main()
