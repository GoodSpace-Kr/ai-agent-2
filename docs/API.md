# Agent 2 백엔드 연동 가이드

**API v1.3.0** · 2026-12-17 · 기사 입력 규격 `extract-v1`

[OpenAPI 3.1 명세](openapi.json) · [로컬 Swagger UI](http://127.0.0.1:8002/docs) · [실행 중인 서버의 원본 스키마](http://127.0.0.1:8002/openapi.json)

**Live 뉴스의 예상 수익률**은 [4절](#live-예상-수익률)의 `returnForecast.predictions[].expectedReturn`에서 확인한다. [6절](#6-연구-결과-및-관측값-조회)의 `GET /v1/research/reopen`은 마지막 연구 실행 결과를 반환한다. 두 값의 계산 시점은 다를 수 있다.

뉴스의 `timeline`을 생략하면 Live로 처리된다. 과거 기사를 재현할 때는 **`timeline=backfill`과 `publishedAt`을 함께 지정**한다. 일봉·1분봉·재무제표는 두 모드가 같은 저장소를 사용한다.

## 1. API 목록과 연결 확인

기본 주소는 `http://127.0.0.1:8002`다. POST 본문은 UTF-8 JSON으로 보내고 `Content-Type: application/json`을 지정한다. 이 서비스는 CSV 업로드와 JSONL 스트리밍을 지원하지 않는다. API 자체에는 인증 검사가 없으므로 접근을 제한한 환경에서 사용한다. 요청에 OpenAI 키나 AWS 자격 증명을 넣지 않는다.

| 메서드 | 경로 | 응답 또는 저장 효과 |
|---|---|---|
| GET | `/health` | 모드, 종목, 팩터 수, 모델 설정을 확인한다. DB와 외부 API 연결은 점검하지 않는다. |
| GET | `/v1/factors` | 80개 팩터의 정의를 반환한다. |
| GET | `/v1/factors/{ticker}` | 저장된 Live 팩터 관측값을 최신순으로 최대 500개 조회한다. |
| POST | `/v1/prices/daily` | 일봉을 `agent2.daily_prices`에 저장한다. |
| POST | `/v1/prices/minute` | 1분봉을 `agent2.minute_prices`에 저장한다. |
| POST | `/v1/financials` | 분기 재무 스냅샷을 `agent2.financials`에 저장한다. |
| POST | `/v1/news` | 사건별 팩터와 근거를 반환한다. 새 Live 기사에는 종목별 잠정 예측도 포함한다. 저장 여부와 시간축은 쿼리로 지정한다. |
| POST | `/v1/factor-mappings` | 단일 Event 또는 기사 한 건을 받는다. 입력 유형에 따라 저장 동작과 응답이 다르다. |
| GET | `/v1/research/reopen` | 기존 Live 연구에서 산출한 최신 재개장 15분 결과를 읽는다. |

먼저 상태를 확인하고, 필요한 재무 스냅샷을 기사 분석 전에 적재한다. Agent 1의 추출 결과는 기사별로 분석한다. 주가·재무 저장이나 기사 분석만으로 학습이 시작되지는 않는다. 실제 연구 실행 방법은 7절을 참고한다.

### 저장 없이 연결 확인하기

Agent 2를 실행한 호스트에서 아래 명령을 사용한다. 다른 EC2에서 접속할 때는 8절을 확인한다. 뉴스 예제는 사건 배열이 비어 있어 사건별 모델 호출이 없다.

```bash
BASE=http://127.0.0.1:8002
curl -fsS "$BASE/health"
curl -fsS "$BASE/v1/factors"
curl --fail-with-body "$BASE/v1/news?timeline=live&persist=false" \
  -H 'Content-Type: application/json' \
  --data-binary '{"source":"demo","newsId":"check-01","version":"extract-v1","model":"example","events":[]}'
```

HTTP 200, `persisted=false`, `timeline="live"`, `events=[]`를 확인한다. 사건이 있는 요청은 `rag` 모드에서 미리보기에도 모델 비용이 발생할 수 있다. 모델 호출 없이 형식만 검증하려면 프로젝트 루트에서 사용하지 않는 로컬 포트로 규칙 모드를 실행한다.

```bash
AGENT_MODE=rules .venv/bin/python -m uvicorn app.main:app --host 127.0.0.1 --port 8002
```

## 2. 일봉·1분봉·재무제표 저장

세 경로에는 미리보기 옵션이 없다. `mode`, `timeline`, `persist`를 사용하지 않는다. 검증에 성공하면 즉시 저장한다. 아래 예제의 값은 모두 가상 데이터다.

### 주가·재무 공통 규칙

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

### 일봉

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

### 1분봉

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

### 재무제표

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

### 주가·재무 응답과 오류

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

각 예제를 파일로 저장했다면 다음 명령으로 **테스트 DB에만** 전송한다. 세 요청은 독립적으로 처리된다.

```bash
curl --fail-with-body -H 'Content-Type: application/json' --data-binary @daily.json "$BASE/v1/prices/daily"
curl --fail-with-body -H 'Content-Type: application/json' --data-binary @minute.json "$BASE/v1/prices/minute"
curl --fail-with-body -H 'Content-Type: application/json' --data-binary @financials.json "$BASE/v1/financials"
```

## 3. 기사 분석과 저장

`POST /v1/news`는 Agent 1이 추출한 `extract-v1` 기사 한 건을 받는다. 원문 `title`이나 `content`를 넣으면 422가 발생한다. `timeline`과 `persist`는 URL 쿼리로만 보낸다.

| 쿼리 | 검색 기준 시각 `contextAsOf` | 저장과 전달 |
|---|---|---|
| `?timeline=live&persist=false` (기본) | `availableAt` 또는 수신 시각 | 분석 후 응답만 반환 |
| `?timeline=live&persist=true` | 위와 동일 | 기사와 Live 팩터 관측값을 한 트랜잭션으로 저장 |
| `?timeline=backfill&persist=false` | 필수 `publishedAt` | 과거 시점 기준 미리보기 |
| `?timeline=backfill&persist=true` | 필수 `publishedAt` | 과거 기사와 사건만 저장하고 Live 관측값에서 제외 |

저장하려면 `AGENT_MODE=rag`와 실제 기사가 필요하다. 미리보기는 저장된 응답 캐시를 사용하지 않는다. 아래 예제를 `article.json`으로 저장하면 두 가지 미리보기를 비교할 수 있다.

```bash
for timeline in live backfill; do
  curl --fail-with-body -H 'Content-Type: application/json' \
    --data-binary @article.json "$BASE/v1/news?timeline=$timeline&persist=false"
done
```

아래 예제는 미리보기 전용이다. 운영에서는 원본 출처와 실제 시각을 보존한다. 테스트 입력의 출처만 바꿔 운영 DB에 넣지 않는다.

```json
{
  "newsId": "demo-001",
  "source": "synthetic",
  "version": "extract-v1",
  "model": "qwen3-8b",
  "events": [
    {
      "kind": "CAPEX_CHANGE",
      "subject": "Meta",
      "related": [],
      "status": "PLANNED",
      "direction": "UP",
      "topic": "AI infrastructure",
      "previousText": "$60 billion",
      "newText": "$80 billion",
      "periodText": "2026",
      "evidence": "Meta raised its 2026 AI infrastructure spending plan from $60 billion to $80 billion."
    },
    {
      "kind": "PURCHASE_CHANGE",
      "subject": "Meta",
      "related": [
        "NVIDIA"
      ],
      "status": "PLANNED",
      "direction": "UP",
      "topic": "GPUs",
      "previousText": null,
      "newText": null,
      "periodText": null,
      "evidence": "Meta plans to buy more NVIDIA GPUs."
    }
  ],
  "publishedAt": "2026-12-15T22:00:00Z",
  "availableAt": "2026-12-15T22:01:00Z"
}
```

| 필드 | 필수 | 형식 및 제약 |
|---|---|---|
| newsId, source, model | 예 | 각 1~200자. model은 Agent 1의 추출 모델명이다. |
| version | 예 | `extract-v1` 고정 |
| events | 예 | 0~8개 배열. 빈 배열도 성공할 수 있다. |
| publishedAt | Backfill 필수 | 기사 발행 시각. 시간대를 포함한다. Live는 생략 가능 |
| availableAt | 선택 | 분석에 실제 이용 가능해진 시각. 생략하면 Agent 2 처리 시각을 사용한다. 과거 재현의 검색 기준은 publishedAt이다. |
| inputHash | 선택 | 소문자 16진수 64자. 중복 판별 키에 포함되지 않는다. |

발행 시각은 이용 가능 시각보다 늦을 수 없다. 저장할 때 미래 시각은 허용하지 않는다. `synthetic`, `demo`, `sample`, `test` 출처는 대소문자와 관계없이 저장할 수 없다. 정의에 없는 필드는 허용하지 않는다.

### events의 각 원소

모든 키를 포함한다. 값이 없으면 허용된 필드에 한해 JSON null을 사용한다. 아래 문자열은 앞뒤 공백을 제거한 뒤 1~200자이며 evidence는 1~4,000자다.

| 필드 | 값 |
|---|---|
| kind | CAPEX_CHANGE, PURCHASE_CHANGE, DELIVERY_CHANGE, FACILITY_EXPANSION, EARNINGS, PRODUCT, REGULATION, SUPPLY, OTHER |
| subject | 주체 이름 |
| related | 관련 기업명 배열. 최대 32개, 없으면 [] |
| status | PLANNED, OBSERVED, RUMOR, UNKNOWN |
| direction | UP, DOWN, UNCHANGED, UNKNOWN |
| topic, previousText, newText, periodText | 문자열 또는 null. periodText는 사건의 대상 기간이다. |
| evidence | 인용 원문. subject, related의 각 항목, null이 아닌 위 4개 문자열이 대소문자까지 그대로 포함돼야 한다. |

예를 들어 근거에 `Meta`만 나오는데 subject에 `META`를 넣으면 422가 발생한다. 티커 정규화는 Agent 2에서 처리한다.

## 4. 뉴스 분석 응답과 재시도

아래는 앞의 Live 미리보기 요청으로 테스트한 전체 응답이다. DB 검색과 외부 모델을 모의 처리했다. 합성 기사라 예측 사유는 `NOT_REAL_NEWS`다. F80은 코드가 계산한 값이다. F76의 0.63은 형식 검증용 예시이며 운영 점수, 수익률, 확률을 뜻하지 않는다.

~~~json
{
  "newsId": "demo-001",
  "source": "synthetic",
  "version": "extract-v1",
  "batchId": "6a1a1ea7e4fef6e1d277715565e4ec782edfd7c7360510a2e82149e26573e4d3",
  "extractorModel": "qwen3-8b",
  "mapperModel": "gpt-4.1-mini",
  "embeddingModel": "text-embedding-3-small",
  "scoringVersion": "semantic-v1",
  "mode": "rag",
  "timeline": "live",
  "synthetic": true,
  "publishedAt": "2026-12-15T22:00:00+00:00",
  "availableAt": "2026-12-15T22:01:00+00:00",
  "scoredAt": "2026-12-15T22:01:12+00:00",
  "contextAsOf": "2026-12-15T22:01:00+00:00",
  "timeBasis": "provided",
  "persisted": false,
  "events": [
    {
      "index": 0,
      "eventId": "news:6a1a1ea7e4fef6e1d277715565e4ec782edfd7c7360510a2e82149e26573e4d3:6c4f04dd54dc0955fd3e5219cd9ea3fcba8d565aaa54c7a5bd5149a634aa6f2d",
      "kind": "CAPEX_CHANGE",
      "subject": "Meta",
      "ticker": "META",
      "topic": "ai_infrastructure",
      "status": "MAPPED",
      "eventStatus": "PLANNED",
      "direction": "UP",
      "evidence": "Meta raised its 2026 AI infrastructure spending plan from $60 billion to $80 billion.",
      "metric": {
        "period": "2026",
        "unit": "USD",
        "previous": 60000000000.0,
        "current": 80000000000.0
      },
      "documents": [
        "nvda-meta-infrastructure"
      ],
      "proposedCount": 0,
      "mappings": [
        {
          "ticker": "NVDA",
          "factor_id": "F80",
          "evidence_ids": [
            "news:6a1a1ea7e4fef6e1d277715565e4ec782edfd7c7360510a2e82149e26573e4d3",
            "nvda-meta-infrastructure"
          ],
          "reason": "META의 2026 ai_infrastructure 투자 전망 수정률",
          "value": 0.3333333333333333,
          "unit": "ratio",
          "status": "CALCULATED"
        }
      ]
    },
    {
      "index": 1,
      "eventId": "news:6a1a1ea7e4fef6e1d277715565e4ec782edfd7c7360510a2e82149e26573e4d3:3fc6870d6c210689ede87ddc2822a96cc36a5fed43190eb733b8ad8669d6daaa",
      "kind": "PURCHASE_CHANGE",
      "subject": "Meta",
      "ticker": "META",
      "topic": "gpu",
      "status": "MAPPED",
      "eventStatus": "PLANNED",
      "direction": "UP",
      "evidence": "Meta plans to buy more NVIDIA GPUs.",
      "metric": null,
      "documents": [
        "meta-nvda-gpu-20260217"
      ],
      "proposedCount": 1,
      "mappings": [
        {
          "ticker": "NVDA",
          "factor_id": "F76",
          "evidence_ids": [
            "news:6a1a1ea7e4fef6e1d277715565e4ec782edfd7c7360510a2e82149e26573e4d3",
            "meta-nvda-gpu-20260217"
          ],
          "reason": "고객사가 GPU 구매 확대 계획을 밝혔으나 구체적인 수량은 공개하지 않았다.",
          "value": 0.63,
          "unit": "score",
          "status": "SCORED"
        }
      ]
    }
  ],
  "factorDeltas": [
    {
      "eventId": "example-event",
      "ticker": "NVDA",
      "factorId": "F61",
      "classification": "UPDATE",
      "previousEventId": "example-previous",
      "previousState": 0.2,
      "stateScore": 0.4,
      "deltaScore": 0.2
    }
  ],
  "returnForecast": {
    "scorePolicy": "delta-v1",
    "target": "BOATS_15M",
    "asOf": "2026-12-15T22:01:12+00:00",
    "provisional": true,
    "reason": "NOT_REAL_NEWS",
    "predictions": [
      {
        "ticker": "NVDA",
        "expectedReturn": null
      }
    ]
  }
}
~~~

| 필드 | 백엔드 처리 |
|---|---|
| batchId | Live 키는 [source, newsId, version], Backfill 키는 ["backfill", source, newsId, version]이다. 공백 없는 UTF-8 JSON 배열의 SHA-256 해시를 사용한다. 서버가 반환한 ID를 그대로 보관한다. |
| timeline, publishedAt | 분석 시간축과 기사 발행 시각이다. Live에서는 발행 시각이 null일 수 있다. |
| contextAsOf, scoredAt | 자료 검색 기준 시각과 실제 분석 완료 시각이다. 연구에 반영하는 시점은 7절에서 설명한다. |
| persisted | true이면 Agent 2 DB에 저장된 상태다. Live에서는 해당 기사의 팩터 관측값도 함께 커밋한다. 매핑이 없으면 관측값은 0건이다. |
| availableAt, timeBasis | 처리 기준 시각과 출처. provided는 요청 제공, received는 서버 수신 기준이다. |
| extractorModel, mapperModel, embeddingModel, scoringVersion | 추출·매핑·임베딩·점수 버전 추적용 메타데이터다. rules 모드에서는 뒤 3개가 null이다. |
| events[].index, eventId | 입력 배열의 0 기반 위치와 사건 ID. 동일 기사의 중복 사건에는 같은 eventId가 올 수 있다. |
| events[].ticker | 뉴스 주체. 지원 종목으로 식별되지 않으면 null이다. |
| events[].eventStatus, direction | 원문 사건 상태와 방향이다. 분석 성공 여부와 구분한다. |
| events[].documents, proposedCount | 검색 문서 ID와 모델이 제안한 개수. 최종 채택 수는 mappings 길이로 확인한다. |
| events[].mappings[].ticker | 실제 팩터 적용 대상. 예시에서 주체는 META이고 적용 대상은 NVDA다. |
| factor_id, evidence_ids, reason | 팩터 코드와 근거 ID 배열, 판단 사유. 매핑 안의 키는 snake_case를 유지한다. |

기존 버전에서 저장한 Live 결과를 다시 받으면 `timeline`, `publishedAt`, `scoredAt`, `contextAsOf` 또는 `returnForecast`가 없을 수 있다. 이때 누락된 timeline은 Live로 해석하고 확인할 수 없는 시각은 임의로 채우지 않는다.

### 사건과 매핑 상태

| 사건 status | 의미 |
|---|---|
| MAPPED | 매핑 행이 하나 이상 있다. 전부 REVIEW일 수도 있다. |
| PENDING_EVIDENCE | 설비투자 또는 구매 사건의 매핑 근거가 부족하다. |
| UNMAPPED | 적용 가능한 매핑이 없다. |
| DUPLICATE | 같은 기사 내 중복 사건이다. index, eventId, status, mappings만 오며 mappings는 비어 있다. |

| 매핑 status | unit | value 처리 |
|---|---|---|
| SCORED | score | 정성 평가값 -1~1. 점수의 방향은 해당 팩터의 score_axis를 따른다. |
| CALCULATED | ratio | 코드 산식의 결과. F80은 (800억−600억)/600억 = 0.3333…이다. 다른 ratio에는 배수도 있어 일괄 퍼센트 변환을 피한다. |
| REVIEW | null | value도 null이다. 0으로 대체하지 않고 검토 상태를 보존한다. |

정성 팩터는 OpenAI가 제안하고 Agent 2가 종목, 근거와 허용 범위를 확인한다. 응답의 value는 개별 사건 관측값이다. 예상 수익률은 아래 `returnForecast`에서 확인한다. 개별 매핑의 `value`와 학습된 회귀 가중치는 서로 다른 값이다.

**저장 권장 방식** · 팀 백엔드가 응답을 자체 보관한다면 배치는 batchId, 행은 (batchId, eventId, ticker, factor_id) 조합으로 중복을 방지한다. 원본 전체를 함께 보관하면 스키마 변경과 근거 추적에 유용하다. 날짜별 집계 시 기사 주체와 팩터 대상 종목을 혼동하지 않는다.

### Live 정성 팩터 변경분

요청 형식은 그대로다. 실제 Live 기사의 `SCORED` 매핑은 `eventId`, `ticker`, `factorId`로 `factorDeltas[]`와 연결한다. 개별 기사의 `mappings[].value`는 보존한다. 모델에는 같은 사건의 새 상태 점수(`stateScore`)에서 직전 상태 점수(`previousState`)를 뺀 `deltaScore`만 더한다. `previousEventId`는 직전 확정 사건을 가리킨다.

| 같은 계약에 대한 보도 | classification | stateScore | deltaScore |
|---|---|---:|---:|
| 처음 10만 개 발주 | NEW | 0.60 | +0.60 |
| 다른 매체가 같은 내용 보도 | REPEAT | 0.60 | 0 |
| 총 30만 개로 정정 | UPDATE | 0.80 | +0.20 |
| 예전 10만 개 기사 재인용 | STALE | 0.80 | 0 |
| 전량 취소 | REVERSAL | 0 | −0.80 |
| 사실관계 미확인 | UNRESOLVED | null | null |

점수는 예시다. 변경분 범위는 −2~2이며 보류 건은 합산하지 않는다. 19개 정성 팩터에 적용한다. 별도 기사는 F63 기사 수 집계 대상에 남는다. 같은 요청을 재전송하면 최초 저장 응답이 반환되므로 이전 버전의 응답에는 변경분이 없을 수 있다.

Backfill은 저장한 기사를 내보낼 때 시간순으로 별도 판정한다. 두 모드 모두 명확한 일치에는 비교 모델을 호출하지 않으며 애매한 경우 추가 OpenAI 비용이 발생할 수 있다. `GET /health`의 `scorePolicy`로 서버 정책을 확인할 수 있다.

### Live 예상 수익률

| 확인할 값 | 기사 분석 응답 | 최신 연구 조회 |
|---|---|---|
| 경로 | `POST /v1/news?timeline=live` | `GET /v1/research/reopen` |
| 예상 수익률 | `returnForecast.predictions[].expectedReturn` | `predictions[].expected_return` |
| 기준 시각 | `returnForecast.asOf` | `as_of` |
| 실제 수익률 | 제공하지 않음 | `predictions[].actual_return` |
| 용도 | 이번 기사까지 반영한 잠정치 | 마지막 연구 실행 결과 확인 |

새 Live 기사의 응답에는 아래와 같은 `returnForecast`가 추가된다. 예시는 가상 데이터이며, 기존 기사 분석 필드는 생략했다.

```json
{
  "factorDeltas": [
    {
      "eventId": "example-event",
      "ticker": "NVDA",
      "factorId": "F61",
      "classification": "UPDATE",
      "previousEventId": "example-previous",
      "previousState": 0.2,
      "stateScore": 0.4,
      "deltaScore": 0.2
    }
  ],
  "returnForecast": {
    "scorePolicy": "delta-v1",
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

- `expectedReturn`은 주말·휴장 이후 첫 야간 거래의 첫 시가부터 15번째 1분봉 종가까지의 누적 수익률이다. 0.012는 +1.2%다. 예측 마감은 거래 재개 5분 전이다. 분석이 마감 시각과 정확히 일치하면 해당 재개일을 사용하고, 마감을 넘기면 다음 재개일로 넘어간다.
- `asOf`(분석 완료 시각)까지 확인된 Live 기사와 이번 기사, 공통 DB의 최신 일봉·재무제표와 직전 재개일 분봉을 사용한다. 기사에 매핑된 종목별 잠정치이며, 개별 기사만의 효과나 확정 수익률을 뜻하지 않는다. 새 기사 없이 시간이 지나도 자동 갱신되지 않는다.
- 동일한 `delta-v1` 정책으로 학습한 실데이터 Backfill 중 평가 표본이 있는 실행에서 가장 최근 날짜의 Ridge 가중치 한 세트를 가져온다. 같은 날짜면 나중에 저장한 실행을 쓴다. `runId`와 `weightsDate`로 확인할 수 있다. 모델 성능 기준을 통과했다는 의미는 아니다.
- Live 전용 가산점은 없다. 개별 변경분은 Live의 경우 `availableAt`, Backfill은 `publishedAt`부터 예측 마감까지 72시간마다 절반으로 감소한다. 학습된 팩터별 계수는 별도로 적용한다.
- 개별 기사 응답은 뉴스 수집 완료를 가정하지 않는다. 관측되지 않은 입력은 학습 시 중앙값으로 대체하고 `imputedFactors`에 표시한다. 일괄 연구의 `coverage.csv` 규칙은 그대로 유지한다.
- `persist=true`인 Live 요청은 예측도 기사와 함께 저장한다. 같은 본문을 재전송하면 최초 응답을 반환한다. 이전 저장분에는 이 필드가 없을 수 있다. Backfill 응답에서는 생략한다.

#### 예상 수익률이 없을 때

HTTP 200이어도 예측값이 없을 수 있다. 먼저 `returnForecast.reason`을 확인하고, 개별 종목의 `expectedReturn`이 null이면 `predictions[].reason`도 확인한다. null을 0%로 표시하지 않는다.

| 위치 | 사유 | 의미 |
|---|---|---|
| 전체 | `NO_MAPPED_TICKER` | 매핑된 종목이 없어 `predictions`가 빈 배열이다. |
| 전체 | `NOT_REAL_NEWS` | 매핑은 있지만 합성 기사이거나 규칙 모드다. |
| 전체 | `NOT_AVAILABLE_YET` | 입력의 `availableAt`이 `scoredAt`보다 늦다. 미래 시각으로 저장을 요청하면 분석 전에 422가 발생한다. |
| 전체 | `NO_UPCOMING_SESSION` | 조회 기간에 마감 전인 재개 세션이 없다. |
| 전체 | `NO_BACKFILL_WEIGHTS` | 변경분으로 학습한 유효한 Backfill Ridge 가중치가 없다. 원점수 모델은 사용하지 않는다. |
| 전체 | `FORECAST_UNAVAILABLE` | 예측에 필요한 자료를 읽거나 계산하는 과정에서 오류가 발생했다. |
| 종목 | `NO_INPUTS` | 해당 종목의 모델 입력이 전부 결측이다. |

### 응답 코드와 재시도

| HTTP | 의미 | 백엔드 동작 |
|---|---|---|
| 200 | 분석 완료. 사건 또는 매핑이 비어도 정상일 수 있다. | 각 단계의 status를 확인한다. |
| 404 | 최신 실데이터 연구 결과가 없다. | 예측 준비 중으로 표시한다. |
| 409 | 같은 timeline에 저장된 기사와 같은 source, newsId, version에 다른 요청 본문이 들어왔다. | 재전송을 중단하고 원본과 변경 내용을 비교한다. |
| 422 | 필드 누락, 잘못된 인용문, 시간 오류, 합성 기사 저장 등 | detail이 문자열 또는 검증 오류 배열인지 확인하고 입력을 수정한다. |
| 503 | DB 또는 OpenAI 등의 처리 실패 | 원인을 확인한 뒤 동일한 쿼리와 본문으로 제한적으로 재시도한다. |
| 연결 끊김 또는 시간 초과 | 저장 성공 여부가 불명확하다. | 같은 키와 본문을 유지한다. 재시도 때 availableAt을 새로 만들지 않는다. |

```json
{"detail":"저장은 실제 기사와 rag 모드에서만 가능합니다."}
```

`persist=true`에서 같은 기사 키와 같은 입력이 이미 저장돼 있으면 기존 결과를 반환한다. 미리보기는 이 저장 캐시를 사용하지 않는다. 정정 기사 덮어쓰기 API는 없다. 요청은 동기식이며 사건별로 외부 호출이 이어질 수 있다. 팀 백엔드에서는 기사 단위의 작업 큐를 권장한다.

## 5. 단일 사건과 기사 입력의 차이

`POST /v1/factor-mappings`는 두 입력 형식을 구분한다. 뉴스 저장이나 Backfill이 필요하면 3절의 `/v1/news`를 호출한다.

| 입력 | 반환 | 저장 동작 |
|---|---|---|
| `Article` · 3절 본문 | 4절의 기사 단위 Batch | Live 미리보기로 처리한다. |
| `Event` · 아래 예시 | 단일 사건 Result | `rules`에서는 저장하지 않는다. `rag`에서는 사건과 검색용 벡터를 저장하며 같은 event_id의 내용이 다르면 409가 발생할 수 있다. |

Event는 `published_at ≤ available_at ≤ as_of`를 만족해야 한다. 시간대를 포함하고 `source_ids`는 1~64개를 보낸다. 아래 요청과 응답은 규칙 모드에서 확인했다.

```json
{
  "event_id": "demo-002",
  "published_at": "2026-12-15T11:00:00Z",
  "available_at": "2026-12-15T11:03:00Z",
  "as_of": "2026-12-15T14:00:00Z",
  "event_type": "capex_guidance_revision",
  "companies": [
    "META"
  ],
  "topic": "ai_infrastructure",
  "summary": "가상 예시. 메타가 같은 회계연도 AI 인프라 투자 전망을 100억 달러에서 120억 달러로 수정했다.",
  "source_ids": [
    "sample-doc-002"
  ],
  "metric": {
    "period": "FY2026",
    "unit": "USD_billion",
    "previous": 10,
    "current": 12
  }
}
```

**HTTP 200**

```json
{
  "event_id": "demo-002",
  "as_of": "2026-12-15T14:00:00Z",
  "mode": "rules",
  "status": "MAPPED",
  "mappings": [
    {
      "ticker": "NVDA",
      "factor_id": "F80",
      "evidence_ids": [
        "sample-doc-002",
        "nvda-meta-infrastructure"
      ],
      "reason": "META의 FY2026 ai_infrastructure 투자 전망 수정률",
      "value": 0.2,
      "unit": "ratio",
      "status": "CALCULATED"
    }
  ]
}
```

## 6. 연구 결과 및 관측값 조회

### GET /v1/research/reopen

`results/live/latest.json`의 최신 거래일 결과를 읽는다. 파일이 없거나, synthetic이 false가 아니거나, mode가 명시적으로 live 이외의 값이면 404다. 이전 결과에서 mode를 생략하면 live로 처리한다. 신규 Live 결과에는 synthetic=false, mode="live", delay_minutes=null, as_of, target, predictions가 있다. target은 `BOATS_15M`이다. 날짜·티커별 predictions에 open_at, cutoff_at, expected_return, actual_return, model, status 등이 포함된다. 수익률 0.01은 1%다. 실측치는 첫 1분봉 시가 대비 15번째 분봉 종가의 변화율이다.

- AWAITING은 재개 전, TRACKING은 첫 15분 진행 중, COMPLETE는 유효한 15개 분봉 확보, INCOMPLETE는 종료 후 분봉 미충족이다.
- 학습 자료가 부족하면 model이 insufficient이고 expected_return이 null일 수 있다. actual_return은 COMPLETE가 되기 전까지 null이다.
- 이 경로는 배치를 실행하지 않는다. 시세 CSV 업로드, 학습 실행, 날짜별 모든 팩터와 가중치 조회용 HTTP API는 현재 없다.

가상 수치로 구성한 응답 예시는 다음과 같다.

```json
{
  "synthetic": false,
  "mode": "live",
  "delay_minutes": null,
  "as_of": "2026-12-14T01:17:00+00:00",
  "target": "BOATS_15M",
  "predictions": [
    {
      "trade_date": "2026-12-14",
      "ticker": "NVDA",
      "expected_return": 0.002,
      "actual_return": 0.003,
      "model": "ridge",
      "status": "COMPLETE",
      "abs_error": 0.001,
      "zero_abs_error": 0.003,
      "ols_abs_error": null,
      "mean_abs_error": 0.0025,
      "intercept": 0.0005,
      "open_at": "2026-12-14 01:00:00+00:00",
      "cutoff_at": "2026-12-14 00:55:00+00:00"
    }
  ]
}
```

### GET /v1/factors/{ticker}

팀 Spring은 기존처럼 Agent 2의 8002 포트로 `POST /v1/news?persist=true`를 호출하고 응답을 받는다. 추가 콜백은 없다. 기사 주체와 별개로 실제 대상은 `events[].mappings[].ticker`에서 확인한다.

```bash
curl -fsS "$BASE/v1/factors/NVDA"
```

대문자 종목 코드를 사용한다. 응답은 `available_at` 내림차순 최대 500행이며 관측값이 없으면 빈 배열이다. 각 행에는 `batch_id`, `event_id`, `ticker`, `factor_id`, `available_at`, `factor_value`, `state`, `evidence`가 있다. evidence는 근거 ID 배열을 JSON 문자열로 저장한 값이다. REVIEW 행의 factor_value는 null이다. 정성 점수의 판정 결과는 `classification`, 확정 상태는 `state_score`, 누적할 변화량은 `delta_score`에서 확인한다. 최근 결과와 대조할 때 batch_id로 해당 배치를 구분한다.

FastAPI가 PostgreSQL의 기사, 사건, 임베딩, `factor_api.batches` 및 `factor_api.observations`를 함께 저장한다. 일부 저장에 실패하면 전체를 롤백한다. Live 연구는 관측값과 기사를 조인한다. Backfill은 `agent2.articles`의 분석 결과에서 직접 읽는다.

## 7. 연구 실행과 시점 기준

| 모드 | 뉴스가 연구에 반영되는 시점 | 결과 위치 |
|---|---|---|
| Live | `availableAt`, `scoredAt`, 변경분 판정 완료 중 가장 늦은 시각 | `results/live/` |
| Backfill | `publishedAt`에 연구 지연 시간(기본 3분)을 더한 시각 | `results/backfill/` |

연구 기본값인 `--features all`은 F01~F80을 후보로 사용한다. 직전 재개일의 5분·10분·15분 수익률도 입력 후보에 추가한다. 학습에 실제로 포함된 팩터는 실행별로 달라질 수 있다.

4절의 예시와 같은 시각에 처리한 실제 기사는 Live에서 22시 01분 12초 UTC부터 반영된다. Backfill에서는 22시 00분 UTC의 근거를 조회하고, 기본 설정에서 22시 03분 UTC부터 연구에 반영한다. 과거 기사를 지금 채점해도 실제 채점 시각을 과거로 변경하지 않는다.

신규 설치 및 기존 DB 업데이트 시 [스키마](../db/schema.sql)를 먼저 적용한다. 기존 기동 스크립트가 초기화할 때도 적용한다. 과거 `backfill_financials` 테이블이 있으면 공통 테이블에 없는 키만 복사한다. 키가 겹치면 기존 공통 값을 유지하며 원본 테이블도 보존한다.

주가·재무 API로 적재한 자료는 연구 실행 시 `--market-db`로 선택한다. 이 옵션은 공통 DB의 세 테이블을 같은 시점에 읽어 연구 입력 폴더 아래 `market/`에 내보낸다. 직접 준비한 상위 폴더의 CSV는 유지한다. 뉴스, 수집 상태, 거래일 달력은 [기존 연구 입력 방식](../OVERNIGHT.md)을 따른다.

```bash
# Live 뉴스가 필요하면 관측값을 조회하고 coverage.csv와 함께 준비한다.
.venv/bin/python -m scripts.research_db export --mode live
# Live 연구에는 분봉이 필요하다.
zsh run-research.command --mode live --market-db

# API로 저장한 과거 뉴스와 공통 주가·재무 데이터로 재현 후 연구 결과 저장
.venv/bin/python -m scripts.research_db export --mode backfill
zsh run-research.command --mode backfill --market-db --store
```

결과는 `results/live/` 또는 `results/backfill/`의 `daily_factors.csv`, `summary.json`, `report.html`에서 확인한다. Backfill에서 분봉이 없으면 팩터와 시각 기록만 저장한다.

## 8. 별도 EC2 간 연결 준비

기본 EC2 Compose 설정은 포트 8002를 호스트의 `127.0.0.1`에만 연결한다. 같은 VPC여도 다른 EC2의 localhost로는 연결할 수 없다. 실제 운영 주소와 배포 버전은 이 문서의 검증 범위에 포함되지 않는다.

사설망 연동 시 서버 담당자에게 백엔드에서 접근 가능한 Agent 2 주소를 확인한다. 연결이 실패하면 먼저 Agent 2 호스트의 `/health`를 확인하고, 백엔드에서 사용하는 주소·포트 게시 설정·보안 그룹과 라우팅을 점검한다. 팀 백엔드는 8002만 사용한다. 5432는 DB 내부 통신용이다.

```bash
# AGENT2_BASE_URL에는 백엔드에서 접근 가능한 실제 기본 주소를 설정한다.
curl --connect-timeout 5 -fsS "${AGENT2_BASE_URL:?AGENT2_BASE_URL is required}/health"
```

서버 없이 예시를 공유하려면 [읽기 전용 Swagger 생성 방법](../EC2-README.md#팀원에게-명세와-예시만-공유하기)을 참고한다.
