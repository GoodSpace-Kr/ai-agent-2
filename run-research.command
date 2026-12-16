#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
py=${RESEARCH_PYTHON:-/opt/anaconda3/envs/rdagent/bin/python}
[[ -x "$py" ]] || py=python3
if [[ "${1:-}" == "--demo" ]]; then
  shift
  "$py" -m research.demo
  exec "$py" -m research.run --input data/reopen_demo --out results/reopen_demo --as-of 2026-12-15T23:00:00Z "$@"
fi
if [[ "${1:-}" == "--docker-qlib" ]]; then
  shift
  mkdir -p results/live
  exec docker run --rm --platform linux/amd64 --network none --entrypoint python \
    -v "$PWD/research:/study/research:ro" -v "$PWD/data:/study/data:ro" \
    -v "$PWD/results/live:/study/results/live" -w /study local_qlib:latest \
    -m research.run --input data/live --out results/live --qlib "$@"
fi
exec "$py" -m research.run --input data/live --out results/live "$@"
