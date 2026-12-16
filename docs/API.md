# Agent 2 데이터 수신 API v1.1

기본 주소는 `http://127.0.0.1:8002`다. 수집 서버는 HTTP POST 본문에 UTF-8 JSON을 담고 `Content-Type: application/json`을 지정한다. 파일 업로드나 JSONL 전송은 지원하지 않는다.

[OpenAPI JSON](openapi.json) · [서버 실행 중 Swagger UI](http://127.0.0.1:8002/docs) · [실행 중인 서버의 스키마](http://127.0.0.1:8002/openapi.json)

| 데이터 | 요청 경로 | 저장 대상 |
|---|---|---|
| 일봉 | `POST /v1/prices/daily` | `agent2.daily_prices` |
| 1분봉 | `POST /v1/prices/minute` | `agent2.minute_prices` |
| 재무제표 | `POST /v1/financials` | `agent2.financials` |
| Live 뉴스 | `POST /v1/news?timeline=live&persist=true` | 기사, 사건 및 Spring 전송 대기열 |
| Backfill 뉴스 | `POST /v1/news?timeline=backfill&persist=true` | 과거 시점의 기사와 사건 |

주가와 재무제표는 두 연구 모드가 같은 이력을 읽는다. 요청 본문에 `mode`, `timeline`, `persist`를 넣지 않는다. 검증을 통과하면 바로 DB에 저장되며 OpenAI 호출이나 학습이 자동으로 시작되지 않는다. 모든 예시는 형식 확인용 가상 수치다.

## 1. 주가·재무 공통 규칙

- 한 건은 JSON 객체로 보낸다. 여러 건은 배열 또는 `{"data": [...]}` 형태로 보낸다. 같은 종류의 1~10,000건을 한 요청에 넣을 수 있다. 종목은 섞어도 된다.
- `ticker`는 영문 대문자로 시작하는 1~16자 문자열이다. 이후에는 영문 대문자, 숫자, 마침표, 하이픈을 허용한다. 예를 들어 `NVDA`, `BRK.B`를 쓸 수 있다.
- 시각은 `2025-01-06T01:00:00Z` 또는 `2025-01-06T10:00:00+09:00` 형태다. 소수 초는 6자리까지 지원한다. 두 예시는 같은 시각으로 비교한다.
- `availableAt`에는 해당 **버전을 실제로 사용할 수 있게 된 시각**을 보낸다. 과거 자료를 오늘 일괄 전송하더라도 당시 확정·공개 시각을 사용한다. 정정 시에는 정정본을 알 수 있었던 시각을 사용한다.
- 숫자는 따옴표 없이 보낸다. 정의되지 않은 필드는 거부한다. 요청 하나가 한 트랜잭션이므로 한 행이라도 검증 오류나 충돌이 있으면 요청 전체를 취소한다.

| 종류 | 한 버전을 구별하는 키 |
|---|---|
| 일봉 | `ticker` + `date` + `availableAt` |
| 분봉 | `ticker` + `timestamp` + `availableAt` |
| 재무제표 | `ticker` + `availableAt` |

같은 키와 같은 값의 재전송은 성공하며 `duplicates`에 포함한다. 같은 키에 다른 값이 들어오면 HTTP 409를 반환한다. 정정본은 **새로운 사용 가능 시각과 전체 값**을 보내야 한다. 기존 버전은 그대로 보존된다.

## 2. 일봉

`POST /v1/prices/daily`에 다음과 같이 전송한다.

```json
{
  "ticker": "NVDA",
  "date": "2025-01-03",
  "availableAt": "2025-01-03T21:05:00Z",
  "open": 140,
  "high": 145,
  "low": 138,
  "close": 144,
  "volume": 220000000
}
```

| 필드 | 형식 | 의미 |
|---|---|---|
| `ticker` | 문자열, 필수 | 종목 코드 |
| `date` | YYYY-MM-DD, 필수 | 미국 거래일 |
| `availableAt` | 시각, 필수 | 일봉 확정 시각. 뉴욕 현지 날짜가 거래일보다 빠르면 거부 |
| `open`, `high`, `low`, `close` | 양수, 모두 필수 | 시가, 고가, 저가, 종가. 시가·종가는 저가 이상 고가 이하 |
| `volume` | 정수, 필수 | 거래량. 0 이상, 최대 9,223,372,036,854,775,807 |

수집 측에서 실제 거래소의 마감과 조기 폐장을 반영한다. 정정이 늦게 도착하면 그 시각 이후의 이동평균과 수익률 계산에 반영한다.

## 3. 1분봉

`POST /v1/prices/minute`에 한 번에 여러 분봉을 전송하는 예시다.

```json
{
  "data": [
    {"ticker":"NVDA","timestamp":"2025-01-06T10:00:00+09:00","open":144,"high":145,"low":143,"close":144.5,"volume":12000},
    {"ticker":"NVDA","timestamp":"2025-01-06T10:01:00+09:00","availableAt":"2025-01-06T10:02:02+09:00","open":144.5,"high":146,"low":144,"close":145,"volume":15000}
  ]
}
```

`ticker`, 가격 4개, `volume`은 일봉과 동일하다. `date` 대신 아래 두 필드를 사용한다.

| 필드 | 형식 | 의미 |
|---|---|---|
| `timestamp` | 시각, 필수 | 봉의 시작 시각. 초와 소수 초가 0이어야 함 |
| `availableAt` | 시각, 선택 | 생략하거나 null이면 시작 1분 후. 이보다 이른 시각은 거부 |

첫 행은 한국 시간 10시 1분부터 사용할 수 있다. 공급사가 봉 마감 시각을 제공하면 1분을 빼서 `timestamp`에 넣는다. 야간 재개 연구는 개장 후 첫 15개 분봉을 사용한다. 거래량이 0이거나 누락된 분봉은 학습에 사용하지 않는다.

## 4. 재무제표

`POST /v1/financials`에 다음과 같이 전송한다.

```json
{
  "ticker": "NVDA",
  "fiscalYear": 2024,
  "fiscalQuarter": 4,
  "publishedAt": "2025-02-26T21:30:00Z",
  "availableAt": "2025-02-26T21:31:00Z",
  "currency": "USD",
  "revenue": 39000000000,
  "revenueYoyBase": 22000000000,
  "operatingProfit": 24000000000,
  "netIncome": 21000000000,
  "totalAssets": 110000000000,
  "totalLiabilities": 30000000000,
  "totalEquity": 80000000000,
  "eps": 0.89
}
```

필수 필드는 다음 6개다. 이와 함께 수치 항목을 최소 하나 보낸다.

| 필드 | 형식 | 의미 |
|---|---|---|
| `ticker` | 문자열 | 종목 코드 |
| `fiscalYear` | 정수 1900~9999 | 회계 연도 |
| `fiscalQuarter` | 정수 1~4 | 회계 분기 |
| `publishedAt` | 시각 | 해당 버전의 공시 시각 |
| `availableAt` | 시각 | 공시 이후 실제 사용 가능 시각. 공시와 같아도 됨 |
| `currency` | 영문 대문자 3자 | 금액 기준 통화. 예를 들어 USD |

각 행은 해당 시점의 전체 스냅샷이다. 생략한 수치나 null은 결측으로 남는다. 금액은 통화 기본 단위로 통일한다. 환산은 수행하지 않는다. 분기 수치와 최근 12개월 합계는 별도 항목으로 보낸다.

| 선택 수치 필드 | 의미 |
|---|---|
| `revenue`, `revenueYoyBase` | 매출액, 전년 동기 매출액 |
| `operatingProfit`, `profitYoyBase` | 영업이익, 전년 동기 영업이익 |
| `netIncome`, `eps` | 분기 순이익, 주당순이익 |
| `totalAssets`, `totalLiabilities`, `totalEquity` | 총자산, 총부채, 자본총계 |
| `debt`, `avgEquity` | 부채비율 계산용 부채, 평균 자기자본 |
| `incomeTtm`, `revenueTtm`, `epsTtm`, `dividendTtm` | 최근 12개월 순이익, 매출액, EPS, 주당배당금 |
| `bookValuePerShare`, `sectorPer` | 주당순자산, 업종 PER |
| `earningsActual`, `earningsConsensus` | 실적 발표값, 같은 기준의 시장 예상값 |

예를 들어 F48은 `operatingProfit / revenue`로 계산한다. F49에는 `debt`와 `totalEquity`가 필요하다. F51은 `epsTtm`을 사용한다. 뉴스 분석은 관련 종목의 기준 시각까지 사용 가능한 최신 재무 스냅샷을 조회한다.

## 5. 주가·재무 응답과 오류

첫 요청에서 2건을 저장하면 HTTP 200과 함께 아래 응답을 받는다.

```json
{"received": 2, "inserted": 2, "duplicates": 0}
```

동일한 요청을 재전송해도 HTTP 200이며 결과는 다음과 같다.

```json
{"received": 2, "inserted": 0, "duplicates": 2}
```

`received`는 요청 건수, `inserted`는 새 버전 수, `duplicates`는 요청 내부와 DB에서 확인한 중복 수다.

| HTTP | 의미 | 처리 |
|---|---|---|
| 409 | 같은 버전의 값 충돌 | 키와 원본을 확인한다. 실제 정정본만 새 시각으로 전송한다. |
| 422 | 필수값·시간대·수치 범위·요청 형식 오류 | 응답 `detail` 배열의 `loc`와 `msg`를 확인하고 수정한다. |
| 503 | DB 연결·스키마·저장 실패 | DB 상태를 확인하고 같은 요청을 재전송한다. |

```json
{"detail":"이미 저장된 버전과 값이 다릅니다. 정정본은 새 availableAt을 사용하세요."}
```

## 6. 뉴스 수신

`POST /v1/news`는 Agent 1이 추출한 `extract-v1` 객체를 한 번에 한 기사씩 받는다. 원문을 담은 `title`, `content`는 받지 않는다. [전체 스키마](../data/extract-v1.schema.json)를 참고한다.

```json
{
  "newsId": "article-123",
  "source": "news-provider",
  "version": "extract-v1",
  "model": "extractor-model",
  "publishedAt": "2025-01-03T12:00:00Z",
  "events": [
    {
      "kind": "PRODUCT", "subject": "NVIDIA", "related": [],
      "status": "OBSERVED", "direction": "UNKNOWN", "topic": "GPU",
      "previousText": null, "newText": null, "periodText": null,
      "evidence": "NVIDIA announced a new GPU."
    }
  ]
}
```

- `timeline` 기본값은 `live`다. Live는 `availableAt`과 실제 분석 시각 중 늦은 쪽부터 반영한다. `availableAt`을 생략하면 수신 시각을 사용한다.
- `timeline=backfill`은 `publishedAt`이 필수다. 추출 응답에 빠져 있다면 전송 측에서 원본의 발행 시각을 붙인다. 가상 사용 시각은 연구 실행 시 발행 시각에 지연 시간(기본 3분)을 더해 계산한다.
- `persist` 기본값은 `false`다. `persist=true`는 rag 모드의 실제 기사만 저장한다. 미리보기에도 모델 사용료가 발생할 수 있다.
- 성공 시 HTTP 200으로 `batchId`, `timeline`, `availableAt`, `scoredAt`, `persisted`와 `events[].mappings` 등을 반환한다. 중복 ID에 다른 원문이 오면 409, 입력 오류는 422, DB·모델 오류는 503이다.

### Live 예상 수익률

새 Live 기사의 응답에는 아래와 같은 `returnForecast`가 추가된다. 예시는 가상 데이터이며, 기존 기사 분석 필드는 생략했다.

```json
{
  "returnForecast": {
    "target": "BOATS_15M",
    "provisional": true,
    "asOf": "2026-12-20T23:00:00+00:00",
    "tradeDate": "2026-12-21",
    "openAt": "2026-12-21T01:00:00+00:00",
    "cutoffAt": "2026-12-21T00:55:00+00:00",
    "runId": "example-backfill-run",
    "weightsDate": "2026-12-14",
    "predictions": [
      {
        "ticker": "NVDA",
        "expectedReturn": 0.012,
        "priceDate": "2026-12-18",
        "imputedFactors": ["F48"],
        "reason": null
      }
    ]
  }
}
```

- `expectedReturn`은 주말·휴장 이후 첫 야간 거래의 첫 시가부터 15번째 1분봉 종가까지의 누적 수익률이다. 0.012는 +1.2%다. 예측 마감은 거래 재개 5분 전이며 마감을 넘긴 기사는 다음 재개일을 대상으로 한다.
- `asOf`(분석 완료 시각)까지 확인된 Live 기사와 이번 기사, 공통 DB의 최신 일봉·재무제표와 직전 재개일 분봉을 사용한다. 기사에 매핑된 종목별 잠정치이며, 개별 기사만의 효과나 확정 수익률을 뜻하지 않는다. 새 기사 없이 시간이 지나도 자동 갱신되지 않는다.
- 실데이터 Backfill 중 평가 표본이 있는 실행에서 가장 최근 날짜의 Ridge 가중치 한 세트를 가져온다. 같은 날짜면 나중에 저장한 실행을 쓴다. `runId`와 `weightsDate`로 확인할 수 있다. 모델 성능 기준을 통과했다는 의미는 아니다.
- Live 전용 가산점은 없다. 의미 기반 뉴스 점수는 Live의 경우 `availableAt`, Backfill은 `publishedAt`부터 예측 마감까지 72시간마다 절반으로 감소한다. 학습된 팩터별 계수는 별도로 적용한다.
- 개별 기사 응답은 뉴스 수집 완료를 가정하지 않는다. 관측되지 않은 입력은 학습 시 중앙값으로 대체하고 `imputedFactors`에 표시한다. 일괄 연구의 `coverage.csv` 규칙은 그대로 유지한다.
- 가중치가 없거나 입력을 전부 대체해야 한다면 `expectedReturn`은 `null`이다. 전체 사유는 `returnForecast.reason`(예: `NO_BACKFILL_WEIGHTS`, `NOT_REAL_NEWS`, `NO_UPCOMING_SESSION`, `FORECAST_UNAVAILABLE`), 종목별 사유는 `predictions[].reason`(`NO_INPUTS`)에서 확인한다. 매핑된 종목이 없으면 빈 배열과 `NO_MAPPED_TICKER`를 반환한다.
- `persist=true`인 Live 요청은 예측도 기사와 함께 저장하고 Spring으로 전송한다. 재전송 시 최초 결과를 그대로 반환하므로 변경 전 저장된 기사에는 이 필드가 없을 수 있다. Backfill 요청에는 추가하지 않는다.

## 7. 연동과 연구 실행

신규 설치 및 기존 DB 업데이트 시 [스키마](../db/schema.sql)를 먼저 적용한다. 기존 기동 스크립트가 초기화할 때도 적용한다. 과거 `backfill_financials` 테이블이 있으면 공통 테이블에 없는 키만 복사한다. 키가 겹치면 기존 공통 값을 유지하며 원본 테이블도 보존한다.

기본 서버에는 인증이 없다. 로컬 또는 접근이 제한된 사설망에서 사용한다. 예시 일봉을 `daily.json`으로 저장한 경우 다음 명령으로 전송할 수 있다.

```bash
curl --fail-with-body -H 'Content-Type: application/json' \
  --data-binary @daily.json http://127.0.0.1:8002/v1/prices/daily
```

주가·재무 API로 적재한 자료는 연구 실행 시 `--market-db`로 선택한다. 이 옵션은 공통 DB의 세 테이블을 같은 시점에 읽어 연구 입력 폴더 아래 `market/`에 내보낸다. 직접 준비한 상위 폴더의 CSV는 유지한다. 뉴스, 수집 상태, 거래일 달력은 [기존 연구 입력 방식](../OVERNIGHT.md)을 따른다.

```bash
# Live 연구. 분봉 필수. 뉴스까지 쓰려면 먼저 Live 사건 내보내기와 coverage.csv 준비
zsh run-research.command --mode live --market-db

# API로 저장한 과거 뉴스와 공통 주가·재무 데이터로 재현 후 연구 결과 저장
.venv/bin/python -m scripts.research_db export --mode backfill
zsh run-research.command --mode backfill --market-db --store
```

결과는 `results/live/` 또는 `results/backfill/`의 `daily_factors.csv`, `summary.json`, `report.html`에서 확인한다. Backfill에서 분봉이 없으면 팩터와 시각 기록만 저장한다.
