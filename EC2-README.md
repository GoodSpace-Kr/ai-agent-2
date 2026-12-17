# Agent 2를 EC2 한 대에서 실행하기

대상은 새 Ubuntu 24.04 LTS x86_64 서버다. 사용자 계정은 ubuntu로 가정한다. 이 묶음은 EC2를 생성하거나 요금을 발생시키는 배포를 자동으로 실행하지 않는다. 프로젝트는 Agent 2의 15분 연구 버전을 기반으로 했다. Agent 1 뉴스 추출 서버, 실제 주가 수집기, 맥의 DB 내용 및 인증 정보는 포함하지 않았다.

## 1. AWS에서 준비할 것

- [EC2 콘솔](https://console.aws.amazon.com/ec2/)에서 원하는 리전과 Ubuntu Server 24.04 LTS의 64비트 x86 이미지를 선택한다. CPU 2개와 메모리 8GB부터 소규모 테스트를 시작할 수 있다. PostgreSQL과 연구 작업을 함께 돌릴 계획이면 CPU 4개와 메모리 16GB, 암호화된 gp3 50GB를 초기 추정치로 잡는다. 실제 빌드와 작업량을 측정하고 조정한다. GPU는 필요 없다.
- SSH 키 페어의 .pem을 맥에 보관한다. 아래 예시는 공개 IPv4로 접속한다. 인바운드 규칙은 SSH TCP 22의 출발지를 내 공인 IP /32로 제한한다. 8002, 5432, 55432, 8000을 인터넷에 열지 않는다. 패키지 설치, 컨테이너 이미지 및 OpenAI 호출을 위한 외부 연결이 필요하다.
- 인스턴스·디스크·IPv4와 OpenAI API 사용료는 별도다. DB는 단일 EC2의 Docker 볼륨에 저장되며 별도 백업이 없으면 인스턴스와 볼륨 삭제 시 유실될 수 있다.

## 2. 맥에서 파일 전송

키 파일명과 IP, 압축 파일 위치를 실제 값으로 바꾼다. 압축을 풀지 않고 전송한다. 처음 연결할 때 서버의 SSH 지문을 확인한다.

```bash
KEY="$HOME/Downloads/agent2.pem"
HOST="ubuntu@EC2_PUBLIC_IP"
chmod 400 "$KEY"
scp -i "$KEY" "$HOME/Downloads/agent2-ec2.tar.gz" "$HOST:~/"
ssh -i "$KEY" "$HOST"
```

## 3. EC2에서 최초 배포

```bash
tar -xzf agent2-ec2.tar.gz
cd agent2-ec2
bash install-docker.sh
bash deploy.sh demo
bash deploy.sh start
bash deploy.sh status
```

- install-docker.sh는 빈 Ubuntu 서버에 Docker 공식 apt 저장소와 Engine, Compose 플러그인을 설치한다. Docker가 이미 있으면 작동 여부만 확인한다. 이 서버가 기존 애플리케이션과 공유되는 경우 먼저 기존 구성을 확인한다.
- demo는 로컬 합성 시세의 Scikit-learn 연구만 실행한다. OpenAI 키와 DB 연결은 필요 없다. 결과는 runtime/demo에 저장한다.
- start는 API를 빌드하고 처음에 서버 전용 OpenAI API 키 한 개를 숨김 입력으로 받는다. 기존 맥의 키 파일은 전송하지 않는다. 키를 채팅이나 명령행에 붙여 넣지 않는다. 서버의 runtime/secrets/openai에 평문으로 보관하고 파일 권한을 600으로 설정한다. 이 파일은 api에만 읽기 전용으로 연결한다. 제한된 개발용 서버 구성이다. 운영 전에는 인스턴스 역할과 중앙 비밀 관리 서비스로의 이전을 권장한다.
- DB 비밀번호는 최초 실행 시 .env에 임의 생성된다. 이 파일과 runtime은 소스와 함께 배포하거나 Git에 올리지 않는다. 앱은 OpenAI 임베딩과 채점에 같은 서버 전용 키를 쓴다. start는 기본 자료를 색인하고 검색을 확인하므로 임베딩 비용이 발생한다. 재시작 시 모델별로 누락한 문서를 색인한다.
- 업그레이드 시 기존 DB 볼륨과 관측값을 유지한다. 새 API의 종목별 조회를 확인한 뒤 이전에 저장된 미처리 Live 기사를 복구한다. 이어서 agent2-ec2 프로젝트의 기존 worker와 backend 컨테이너만 종료하고 제거한다. 복구 중 충돌이 발생하면 이전 결과를 덮어쓰지 않고 배포를 중단한다.
- 성공 시 db와 api가 실행된다. OpenAI 연결을 포함한 색인 단계에서 실패하면 로그와 키 권한, API 크레딧을 확인하고 start를 다시 실행한다. /health는 서비스 상태와 설정을 보여준다. 별도로 OpenAI 채점까지 검증하려면 아래 합성 기사 요청을 사용한다.
- Docker 볼륨이 기존에 있다면 .env를 덮어쓰지 않는다. CLI 명령은 압축을 푼 디렉토리 안에서 일반 ubuntu 계정으로 실행한다.

## 4. 맥에서 접속

새 터미널에서 아래 명령의 키 파일과 서버 주소를 바꾸고 연결을 유지한다. 맥에서 동일 포트를 사용 중이어도 되도록 18002로 연결했다.

```bash
ssh -i "$HOME/Downloads/agent2.pem" -N -o ExitOnForwardFailure=yes \
  -L 18002:127.0.0.1:8002 ubuntu@EC2_PUBLIC_IP
```

- [Agent 2 Swagger](http://127.0.0.1:18002/docs)
- [FastAPI 상태](http://127.0.0.1:18002/health)
- [NVIDIA 팩터](http://127.0.0.1:18002/v1/factors/NVDA)

EC2의 agent2-ec2 디렉토리에서 채점 요청을 검증할 수 있다. 이 요청은 OpenAI 과금이 발생한다. 합성 기사는 저장되지 않는다.

```bash
curl -fsS -H 'Content-Type: application/json' --data-binary @data/samples/extract-v1.json http://127.0.0.1:8002/v1/news
```

실제 기사는 POST /v1/news?persist=true 를 사용한다. Agent 1은 별도 서비스다. 동일 Compose 네트워크에 agent1이라는 이름으로 추가하고 컨테이너 안에서 0.0.0.0:8000에 수신하도록 해야 --raw가 기본 주소로 동작한다. 다른 방식으로 배포하면 .env의 AGENT1_URL에 신뢰하는 내부 주소를 지정한다. 이 설정만으로 기사 전달이 자동화되지는 않는다. Agent 1의 출력이 /v1/news에 전달되도록 호출하는 쪽을 설정한다.

## 5. 분봉과 Qlib 실행

Qlib 전용 이미지는 첫 실행 때 Linux x86_64용 pyqlib 0.9.7로 빌드한다. 맥의 local_qlib 이미지를 복사할 필요가 없다. Docker 설정을 검사하고 맥에서 Python 테스트를 실행했다. 이 패키지의 클린 이미지 빌드, Qlib 실행, OpenAI와 EC2 실연결은 아직 별도 검증이 필요하다.

```bash
bash deploy.sh demo-qlib
```

맥에서 야간 거래 재개 후 첫 15분의 실제 1분봉을 업로드한다. CSV의 timestamp는 분 시작 시각과 시간대를 함께 쓴다. data/templates의 양식과 OVERNIGHT.md의 연구 설명을 참고한다.

```bash
scp -i "$HOME/Downloads/agent2.pem" "$HOME/Downloads/bars.csv" ubuntu@EC2_PUBLIC_IP:~/agent2-ec2/runtime/live/bars.csv
```

EC2에서는 다음 중 원하는 작업을 실행한다. 연구에는 runtime/live를 입력으로, runtime/results를 출력으로 사용한다. 아래 명령은 한 번에 하나씩 실행한다. 실행 시 같은 이름의 CSV와 최신 보고서를 갱신하므로 보존할 연구 결과는 먼저 별도 복사한다.

| 명령 | 목적 |
|---|---|
| bash deploy.sh financials | runtime/live/financials.csv를 PostgreSQL에 등록 |
| bash deploy.sh export | DB 사건별 점수를 runtime/live/events.csv로 내보내기 |
| bash deploy.sh research | 기본 60거래일 학습, 15분 예측과 평가 |
| bash deploy.sh qlib | 같은 연구와 Qlib DataHandler 및 IC 평가 |
| bash deploy.sh store | 실데이터 결과를 DB에 실행 단위로 기록 |
| bash deploy.sh logs | API와 DB 로그 보기 |
| bash deploy.sh backup | runtime/backups에 PostgreSQL 논리 백업 생성 및 목록 검사 |
| bash deploy.sh stop | 컨테이너 중지. EC2 비용과 디스크 비용은 별도 |

뉴스 팩터 입력에는 수집 정상 여부를 표시한 coverage.csv도 필요하다. 실제 분봉 자동 수집이나 연구 일정 예약은 별도로 설정해야 한다. 실데이터 결과는 /v1/research/reopen에서 확인할 수 있다. 맥에 차트를 가져오려면 다음을 실행한다.

```bash
scp -i "$HOME/Downloads/agent2.pem" ubuntu@EC2_PUBLIC_IP:~/agent2-ec2/runtime/results/report.html "$HOME/Downloads/reopen-report.html"
```

통합 테스트 자료는 runtime/demo/report.html 또는 runtime/demo-qlib/report.html에 있다. 운영 백업은 EC2 바깥의 암호화 저장소에도 보관한다. DB 볼륨 삭제 옵션을 사용하지 않는다. 기존 맥 PostgreSQL 데이터가 필요하면 신규 EC2 DB를 사용하기 전에 별도 백업·복원 절차를 진행한다.

## 참고 문서

- [Docker Ubuntu 설치](https://docs.docker.com/engine/install/ubuntu/)
- [AWS EC2 시작하기](https://docs.aws.amazon.com/AWSEC2/latest/UserGuide/EC2_GetStarted.html)
- [Docker 호스트 포트 제한](https://docs.docker.com/engine/network/port-publishing/)
- [PyQLib 패키지](https://pypi.org/project/pyqlib/0.9.7/)


## 과거 뉴스 Backfill

`bash deploy.sh start`로 새 버전의 API를 띄운 뒤 `runtime/backfill/`에 뉴스와 선택 입력인 `bars.csv`, `coverage.csv`, `financials.csv` 등을 둔다. [입력 형식과 시간 기준](OVERNIGHT.md#backfill과-live)을 확인한다. 아래 명령 중 하나를 사용한다.

- `bash deploy.sh backfill --news`는 `news.jsonl`의 extract-v1 기사를 시간순으로 분석한다. 원문이라면 `--news --raw`를 사용하고 Agent 1 연결을 준비한다. 두 경우 모두 OpenAI 비용이 발생할 수 있다.
- `bash deploy.sh backfill --delay-minutes 3`은 준비된 `events.csv`로 재실행한다.

두 명령 모두 `runtime/backfill-results/`와 PostgreSQL에 실행 결과를 저장한다. 분봉이 없으면 일별 팩터와 사건 시각만 저장한다. Live의 입력과 최신 보고서는 유지한다.

## 주가와 재무제표 API

[수신 명세](docs/API.md)에 따라 JSON으로 적재한 뒤 `bash deploy.sh research --market-db` 또는 `bash deploy.sh backfill --market-db`로 연구한다. 두 경우 모두 같은 주가·재무 테이블을 읽는다. 기존 입력 CSV는 보존한다. 저장된 Backfill 기사에서 변경분을 다시 내보내 학습하려면 `bash deploy.sh backfill --db-news --market-db`를 실행한다. 원점수만 든 수동 CSV의 연구 결과는 Live에서 선택되지 않는다.

최초 전환 시 `start`는 기존 Live 원본을 유지하고 누락된 판정을 채운다. 사용 가능한 변경분 모델이 없고 DB에 Backfill 정성 점수와 분봉이 있다면 별도 `delta-*` 폴더에서 학습을 시도한다. 두 모드 모두 모호한 후보를 비교할 때 OpenAI 비용이 발생할 수 있다. `DELTA_MODEL=READY`가 되기 전까지는 Live 응답에서 변경분을 확인할 수 있으나 수익률은 `NO_BACKFILL_WEIGHTS`로 비워 둔다. 데이터가 나중에 채워지면 위의 DB 학습 명령을 실행한다.

## 팀원에게 명세와 예시만 공유하기

### 서버 권한이 없는 팀원

`results/team-swagger/index.html` 파일 하나를 팀 전용 저장소나 사내 공유 폴더로 전달한다. 받은 사람은 파일을 내려받아 브라우저에서 열면 된다. 계정·서버·인터넷 연결이 필요 없다. 파일을 받은 사람은 복사할 수 있으므로 공유 대상을 확인한다.

이 문서는 빌드 시점의 `docs/openapi.json`과 `docs/API.md` 예시를 담는다. 운영 서버 배포 버전과 다를 수 있다. [Swagger UI 설정](https://swagger.io/docs/open-source-tools/swagger-ui/usage/configuration/)에서 실행 버튼과 온라인 검증을 끄고 문서의 네트워크 요청을 차단했다. 실행 중인 API나 외부 CDN에 연결하지 않는다. 명세가 바뀌면 프로젝트 루트에서 다음과 같이 다시 생성한다.

```bash
TEMP_DIR=$(mktemp -d)
npm pack swagger-ui-dist@5.36.0 --ignore-scripts --pack-destination "$TEMP_DIR"
tar -xzf "$TEMP_DIR/swagger-ui-dist-5.36.0.tgz" -C "$TEMP_DIR"
.venv/bin/python -m scripts.team_swagger "$TEMP_DIR/package"
```

### 기존 EC2 접속 권한이 있는 팀원

중앙에서 한 파일만 관리하려면 EC2에서 문서 전용 정적 웹 서버를 사용한다. 기본 포트는 8003이다. 아래 예시는 SSH 접속이 가능한 Ubuntu 서버와 Docker를 가정한다. [Docker 포트 바인딩](https://docs.docker.com/engine/network/port-publishing/)은 루프백으로 제한한다. 8002와 8003 인바운드 규칙 추가, 운영 API 재배포, 도메인 구매가 필요 없다.

1. 배포 담당자가 맥에서 HTML만 전송한다. 키 경로와 EC2 주소를 실제 값으로 바꾼다.

```bash
KEY="$HOME/Downloads/agent2.pem"
HOST="ubuntu@EC2_PUBLIC_IP"
ssh -i "$KEY" "$HOST" 'mkdir -p "$HOME/agent2-team-docs"'
scp -i "$KEY" results/team-swagger/index.html "$HOST:~/agent2-team-docs/index.next"
ssh -i "$KEY" "$HOST" 'cd "$HOME/agent2-team-docs" && chmod 644 index.next && mv index.next index.html'
```

2. EC2에서 최초 한 번만 실행한다. 다음 업데이트부터는 1단계만 반복한다. 이 컨테이너에는 HTML 디렉터리만 연결하며 API 프록시와 DB 설정은 없다.

```bash
sudo docker run -d --name agent2-team-docs --restart unless-stopped \
  -p 127.0.0.1:8003:80 \
  -v "$HOME/agent2-team-docs:/usr/share/nginx/html:ro" nginx:alpine
curl -fsS -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8003/
```

3. 이미 SSH 권한이 있는 팀원이 각자의 계정과 키로 터널을 연다. 터널이 연결된 동안 [팀 전용 Swagger](http://127.0.0.1:18003/)에 접속한다. 접속 경로는 루트 `/`다.

```bash
ssh -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18003:127.0.0.1:8003 USER@EC2_PUBLIC_IP
```

읽기 전용 설정의 적용 범위는 문서 화면이다. 기존 서버 계정의 권한을 제한하는 기능은 없다. 문서 열람만 필요한 사람에게 EC2 계정이나 운영 키를 제공하지 않는다.
