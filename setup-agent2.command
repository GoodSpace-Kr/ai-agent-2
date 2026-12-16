#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
umask 077
[[ -f compose.yaml && -f db/schema.sql && -f .env ]] || { echo "Agent 2 폴더의 compose.yaml, db/schema.sql, .env 파일을 확인해 줘."; exit 1; }

echo "[1/4] Agent 2 전용 PostgreSQL 시작"
docker compose up -d --wait db
psql_local() {
    docker compose exec -T db psql -X -v ON_ERROR_STOP=1 -U agent2 -d agent2 "$@"
}
echo "[2/4] pgvector와 테이블 준비"
psql_local --single-transaction -f - < db/schema.sql
psql_local -c "SELECT extversion AS pgvector FROM pg_extension WHERE extname = 'vector';
SELECT tablename FROM pg_tables WHERE schemaname='agent2' ORDER BY tablename;"
echo "DB 준비 완료 (127.0.0.1:55432)"

echo "[3/4] 프로젝트 전용 Python 환경 준비"
if [[ ! -x .venv/bin/python ]]; then
    py=/opt/anaconda3/envs/rdagent/bin/python
    [[ -x $py ]] || py=python3
    "$py" -m venv .venv
fi
.venv/bin/python -m pip install --disable-pip-version-check -q -r requirements.txt
echo "[4/4] OpenAI 임베딩 및 검색 확인"
.venv/bin/python -m scripts.index_db
.venv/bin/python -m scripts.seed
