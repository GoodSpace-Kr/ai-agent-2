# Agent 2 Git과 배포 가이드

처음에는 1단계만 진행해도 된다. AWS가 없어도 CI는 실행된다. 기준 폴더는 맥의 `~/BackEnd/ai-agent-2`다. 상위 폴더에는 다른 프로젝트와 실제 키 파일이 있다.

## 1. 저장소와 CI 시작

1. [GitHub 새 저장소](https://github.com/new)에서 이름을 `ai-agent-2`, 공개 범위를 **Private**으로 정한다. README, .gitignore, 라이선스 자동 생성은 끈다. 팀원이 같은 프로젝트를 이미 만들었다면 그 저장소와 먼저 이력을 맞춘다.
2. 제공된 설치 파일을 다운로드한 뒤 아래 명령을 실행한다. 설치기는 Git 저장소가 이미 있거나 추가할 파일과 충돌하면 중단한다. 최초 실행은 맥의 코드를 유지하며 설정 파일을 추가하고 .gitignore에 제외 규칙을 덧붙인다. 그다음 main 브랜치로 초기화하고 지정된 소스와 예제 파일만 첫 커밋 대상으로 등록한다.

```bash
cd ~/BackEnd/ai-agent-2
python3 ~/Downloads/install-agent2-cicd.py --check
python3 ~/Downloads/install-agent2-cicd.py
git diff --cached --stat
git status --short
```

3. 목록을 확인한다. `.env.example`은 빈 설정 예시다. `.env`, 키, 인증서, 운영 시세, DB 백업, 연구 결과는 포함되면 안 된다. `data/reopen_demo`는 합성 시세이고 `data/templates`는 빈 양식과 예시다. 실제 데이터를 이 두 폴더에 덮어쓰지 않는다.
4. 아래 OWNER를 GitHub 계정 또는 조직 이름으로 바꾼다. GitHub 로그인은 맥에서 사용하는 Git 인증 방식으로 처리한다. 토큰을 원격 URL에 넣지 않는다.

```bash
git commit -m "chore: initialize Agent 2 with CI and optional EC2 deployment"
git remote add origin https://github.com/OWNER/ai-agent-2.git
git push -u origin main
```

5. GitHub의 **Actions → Agent 2**에서 `verify`가 초록색이고 `deploy`가 건너뛰어진 상태인지 확인한다. 첫 실행은 이미지와 라이브러리를 내려받아 시간이 걸릴 수 있다. 비공개 저장소의 Actions 실행 시간과 AWS 비용을 확인한다.

## 2. 앞으로 개발할 때

하나의 저장소에서 FastAPI, Spring Boot, 연구 코드, 팩터 정의, DB 스키마, 배포 설정을 함께 버전 관리한다. Agent 1과는 `data/extract-v1.schema.json`을 기준으로 연동한다. 다른 팀이 소유한 Agent 1의 코드는 이 저장소에 포함되지 않는다.

```bash
git switch main
git pull --ff-only
git switch -c feat/factor-decay
# research/factors.py를 수정한 뒤
git add research/factors.py
git diff --cached
git commit -m "feat: adjust factor decay"
git push -u origin feat/factor-decay
```

GitHub에서 **Compare & pull request**로 main을 대상으로 PR을 연다. verify 통과와 변경 내용을 확인하고 **Squash and merge**로 합친다. 혼자 작업할 때는 승인자 1명 필수 규칙을 켜면 본인 PR이 막힐 수 있다. 플랜이 지원하면 main에 PR과 verify 통과를 필수로 설정하고 강제 푸시를 차단한다. 특히 .github/workflows, ops, Dockerfile과 배포 스크립트 변경을 검토한다.

| 구분 | 관리 위치 |
|---|---|
| 맥에서 사용하는 DB 설정 | 기존 compose.yaml, 기존 실행 명령 유지 |
| EC2 전체 서비스 | compose.ec2.yaml과 deploy.sh |
| 저장소 자동화 | .github/workflows/agent2.yml |
| 운영 키와 DB 암호 | EC2의 ~/agent2-ec2/runtime/secrets/openai 및 ~/agent2-ec2/.env |
| 실제 분봉과 결과 | 맥의 data/live, results 또는 EC2의 ~/agent2-ec2/runtime |
| DB 데이터 | EC2의 Docker 볼륨 agent2-ec2_pgdata |

CI는 PR을 열거나 업데이트할 때, main 푸시와 수동 실행 때 동작한다. ops/package.sh가 커밋한 파일에서 배포 묶음을 만들고 ops/check.sh가 임시 DB, pgvector, API, 백엔드, 워커를 시작한다. Docker 빌드 중 단위 테스트를 돌리고 네트워크를 차단한 Qlib 컨테이너에서 합성 분봉을 검증한다. 실제 OpenAI 호출과 Agent 1 연결은 별도로 확인한다. 키 검사는 일부 패턴만 확인하므로 푸시 전 검토가 중요하다.

## 3. EC2 한 대에서 첫 배포

이미 기존 EC2 가이드로 서버를 구동했다면 기존 디렉터리와 DB 볼륨을 유지하고 4단계로 간다. 처음이라면 최신 main에서 아래 명령으로 압축 파일을 만든다.

```bash
cd ~/BackEnd/ai-agent-2
git switch main
git pull --ff-only
bash ops/package.sh "$HOME/Downloads/agent2-ec2.tar.gz"
```

저장소의 EC2-README.md에 따라 Ubuntu x86_64 서버에 압축 파일을 전송하고 ubuntu 계정으로 `~/agent2-ec2`에서 설치와 `bash deploy.sh start`를 완료한다. 서버에서 별도 키를 한 번 입력한다. 맥의 원본 키 파일을 전송하지 않는다. 실제 인덱싱은 OpenAI 비용이 발생할 수 있다. 서버는 docker 명령에 비밀번호 없는 sudo를 사용할 수 있어야 한다.

## 4. GitHub Actions에서 AWS에 연결

이 구성은 동일한 코드 버전을 서버에서 다시 빌드한다. 테스트 당시의 바이너리를 그대로 배포하지 않으므로 외부 패키지 변경이 영향을 줄 수 있다. 운영 키는 서버에 두고 GitHub는 OIDC로 임시 AWS 권한을 얻는다. AWS 리소스는 자동 생성하지 않는다.

1. EC2와 같은 리전에 퍼블릭 액세스를 차단한 S3 버킷을 만든다. 이름에는 영문 소문자, 숫자, 하이픈만 쓴다. 기본 SSE-S3 암호화를 가정한다. agent2/ 경로에 올리는 파일은 코드 배포본이다. 보관 기간을 설정한다.
2. EC2 역할에 AmazonSSMManagedInstanceCore와 ops/iam-example.json의 ec2ReadRelease 정책을 붙인다. 서버에서 SSM Agent가 동작하고 Systems Manager의 관리형 노드 목록에 온라인으로 보여야 한다. ubuntu 계정에서 AWS CLI v2가 작동하는지 `aws --version`으로 확인한다. EC2에서 SSM, S3, 패키지 저장소 등으로 나가는 HTTPS가 필요하다. GitHub용 SSH 인바운드 규칙은 추가하지 않는다.
3. IAM에서 GitHub OIDC 공급자를 등록한다. 공급자 URL은 `https://token.actions.githubusercontent.com`, 대상은 `sts.amazonaws.com`이다. GitHub 배포용 역할을 별도로 만든다. ops/iam-example.json의 githubTrustPolicy를 신뢰 정책에, githubPermissions를 권한 정책에 각각 적용한다. JSON의 최상위 세 항목은 분리해서 사용한다. ACCOUNT_ID, OWNER, OWNER_ID, REPO_ID, REGION, INSTANCE_ID, BUCKET을 실제 값으로 바꾼다.
4. 신뢰 정책의 sub는 실제 저장소와 main으로 제한한다. ID가 포함된 형식은 `repo:OWNER@OWNER_ID/ai-agent-2@REPO_ID:ref:refs/heads/main`이다. 기존 형식의 저장소라면 `repo:OWNER/ai-agent-2:ref:refs/heads/main`을 사용한다. 이 워크플로는 GitHub Environment를 지정하지 않는다. 와일드카드로 풀지 않는다. SSM 명령 권한으로 해당 서버에 높은 권한의 명령을 실행할 수 있으므로 저장소 쓰기 권한과 main 병합을 제한한다.
5. GitHub 저장소 **Settings → Secrets and variables → Actions → Variables → New repository variable**에서 아래 값을 등록한다.

| 이름 | 값 |
|---|---|
| AWS_REGION | 예를 들어 ap-northeast-2 |
| AWS_ROLE_ARN | GitHub 배포 역할의 ARN |
| EC2_INSTANCE_ID | i- 뒤에 17자리 16진수가 있는 인스턴스 ID |
| RELEASE_BUCKET | S3 버킷 이름만 입력 |
| AUTO_DEPLOY | 처음에는 만들지 않거나 false로 지정 |

### 기존 사설망 API 주소 유지

기본 바인딩은 루프백이다. 기존 서버가 VPC 내부에서도 API를 제공한다면 첫 자동 배포 전에 서버의 `~/agent2-ec2/runtime/api-private-ip` 파일에 해당 인스턴스에 할당된 사설 IPv4 한 개를 적는다. 이후 배포마다 API 8002에만 이 주소를 추가한다. Spring 8082는 루프백으로 유지하며 PostgreSQL은 호스트에 게시하지 않는다. 보안 그룹은 별도로 관리한다. 설정을 끄려면 해당 파일을 치운 뒤 재배포한다.

## 5. 배포와 장애 대응

**Actions → Agent 2 → Run workflow → main**으로 수동 배포한다. verify가 성공하면 현재 main의 소스 묶음을 S3에 올린다. SSM이 EC2에서 체크섬을 확인한 뒤 DB를 백업하고 서비스를 다시 빌드해 시작한다. 두 API의 상태를 확인한 뒤 성공한 버전을 `~/agent2-current`로 연결한다. 재색인 과정에 OpenAI 비용이 발생할 수 있다. 서버에서 다시 빌드하는 동안 일시 중단이 생길 수 있다. Qlib 연구 작업은 요청할 때 따로 실행한다.

수동 배포를 검증한 다음 AUTO_DEPLOY를 true로 바꾸면 main에 반영된 커밋이 verify를 통과할 때 자동으로 배포된다. false로 되돌리면 다음 자동 배포부터 멈춘다. 진행 중인 SSM 명령은 AWS에서 별도로 확인한다.

실패하면 Actions 로그의 명령 ID로 Systems Manager의 Run Command 기록을 확인한다. `~/agent2-current`는 마지막 성공 버전이며 첫 수동 배포 전에는 `~/agent2-ec2`를 사용한다. 배포 중 일부 서비스가 이미 교체됐을 수 있다. 자동 롤백은 없다. DB와 호환되는 이전 코드로 돌아가려면 해당 변경을 git revert로 취소한 PR을 병합한 후 재배포한다. DB 복원은 별도 작업이다. `runtime/backups`와 `~/agent2-releases`는 같은 서버에 누적되므로 디스크 사용량을 확인하고 중요한 백업은 서버 밖에도 보관한다.

[GitHub의 AWS OIDC 가이드](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws) · [AWS Systems Manager 설정](https://docs.aws.amazon.com/systems-manager/latest/userguide/run-command-setting-up.html) · [AWS CLI 설치](https://docs.aws.amazon.com/cli/latest/userguide/getting-started-install.html)
