"""Build one self-contained, read-only Swagger UI file from the reviewed API docs."""

import argparse
import html
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]


def documented_spec():
    spec = json.loads((ROOT / "docs/openapi.json").read_text())
    samples = [
        json.loads(block)
        for block in re.findall(
            r"```json\n(.*?)\n```", (ROOT / "docs/API.md").read_text(), re.S
        )
    ]
    examples = {}
    for sample in samples:
        if "data" in sample:
            examples["/v1/prices/minute"] = sample
        elif "date" in sample:
            examples["/v1/prices/daily"] = sample
        elif "fiscalYear" in sample:
            examples["/v1/financials"] = sample
        elif "newsId" in sample:
            examples["/v1/news"] = sample
    if len(examples) != 4:
        raise ValueError("Check JSON examples in docs/API.md")
    for path, example in examples.items():
        operation = spec["paths"][path]["post"]
        operation["requestBody"]["content"]["application/json"]["example"] = example
        if path == "/v1/news":
            response = next(s for s in samples if "returnForecast" in s)
            operation["responses"]["200"]["content"]["application/json"]["example"] = {
                "batchId": "a" * 64,
                "timeline": "live",
                "persisted": False,
                "events": [
                    {
                        "eventId": "example-event",
                        "mappings": [
                            {
                                "ticker": "NVDA",
                                "factor_id": "F61",
                                "status": "SCORED",
                                "value": 0.4,
                            }
                        ],
                    }
                ],
                **response,
            }
            continue
        count = len(example.get("data", [example]))
        responses = operation["responses"]
        responses["200"]["content"]["application/json"]["example"] = {
            "received": count,
            "inserted": count,
            "duplicates": 0,
        }
        responses["409"]["content"] = {
            "application/json": {
                "example": {
                    "detail": "이미 저장된 버전과 값이 다릅니다. 정정본은 새 availableAt을 사용하세요."
                }
            }
        }
    spec["info"]["description"] = (
        "팀 공유용 읽기 전용 명세입니다. 각 경로를 펼치면 입력 항목과 예시를 볼 수 있습니다. "
        "주가와 재무는 공통 API에 단건 또는 최대 10,000건씩 전송합니다. "
        "뉴스만 timeline으로 Live와 Backfill을 구분합니다. 모든 예시는 가상 데이터입니다."
    )
    return spec


def build(dist, target):
    spec = json.dumps(documented_spec(), ensure_ascii=False).replace("<", "\\u003c")
    notices = "\n".join(
        (dist / name).read_text()
        for name in ("NOTICE", "LICENSE", "swagger-ui-bundle.js.LICENSE.txt")
    )
    css = (dist / "swagger-ui.css").read_text().split("/*# sourceMappingURL=")[0]
    js = (dist / "swagger-ui-bundle.js").read_text().replace("</script", "<\\/script")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        f"""<!DOCTYPE html>
<html lang="ko"><head><meta charset="utf-8">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src data:; font-src data:; connect-src 'none'; base-uri 'none'; form-action 'none'">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Agent 2 · 팀 API 명세</title><style>{css}
body{{margin:0;background:#fafafa;font-family:system-ui,sans-serif}}
header{{padding:14px 4%;background:#102c3b;color:white;font-weight:650}}
header span{{float:right;color:#9debd5;font-weight:500}}
details.licenses{{padding:25px 4%;color:#425b66;font-size:13px}}
.licenses pre{{white-space:pre-wrap}}.swagger-ui .info{{margin:28px 0}}
</style></head><body>
<header>AGENT 2　 /　 API 문서 <span>읽기 전용 · 오프라인</span></header>
<div id="swagger-ui"></div><noscript>브라우저에서 JavaScript를 활성화하세요.</noscript>
<details class="licenses"><summary>Swagger UI 및 오픈 소스 라이선스</summary><pre>{html.escape(notices)}</pre></details>
<script>{js}
</script><script>
SwaggerUIBundle({{
  spec: {spec}, dom_id: "#swagger-ui", supportedSubmitMethods: [],
  validatorUrl: null, queryConfigEnabled: false, deepLinking: false,
  filter: true, defaultModelsExpandDepth: -1, displayRequestDuration: false
}});
</script></body></html>""",
        encoding="utf-8",
    )
    print(target)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "dist", type=Path, help="Unpacked swagger-ui-dist npm package directory"
    )
    parser.add_argument(
        "--out", type=Path, default=ROOT / "results/team-swagger/index.html"
    )
    args = parser.parse_args()
    build(args.dist, args.out)
