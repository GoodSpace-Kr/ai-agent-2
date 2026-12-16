"""Index the starter documents and test search without inserting a sample event."""

from app import catalog, database, rag
from app.schemas import Event


def main():
    model = rag.setting("EMBEDDING_MODEL")
    print("OpenAI", model, rag.DIMENSIONS)
    database.initialize()
    sample = Event.model_validate_json(
        (catalog.DATA / "samples/product.json").read_text()
    )
    docs = database.search(sample, rag.embed(database.event_text(sample)))
    expected = {d["doc_id"] for d in catalog.search_documents()}
    with database.connection() as conn:
        rows = conn.execute(
            """SELECT doc_id, vector_dims(embedding)
            FROM agent2.document_chunks WHERE model=%s AND doc_id=ANY(%s)""",
            (model, sorted(expected)),
        ).fetchall()
    if (
        {r[0] for r in rows} != expected
        or {r[1] for r in rows} != {rag.DIMENSIONS}
        or not docs
    ):
        raise SystemExit("색인 또는 검색 결과를 확인해 줘.")
    print(f"검증한 기업 자료 {len(rows)}건, 벡터 {rows[0][1]}차원")
    print("테슬라 출시 예시로 검색한 상위 문서", [d["doc_id"] for d in docs[:3]])
    print(
        "검색 준비 완료. 가상 사건은 저장하지 않았어. 이 단계에서는 채팅 모델을 호출하지 않았어."
    )


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError) as exc:
        raise SystemExit(str(exc)) from None
