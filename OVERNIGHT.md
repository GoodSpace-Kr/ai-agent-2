# 거래 재개 직후 15분 연구

미국 주식의 Blue Ocean ATS 야간 세션을 기준으로 삼는다. 첫 1분봉 시가부터 15번째 분봉 종가까지의 수익률을 예측한다. 금요일 종가와 첫 거래가의 차이는 여기에 포함하지 않는다. 지난 60거래일 중 주말·공휴일로 거래일 사이에 공백이 생긴 뒤 처음 열린 세션만 학습한다. 하루에 여러 종목이 있으면 모두 같은 학습 또는 평가 구간에 넣는다.

## 주가와 재무제표를 API로 받는 경우

[JSON 수신 명세](docs/API.md)에 따라 공통 DB에 저장한다. `zsh run-research.command --market-db`로 시세와 재무 데이터를 불러온다. 기존 Backfill 명령에도 `--market-db`를 붙일 수 있다. 해당 옵션은 뉴스 입력과 달력을 유지하고, 세 종류의 시장 데이터만 DB 내보내기 결과로 교체한다. 수동 입력 CSV와 병합하지 않는다. 재무 정보를 뉴스 분석에 반영하려면 기사 채점 전에 적재한다.

## Backfill과 Live

기본값은 Live다. 두 모드 모두 거래일별로 개장 5분 전까지 사용할 수 있는 뉴스만 반영한다. 주말 뉴스는 다음 거래일에 합산한다.

| 모드 | 뉴스 사용 시작 시각 | 입력 폴더 | 결과 폴더 |
|---|---|---|---|
| Live | 실제 사용 가능 시각 `available_at`과 분석 완료 시각 `scored_at` 중 늦은 시각 | `data/live` | `results/live` |
| Backfill | 발행 시각 `published_at` + 가상 지연 시간(기본 3분) | `data/backfill` | `results/backfill` |

예를 들어 2025년 1월 3일 12:00 UTC에 발행된 뉴스는 12:03 UTC부터 반영된다. 1월 6일 거래일의 마감은 1월 6일 00:55 UTC다. 00:52:00에 발행된 뉴스까지 포함하고 00:52:01 기사는 다음 거래일로 넘긴다. 반감기는 발행 시점부터 계산한다. `scored_at`은 실제 2026년 분석 시각을 그대로 보존한다.

### 합성 데이터로 먼저 확인하기

    zsh run-research.command --mode backfill --demo

2025년 1월부터 2026년 12월까지 합성 종목 4개의 뉴스와 시세를 생성한다. DB나 유료 API를 호출하지 않는다. `results/backfill_demo/report.html`에서 결과를 확인할 수 있다.

### 과거 기사 일괄 처리

1. README의 초기화 절차로 PostgreSQL과 문서 색인을 준비하고 기존 API를 새 버전으로 재시작한다. 연구용 Python 환경도 준비한다.
2. `data/backfill/news.jsonl`에 Agent 1의 extract-v1 JSON을 한 줄에 한 기사씩 넣는다. 각 기사에 시간대가 있는 `publishedAt`이 필수다. 원문이라면 `newsId`, `source`, `publishedAt`, `title`, `content`를 넣고 Agent 1 서버를 실행한다.
3. 같은 기간의 분봉을 `data/backfill/bars.csv`에 넣으면 백테스트까지 실행한다. 분봉이 없으면 일별 팩터와 시각 기록을 먼저 저장한다. 일봉·재무·달력·수집 기록도 같은 폴더에 넣을 수 있다.
4. 아래 두 명령 중 입력에 맞는 한 줄을 실행한다. 실제 기사 분석에는 OpenAI 비용이 발생한다.

```bash
# extract-v1 JSONL
zsh run-research.command --mode backfill --news data/backfill/news.jsonl

# 원문 JSONL을 Agent 1에 먼저 전달
zsh run-research.command --mode backfill --news data/backfill/news.jsonl --raw
```

기사 발행 순서로 분석하고 기사마다 저장한다. 같은 ID·내용의 Backfill 기사는 이전 분석을 재사용한다. 실패하면 같은 명령으로 이어서 실행할 수 있다. 원문 모드는 Agent 1을 다시 호출한다. 같은 ID의 내용이 달라지면 중단한다. 이후 단계에서는 DB에 누적된 Backfill 기사 전체를 `events.csv`로 내보낸다. 이전 기사보다 오래된 뉴스를 뒤늦게 추가해도 기존 기사는 다시 채점하지 않으므로 최초 입력에 전체 이력을 포함하는 편이 좋다.

Backfill은 발행 시점까지 공개된 문서와 재무, 앞서 발행된 Backfill 기사만 검색한다. 기업·관계 근거가 당시 없으면 해당 팩터가 생성되지 않을 수 있다. 현재 모델 자체가 알고 있는 후속 정보까지 제거할 수는 없다. Live와 기사 ID 및 뉴스 검색 이력을 구분하고 Live 관측값과 실시간 예측 API에서 Backfill을 제외한다.

### 이미 채점한 사건으로 재실행

`data/templates/events.csv` 헤더를 사용한다. Backfill은 발행·수신·실제 분석 시각이 모두 필요하다. 예전 Live 데이터는 발행 시각이 원본에 있고 채점 근거가 당시 자료로 제한됐을 때만 재사용한다. 새 내보내기 도구는 기존 기사에서 분석 완료 시각이 없으면 저장 시각을 사용한다.

```bash
# 필요할 때만 기존 Live DB에서 새 파일로 내보낸다.
mkdir -p data/backfill
.venv/bin/python -m scripts.export_factors > data/backfill/live-export.csv

# 사용할 사건 파일을 data/backfill/events.csv로 준비한 뒤 실행한다.
zsh run-research.command --mode backfill
zsh run-research.command --mode backfill --delay-minutes 5 --as-of 2026-12-16T12:00:00+09:00 --store
```

`--news` 없이 실행하면 API 호출 없이 CSV를 다시 계산한다. `--news` 또는 `--store`를 쓰면 PostgreSQL에도 실행별로 저장한다. `--as-of`는 재현할 마지막 시각이다. `coverage.csv`가 없을 때 Backfill은 종목별 첫 사용 가능 사건부터 종료 시점까지 수집이 완료됐다고 가정한다. 누락 구간이 있다면 `coverage.csv`를 제공한다. 이 파일이 있으면 두 모드 모두 `complete=1`인 종목·거래일만 사용한다. Live는 파일이 없으면 뉴스 팩터를 비워 둔다.

| 결과 | PostgreSQL | 내용 |
|---|---|---|
| `event_timing.csv` | `agent2.research_events` | 발행·수신·실제 분석·가상 사용 가능 시각(`ready_at`), 사건별 점수 |
| `daily_factors.csv` | `agent2.daily_factors` | 종목별 거래일 팩터, 사건 수, 수집 상태 |
| `summary.json` | `agent2.research_runs` | 모드, 지연 시간, 수집 가정, 평가 건수 |
| `report.html`, `path_estimates.csv` | `agent2.reopen_predictions` | 분봉이 있을 때 재개일별 예측과 실제 수익률 |

## 1. 가장 작은 입력

프로젝트 루트에서 data/live 폴더를 만들고 data/templates/bars.csv의 첫 줄 아래에 시세를 넣어 data/live/bars.csv로 저장한다. data/templates/bars-example.csv는 합성 종목 SIM1의 하루치 15행이다. 한 파일에 여러 종목과 여러 주를 이어 붙인다. 실제 시세와 예시 파일을 섞지 않는다.

    ticker,timestamp,open,high,low,close,volume
    SIM1,2026-01-05T10:00:00+09:00,100,101,99,100.5,1280

- timestamp는 분봉의 시작 시각이다. KST +09:00, 미국 동부의 해당 날짜 오프셋 또는 UTC Z가 필수다. 마감 시각으로 표기하는 업체는 1분을 빼고 변환한다.
- 첫 거래일 직전 저녁 20:00~20:14 미국 동부시간 15개 분봉을 사용한다. 한국 기준 보통 월요일 09:00~09:14 또는 10:00~10:14다. 월요일 미국 휴장이면 화요일로 이동할 수 있다. 평일 중 휴일 공백도 포함한다. 한국의 주간거래 시세가 어떤 거래소 체결인지 확인한다.
- 개별 종목의 동일 분·동일 사용 시각 중복, 시간대 누락, 불가능한 OHLC는 입력 오류다. 0 거래량·누락 봉은 보간하지 않는다. 한 봉이라도 비면 그 표본은 학습과 오차 평가에서 제외한다. 아직 도착하지 않은 미래 봉은 읽어도 사용하지 않는다.
- 기본 달력은 2024~2028 미국 정규 거래일을 바탕으로 다음 거래일 전날 20시를 가정한다. 특별 휴장·장애·다른 개장 시각은 data/live/calendar.csv로 덮어쓴다. 이 파일에는 일반 평일을 포함한 모든 거래일의 trade_date,open_at을 오름차순으로 넣는다. 첫 분석일보다 60거래일 이상 앞선 날짜부터 제공한다. 첫 행은 직전 거래일을 알 수 없어 재개일로 쓰지 않는다. 템플릿 외 연도에는 달력이 필수다. 2024~2025년은 [NYSE 휴장일](https://ir.theice.com/press/news-details/2023/NYSE-Group-Announces-2024-2025-and-2026-Holiday-and-Early-Closings-Calendar/default.aspx)과 [2025년 1월 9일 임시 휴장](https://ir.theice.com/press/news-details/2024/The-New-York-Stock-Exchange-Will-Close-Markets-on-January-9-to-Honor-the-Passing-of-Former-President-Jimmy-Carter-on-National-Day-of-Mourning/default.aspx)을 반영했다.
- 기준 시간 출처는 [Blue Ocean ATS의 세션 안내](https://my.blueocean-tech.io/faq/how-does-blue-oceanats-operate)와 [NYSE의 휴장일](https://www.nyse.com/markets/hours-calendars)이다. 수집 업체의 실제 운영 일정을 우선한다.

## 2. 실행

연구 환경에 research/requirements.txt를 설치한다. 기존 맥의 rdagent Python을 기본 사용한다. 다른 환경은 RESEARCH_PYTHON을 실행 파일 경로로 설정한다. 아래 명령을 프로젝트 루트에서 실행한다.

    zsh run-research.command --demo
    open results/reopen_demo/report.html

실제 CSV를 추가한 뒤 실행한다.

    zsh run-research.command
    open results/live/report.html

연구 단계에는 유료 API가 필요 없다. 각 실행에서 제공된 전체 CSV를 읽고 날짜별로 학습한다. CSV는 누적 보관한다. 새 분봉이 들어오면 다시 실행하면 된다. 장중 자동 구독은 포함하지 않는다. 예를 들어 특정 재개 시점 5분 전을 재현하려면 다음 옵션을 붙인다.

    zsh run-research.command --as-of 2026-12-14T09:55:00+09:00
    zsh run-research.command --features F01,F61,F76

기본은 Scikit-learn 실행이다. Qlib이 있는 Python에서는 --qlib을 붙인다. local_qlib:latest가 있는 기존 맥에서는 다음 옵션으로 실제 입력을 읽는다.

    zsh run-research.command --docker-qlib

Qlib 모드는 DataHandlerLP로 날짜×종목 데이터셋을 처리하고 calc_ic로 개별 팩터와 반감기별 IC·순위 IC를 별도로 출력한다. 두 모드 모두 동일한 Python 연구 코드가 회귀, 가중치, 제거 실험, 반감기별 예측 검증을 담당한다. 기본 연구에서 종목 매수·상위 10개 전략은 실행하지 않는다. 과거 KOSPI 일봉 예제는 research/legacy_daily.py에 분리했다.

## 3. Live에서 뉴스와 재무를 추가하는 방법

bars.csv만 있으면 직전 재개 구간의 5·10·15분 수익률을 입력 변수로 사용한다. 아래 파일은 필요할 때만 data/live에 넣는다. 빈 템플릿을 실데이터 폴더에 일괄로 복사하지 않는다.

| 파일 | 내용 |
|---|---|
| prices.csv | 거래일별 일봉과 실제 사용 가능 시각. 직전 정규장까지 확정된 값만 쓴다. 일봉 OHLCV가 없는 기간은 관련 수치 팩터가 비어 있다. |
| financials.csv | 발표 및 수집 후 사용 가능 시각과 재무 항목. 매 행은 해당 시점 기준 전체 스냅샷이며 새 발표까지 유지한다. 과거 수정 공시는 새 시각으로 추가한다. |
| events.csv | 사건별 고유 ID, 티커, 팩터, 점수, 기사 사용 시각과 채점 완료 시각. 두 시각 중 늦은 쪽까지 기다린다. 과거 재구성에는 당시 알 수 있었던 입력만 쓰고, 나중에 생성한 점수는 당시 실시간 예측으로 표시하지 않는다. |
| coverage.csv | 뉴스 수집이 정상 완료된 거래일·티커별 complete=1. 누락 또는 0이면 뉴스 값을 미확인으로 둔다. 미확인과 신규 사건 없음은 구분한다. |
| calendar.csv | 거래소별 달력 교체용. 첫 거래일 전날의 실제 야간 개장 시각을 기입한다. |

업무용 PostgreSQL과 연결하려면 먼저 관측값 테이블을 포함한 Agent 2 초기화를 완료한다. 재무 입력, 사건 내보내기, 모델 연구, 결과 기록 순서다.

    .venv/bin/python -m scripts.research_db financials
    .venv/bin/python -m scripts.research_db export
    zsh run-research.command
    .venv/bin/python -m scripts.research_db store

재무 정보는 발행 시점에 따라 agent2.financials에서 관련 기업의 최신 데이터를 가져와 실제 뉴스의 OpenAI 채점에 제공한다. PostgreSQL의 agent2.articles와 factor_api.observations를 조인해 events.csv를 내보낸다. 기존 파일 내용이 달라질 때는 백업한다. 수집 정상 여부는 별도로 coverage.csv에 기록해야 한다. 저장 단계는 agent2.research_runs, daily_factors, factor_weights, reopen_predictions에 실행별로 누적한다. 합성 실행은 저장하지 않는다. FastAPI의 GET /v1/research/reopen에서 마지막 실데이터 실행의 최신 세션 결과를 조회한다.

## 4. 계산과 검증

- 정보 마감은 야간 개장 5분 전이다. 현재 구간의 시가를 포함한 체결 데이터는 정답에만 사용한다. 미래 수익률은 분별 종가 / 첫 시가 − 1이다. 15개 시점을 동시에 예측한다. 예상 경로에 실제 시가를 곱하면 개장 후 가격 경로로 환산할 수 있다.
- 19개 정성 팩터는 DB에서 내보낸 입력의 변경분(새 상태 − 직전 상태) × 2^(−경과시간 / 반감기)를 사건별로 합산한다. 개별 상태는 −1~1, 변경분은 −2~2, 합산치에는 범위 제한이 없다. 실제 시간 72시간을 기본으로 24·120시간을 비교한다. 직전 뉴스 집계 마감 이후의 F62·F63·F80은 최신값을 쓴다. 기존 원본은 유지한다.
- 최근 60거래일 중 재개일 최소 5회와 종목·재개일 10행이 필요하다. 부족하면 예측은 비워 둔다. 조건을 충족해도 통계적 충분성을 보장하지 않는다. 현재 표본의 시점보다 앞서 15분이 모두 완료된 구간으로만 학습한다.
- Backfill과 Live 연구는 기본적으로 F01~F80 전체와 직전 거래 재개일의 5·10·15분 수익률을 합친 83개 변수를 검토한다. Qlib을 켜도 같다. `--features all`은 기본값과 같고, `--features F01,F61,F76`처럼 지정하면 해당 팩터와 직전 수익률 3개만 검토한다.
- 각 학습 구간에서 전체 행의 절반 이상이면서 최소 5행에서 관측되고 변동이 있는 열만 사용한다. 열별 결측은 과거 학습 중앙값으로 대체하며 `contributions.csv`에 표시한다. 후보 목록은 `summary.json`의 `features`, 날짜별 선별 결과는 `windows.csv`의 `features`에서 확인한다.
- Live 뉴스 응답이 새 후보로 학습한 계수를 사용하려면 변경 후 실데이터 Backfill을 다시 실행해 결과를 DB에 저장해야 한다. Live는 `summary.score_policy=delta-v1`인 Backfill 실행만 선택한다. 이전 형식의 CSV는 원점수 연구용으로 유지한다.
- 표준화는 매 시점 학습 구간에서 다시 계산한다. Ridge의 alpha는 5다. 일반 선형회귀는 비교용이며 표본 부족이나 매우 불안정한 구간은 제외한다. 기본 모델의 절편과 기여도 합이 예측 수익률이다. 기본 반감기는 검증 결과를 보고 사후 변경하지 않는다.
- 비교는 해당 입력이 관측된 행에서만 수행한다. 제거 후 오차에서 원래 오차를 뺀 값이 양수이면 해당 팩터를 포함한 모델의 오차가 작았다. IC는 같은 날 유효 종목 3개 이상이고 값이 달라야 산출한다. 한 종목도 경로 학습은 가능하다. 반감기별 수치와 회귀계수는 연관성 진단에 사용한다.

| 결과 | 용도 |
|---|---|
| daily_factors.csv | 일반 거래일 포함 날짜별 팩터 |
| training_matrix.csv | 재개일별 입력 및 r01~r15 정답. r열, first_open과 bars_seen은 학습 입력에서 제외한다. |
| windows.csv | 각 날짜에 실제로 쓴 학습 행·날짜 수와 마지막 정답 시각 |
| predictions.csv, latest.json | 15분 예상 수익률과 실제값 |
| path_estimates.csv, report.html | 1~15분 경로와 종목·날짜별 그래프 |
| validation.csv, experiments.csv | 기간과 팩터별 IC·순위 IC·제거 효과 |
| weights.csv, contributions.csv | 표준화 계수·절편·종목별 예측 기여도 |
| summary.json | 입력 해시와 평가 건수, 오차 기준선 |
| qlib_ic.csv | Qlib 사용 시 전체 관찰 구간의 보조 상관 분석 |

## 5. 검증 명령

    .venv/bin/python -m unittest discover -q
    /opt/anaconda3/envs/rdagent/bin/python -m unittest research.checks research.overnight_checks -q

합성 사례는 프로그램 동작을 확인하기 위한 것이다. 이 데이터로 실제 시장의 유효성이나 수익성을 판단할 수 없다.

