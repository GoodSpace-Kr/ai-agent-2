#!/bin/zsh
set -eu
cd "${0:A:h}"
export PATH="/usr/local/bin:/opt/homebrew/bin:$PATH"
py=${RESEARCH_PYTHON:-/opt/anaconda3/envs/rdagent/bin/python}
[[ -x "$py" ]] || py=python3
mode=live
demo=0
news=""
typeset -a args raw
store=0
use_docker=0
market_db=0
while (( $# )); do
  case "$1" in
    --mode) mode=$2; shift ;;
    --mode=*) mode=${1#*=} ;;
    --demo) demo=1 ;;
    --delay-minutes) args+=("$1" "$2"); raw+=("$1" "$2"); shift ;;
    --delay-minutes=*) args+=("$1"); raw+=("$1") ;;
    --news) news=$2; shift; store=1 ;;
    --raw) raw+=(--raw) ;;
    --store) store=1 ;;
    --market-db) market_db=1 ;;
    --docker-qlib) use_docker=1 ;;
    *) args+=("$1") ;;
  esac
  shift
done
[[ "$mode" == live || "$mode" == backfill ]] || { echo 'Use --mode live or --mode backfill' >&2; exit 1; }
if (( demo )); then
  (( ! store && ! market_db )) || { echo 'Demo cannot ingest or store news' >&2; exit 1; }
  if [[ "$mode" == backfill ]]; then
    "$py" -m research.demo --backfill
    exec "$py" -m research.run --mode backfill --input results/backfill_demo/input --out results/backfill_demo --as-of 2026-12-15T23:00:00Z "${args[@]}"
  fi
  "$py" -m research.demo
  exec "$py" -m research.run --input data/reopen_demo --out results/reopen_demo --as-of 2026-12-15T23:00:00Z "${args[@]}"
fi
if [[ -n "$news" ]]; then
  [[ "$mode" == backfill ]] || { echo '--news requires --mode backfill' >&2; exit 1; }
  if (( market_db )); then raw+=(--market-db); fi
  .venv/bin/python -m scripts.backfill "$news" "${raw[@]}"
fi
if (( market_db )); then
  .venv/bin/python -m scripts.research_db market --mode "$mode"
  args+=(--market-db)
fi
args=(--input "data/$mode" --out "results/$mode" --mode "$mode" "${args[@]}")
if (( use_docker )); then
  mkdir -p "results/$mode"
  docker run --rm --platform linux/amd64 --network none --entrypoint python \
    -v "$PWD/research:/study/research:ro" -v "$PWD/data:/study/data:ro" \
    -v "$PWD/results/$mode:/study/results/$mode" -w /study local_qlib:latest \
    -m research.run --qlib "${args[@]}"
else
  "$py" -m research.run "${args[@]}"
fi
if (( store )); then
  .venv/bin/python -m scripts.research_db store --mode "$mode"
fi
