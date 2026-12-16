# Agent 2 · 야간 거래 재개 15분 연구

**[데이터 수신 API 명세](docs/API.md)** · [OpenAPI JSON](docs/openapi.json) · 일봉, 분봉, 재무제표는 공통 API로 저장하고 연구 시 `--market-db`를 사용한다.

**[Backfill과 Live 실행 방법](OVERNIGHT.md#backfill과-live)** · 과거 뉴스와 분봉으로 거래일별 팩터를 복원하고 백테스트한다. `zsh run-research.command --mode backfill --demo`로 2025~2026년 합성 데이터를 확인할 수 있다.

**[분봉 CSV 입력과 연구 실행 방법](OVERNIGHT.md)** · 먼저 zsh run-research.command --demo 로 기능을 확인할 수 있다. data/live/bars.csv에 실제 시세를 넣고 zsh run-research.command 를 실행한다.

입력 종류에 DELIVERY_CHANGE와 FACILITY_EXPANSION을 추가했다. 임베딩 모델은 코드에서 고정하며 기존 로컬 LM 관련 .env 설정은 사용하지 않는다. 초기화 시 과거 사건과 자료도 OpenAI로 전송하므로 사용량을 확인한다. --skip-demo는 유료 채팅 데모만 생략한다.

Agent 1의 사건 묶음을 받아 기업·팩터·점수·근거를 반환한다. Agent 2의 채팅은 OpenAI Responses API, 임베딩은 OpenAI text-embedding-3-small (1,536차원)를 사용한다. 원본 뉴스 수집과 문장 추출은 Agent 1의 역할이다.

## 1. 이 맥에서 실행

Docker Desktop과 OpenAI API 연결이 필요하다. 기존 PostgreSQL 볼륨과 .env를 유지한다. 프로젝트는 Java 21, Maven 3.9, Python 3.10 환경을 사용한다. 시작 스크립트가 맥의 Maven 캐시를 탐색하며 최초 PostgreSQL 드라이버와 빌드 의존성 다운로드에는 인터넷이 필요하다.

```bash
cd /Users/ralph/BackEnd/ai-agent-2
zsh run-agent2.command
```

1. PostgreSQL 컨테이너를 시작하고 OpenAI 임베딩으로 문서를 색인한다. 기존 로컬 벡터는 보존하고 새 모델에서 누락된 문서만 추가한다. 기존 문서 및 과거 사건의 본문도 OpenAI로 전송되며 사용료가 발생할 수 있다.
2. 기업 자료 8건과 관계 3건의 ID, 임베딩 차원과 테슬라 예시 검색을 확인한다. 공식 발표 기반 과거 사건 4건을 같은 ID로 중복 없이 저장한다.
3. Spring Boot를 빌드해 8082 포트에 띄운다. 최초 실행에서 스키마를 준비한다.
4. 합의본에 있는 사건 2개를 각각 OpenAI로 검토한다. API 비용이 발생할 수 있다. F80과 F76을 검사한다. synthetic 입력은 기사·팩터 테이블에 저장하지 않는다.
5. FastAPI를 8002 포트에서 시작하고, 15초 간격으로 미전달 기사를 Spring에 보낸다. Ctrl+C로 서버를 종료한다. DB 컨테이너는 유지한다.

실연결 확인 후 서버를 종료하려면 --check를 붙인다. 기동할 때마다 합의본 검토 비용이 발생하는 것을 피하려면 --skip-demo를 붙인다. API가 작동 중일 때 새 분석 요청에는 계속 비용이 발생한다. OpenAI 호출에 실패하면 규칙 결과로 대체하지 않는다.

- [Agent 2 API 문서](http://127.0.0.1:8002/docs)
- [Spring 상태](http://127.0.0.1:8082/health)
- [저장된 NVIDIA 팩터](http://127.0.0.1:8082/v1/factors/NVDA)

별도 백업을 복원할 때 새 폴더에 압축을 풀고, 기존 로컬 .env를 보존한다. 새 DB라면 .env.example을 .env로 복사하고 POSTGRES_PASSWORD와 DATABASE_URL을 설정한다. URL 형식은 postgresql://agent2:암호@127.0.0.1:55432/agent2 이다. 기존 볼륨의 암호를 임의로 바꾸지 않는다. API 키는 기본적으로 /Users/ralph/BackEnd/api_keys에서 읽는다. Linux에서는 OPENAI_KEY_FILE로 마운트된 파일을 지정한다. .env, 문서, 로그, ZIP에 키를 넣지 않는다.

## 2. 합의본과 연동

data/samples/extract-v1.json에 합의 원문, data/extract-v1.schema.json에 입력 스키마가 있다. publishedAt과 inputHash도 허용한다. Agent 1 응답에 publishedAt이 없으면 전송 측에서 원본 발행 시각을 붙인다. availableAt을 생략하면 수신 시각을 사용한다. periodText는 투자 대상 기간이다. Live의 availableAt은 실제 확보 시각이다. Backfill에서는 시간대가 있는 publishedAt으로 과거를 재구성한다. 원문과 근거의 일치는 Agent 1에서 검사하며, Agent 2는 추출 문자열이 해당 evidence에 있는지 검사한다.

| 요청 | 동작 |
|---|---|
| POST /v1/news | 합의본 미리보기. 기본적으로 저장하지 않는다 |
| POST /v1/news?persist=true | 실제 뉴스만 기사 단위로 저장하고 전달 대기열에 넣는다 |
| POST /v1/news?timeline=backfill&persist=true | 발행 시점 자료로 분석해 Backfill 전용 이력에 저장한다. 가상 지연은 연구 실행 시 적용한다 |
| POST /v1/factor-mappings | 기존 사건 입력과 extract-v1 미리보기 호환. 기존 단건 형식은 과거 동작을 유지한다 |
| GET /v1/factors | 팩터 정의 80개 |
| GET /health | 실행 모드·모델 이름·종목. 외부 서비스 상태와는 별개 |
| Spring POST /v1/batches | 완료된 기사를 중복 없이 수신 |
| Spring GET /v1/factors/{ticker} | 최신 500개 조회. state에 SCORED, CALCULATED, REVIEW를 표시하고 factor_value에 값을 담는다 |

```bash
# Docker 없이 합성 GPU 구매 사건과 관계 자료로 OpenAI 채점을 한 번 확인한다. API 비용이 발생한다.
.venv/bin/python -m scripts.score_demo

# 재현용 규칙 검사. 네트워크 접속과 과금이 없다.
.venv/bin/python -m scripts.ingest

# 실제 서버에 추출 결과 전달. 미리보기에서도 채팅 모델을 호출한다.
curl -fsS -H 'Content-Type: application/json' --data-binary @data/samples/extract-v1.json http://127.0.0.1:8002/v1/news

# 원문 JSON을 이미 실행 중인 Agent 1의 8000 포트 /v1/extract로 먼저 보낸다.
.venv/bin/python -m scripts.ingest --raw --live raw-news.json

# 실제 기사를 DB에 저장한다. 합의본의 synthetic은 저장을 거부한다.
.venv/bin/python -m scripts.ingest --live --persist real-extract.json
.venv/bin/python -m scripts.dispatch
```

원문 입력은 newsId, source, publishedAt, title, content를 포함한다. Agent 1의 모델과 서버는 별도다. extractorModel은 JSON의 model을 보존하고 mapperModel은 Agent 2의 실제 설정으로 표시한다. 채팅 기본값은 gpt-4.1-mini다. OPENAI_MODEL에서 변경할 수 있다. 근거 문장, 사건 필드, 대상 기업, 의미 팩터 정의, 검색 문서 일부를 OpenAI에 보낸다. store=false를 지정한다. 벡터와 DB 암호는 보내지 않는다. HTTP 실패 시 상태 코드만 알려준다. 서버는 로컬 전용이며 외부에 노출하지 않는다.

## 3. 결과와 DB

OpenAI는 사건별로 한 번의 호출에서 관련 종목과 정성 팩터를 고르고 점수와 한국어 근거를 반환한다. 새 rag 응답의 scoringVersion은 semantic-v1이다. events 배열의 각 mappings 항목에서 값을 확인한다.

| status | value와 unit | 의미 |
|---|---|---|
| SCORED | -1부터 +1, score | 모델이 판단한 정성 팩터의 방향과 강도 |
| CALCULATED | 숫자, ratio | Python이 계산한 F62, F63, F80 |
| REVIEW | null, null | 관련성이 있지만 검증된 점수가 없음 |

정성 팩터 19개의 부호는 data/factor_definitions.json의 score_axis를 따른다. 왼쪽이 음수, 오른쪽이 양수다. F76의 양수는 공급 기업 제품의 수요 증가를 뜻하고 F79의 양수는 공급망 위험 증가를 뜻한다. 0은 근거가 있는 중립이다. 절댓값은 0.2 부근을 약한 변화, 0.5를 의미 있는 변화, 0.8을 강한 변화, 1을 예외적인 변화로 안내한다. 방향이 같아도 계획은 비슷한 확정 사건보다 약하게 평가한다. 이 기준은 초기 가정이며 수익률이나 확률로 해석할 수 없다.

합의본에서 Meta의 GPU 추가 구매 계획은 related와 거래 관계를 확인한 뒤 OpenAI가 NVDA의 F76을 채점한다. 원문 ID와 해당 관계 문서 ID가 필요하다. 금액이 없어도 방향이 명확하면 채점할 수 있다. 계약과 매출을 추정하지 않는다. Meta의 투자 계획 변경은 F80으로 따로 계산한다. (800억 − 600억) / 600억 = 0.333333이다.

규칙 모드에서는 정성 점수를 만들지 않는다. 기존 저장 건을 다시 요청하면 이전 결과를 반환한다. 재평가는 저장 없이 POST /v1/news 미리보기로 확인할 수 있다. CSV 내보내기와 연구에는 SCORED와 CALCULATED만 사용한다.

- agent2.company_profiles, company_relationships, events, document_chunks에 원자료와 벡터를 분리한다. 기존 문서 ID와 본문이 충돌하면 새 ID를 부여한다.
- agent2.articles에 원본과 결과를 함께 저장한다. 동일 source, newsId, version과 동일 내용의 저장 재요청은 이전 결과를 사용하고, 내용이 다르면 409로 거부한다. 미리보기와 실패 후 재시도는 다시 과금될 수 있다.
- 사건별 SHA-256 ID로 한 기사 내 같은 사건을 중복 처리하지 않는다. event_id와 공개 시각을 보존한다. 처리에 실패한 묶음은 부분 저장하지 않는다.
- 전달 후 delivered_at을 기록한다. Spring이 꺼졌으면 다음 전송 때 다시 시도한다. factor_api.batches는 전체 결과, factor_api.observations는 조회용 팩터다. 원문이나 수치가 없는 후보는 학습값으로 내보내지 않는다.


## 4. 연구와 백테스트

[야간 거래 재개 연구 안내](OVERNIGHT.md)를 참고한다.

## 뉴스 신규성과 변경분 실험

EC2에서 배포가 끝난 뒤 저장된 기사와 DB 분봉으로 실행한다. 자동 배포는 실험을 시작하지 않는다. API 응답의 `mappings[].value`, Spring 관측값, 운영 예측은 그대로 유지한다.

```bash
bash deploy.sh novelty backfill
bash deploy.sh novelty live
```

기본 명령은 저장된 근거와 임베딩으로 비교한다. 수량 표기를 정규화한 뒤 추출 내용과 근거가 일치하면 추가 점수를 0으로 둔다. 표현이 다른 기사나 정정·취소처럼 추가 판단이 필요한 건은 보류한다. **`bash deploy.sh novelty backfill --llm`** 을 실행하면 이런 건의 근거를 OpenAI에 보내므로 비용이 발생할 수 있다. 서버는 후보 ID, 근거 인용, 단위와 변경 순서를 재검증한다. 유사도는 후보 검색에만 사용한다. 기본 검색 범위는 최근 30일의 후보 8건이며, 같은 계약 번호와 원문 일치는 더 오래된 사건도 검색한다.

| 같은 NVDA F76 계약의 보도 예시 | 판정 | 최신 상태 | 이번 변경분 |
|---|---|---:|---:|
| 10만 개 발주 | NEW | +0.60 | +0.60 |
| 다른 매체의 동일 보도 | REPEAT | +0.60 | 0 |
| 총 30만 개로 정정 | UPDATE | +0.80 | +0.20 |
| 기존 10만 개 보도 재인용 | STALE | +0.80 | 0 |
| 전량 취소 | REVERSAL | 0 | −0.80 |
| 동시 상충 보도 또는 근거 부족 | UNRESOLVED | 직전 상태 유지 | 결측 |

수량과 점수 사이에 고정 환산 비율은 없다. 종목별 정성 팩터 19개의 SCORED 매핑에만 적용한다. 상태는 −1~1, 변경분은 −2~2 범위다. 직전 상태와 새 상태의 차이를 구한 뒤 각 변경분에 반감기 72시간을 한 번 적용한다. F62·F63·F80은 기존 방식으로 계산한다. 같은 요청을 재전송하면 캐시를 사용하며 다른 매체의 별도 기사는 F63 기사량 집계 대상에 남는다.

- Backfill은 발행 시각에 기본 3분을 더한다. Live 연구는 수신·채점·판정 완료 중 가장 늦은 시각부터 사용하므로 오늘 처음 판정한 기사는 어제의 Live 예측에 들어가지 않는다.
- 판정은 PostgreSQL의 `agent2.novelty_runs`, `event_groups`, `novelty_decisions`, `factor_deltas`에 분리한다. 입력과 설정이 같으면 재사용한다. 시간순으로만 추가되면 완료된 이전 실행의 동일 구간을 복사한다. 과거 보충·동시각 변경 시 이전 결과는 보존한다. 재판정이 필요하면 `python -m scripts.novelty`에서 새 `--revision`과 빈 출력 경로를 지정한다.
- 입력은 `runtime/backfill/novelty-*/` 또는 `runtime/live/novelty-*/`에 저장한다. `events.csv`에 원점수와 변경분이 함께 남고 `novelty.json`은 판정별 건수와 이번 실행의 모델 시도 횟수, 보고된 토큰 수, 소요 시간을 담는다.
- 결과는 `runtime/backfill-results/novelty-*/` 또는 `runtime/results/novelty-*/`에서 확인한다. `comparison.json`은 A 원점수, B 변경분, C 두 입력의 공통 재개일·종목에서 15분 수익률 MAE와 방향 적중률을 비교한다. `by_date.csv`와 `daily_factors.csv`에서 날짜별 오차와 입력을 확인한다. 실험 가중치는 운영 DB로 내보내지 않는다.
- 최종 평가 시작일은 연구 컨테이너의 `python -m research.novelty`에 `--evaluation-start YYYY-MM-DD`로 지정한다. 이전 구간에서 규칙을 확정한 후 `holdout` 지표를 확인한다. 입력 폴더에 사람이 검수한 `review.csv`를 추가하면 반복으로 오판한 건수와 놓친 건수도 집계한다. 열은 `event_id,ticker,factor_id,expected`이고 expected에는 보류를 제외한 판정명을 적는다.
