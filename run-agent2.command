#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
umask 077
if [[ ! -f .env ]]; then
    echo "기존 프로젝트의 .env가 필요합니다. 백업 복원 시 README.md를 확인하세요."
    exit 1
fi
docker compose up -d --wait db
if [[ ! -x .venv/bin/python ]]; then
    python3 -m venv .venv
    .venv/bin/python -m pip install -r requirements.txt
fi
export AGENT_MODE=rag
exec .venv/bin/python -m scripts.run_stack "$@"
