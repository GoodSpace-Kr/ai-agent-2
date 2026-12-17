"""Start FastAPI after indexing and migrating the Live ledger."""

import argparse
import json
import uvicorn
from app.catalog import DATA
from app.extract import Article, process
from app import database
from app.openai_chat import read_key
from scripts import index_db, seed


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="verify services and exit")
    parser.add_argument(
        "--skip-demo", action="store_true", help="no paid synthetic requests"
    )
    args = parser.parse_args()
    read_key()
    index_db.main()
    seed.main()
    print("기존 Live 배치 복구", database.recover_live())
    from app.live_delta import bootstrap

    print("기존 Live 변경분 판정", bootstrap())
    if not args.skip_demo:
        article = Article.model_validate_json(
            (DATA / "samples/extract-v1.json").read_text()
        )
        result = process(article, "rag", False)
        rows = {
            m["factor_id"]: m
            for e in result["events"]
            for m in e["mappings"]
            if m["ticker"] == "NVDA"
        }
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if "F80" not in rows or abs(rows["F80"]["value"] - 1 / 3) >= 1e-9:
            raise RuntimeError("데모의 F80 계산과 관계 문서를 확인하세요.")
        if rows.get("F76", {}).get("status") == "SCORED":
            print(
                f"실연결 데모 성공 · OpenAI 응답 2건 · F80 33.33% · F76 {rows['F76']['value']:+.3f}"
            )
        elif args.check:
            raise RuntimeError("데모에서 F76 점수가 없어 검토가 필요합니다.")
        else:
            print("데모에서 F76 점수가 없어 검토가 필요합니다. 서버는 계속 실행합니다.")
    if not args.check:
        uvicorn.run("app.main:app", host="127.0.0.1", port=8002)


if __name__ == "__main__":
    try:
        run()
    except (ValueError, RuntimeError, database.EventConflict) as exc:
        raise SystemExit(str(exc)) from None
