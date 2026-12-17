#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"
umask 077
if [ "$(id -u)" = 0 ]; then echo 'Run as ubuntu, without sudo. Only Docker commands use sudo.' >&2; exit 1; fi
if [ "$(uname -m)" != x86_64 ] || [ "$(uname -s)" != Linux ]; then echo 'This package targets x86_64 Linux.' >&2; exit 1; fi
mkdir -p runtime/{secrets,live,results,backfill,backfill-results,demo,demo-qlib,backups}
chmod 700 runtime runtime/secrets
if [[ ! -f .env ]]; then
  if sudo docker volume inspect agent2-ec2_pgdata >/dev/null 2>&1; then
    echo 'The DB volume exists. Restore the original .env before deployment.' >&2; exit 1
  fi
  printf 'POSTGRES_PASSWORD=%s\nAPP_UID=%s\nAPP_GID=%s\n' "$(openssl rand -hex 32)" "$(id -u)" "$(id -g)" > .env
fi
chmod 600 .env
source ops/compose-options.sh
dc(){
  sudo env "AGENT2_PRIVATE_IP=$private_ip" docker compose "${compose_files[@]}" --env-file .env "$@"
}
dc --profile batch config --quiet
case "${1:-help}" in
  start)
    dc build api
    if [[ ! -s runtime/secrets/openai ]]; then
      read -rs -p 'Paste a separate OpenAI key for this server (hidden): ' token
      printf '\n'
      [[ "$token" =~ ^sk-[a-zA-Z0-9_-]{32,}$ ]] || { echo 'Key format rejected.' >&2; exit 1; }
      printf '%s\n' "$token" >runtime/secrets/openai
      unset token
    fi
    chmod 600 runtime/secrets/openai
    dc up -d --wait --wait-timeout 240 db
    dc run --no-deps --rm api python -m scripts.index_db
    dc run --no-deps --rm api python -m scripts.seed
    # Build versioned weights before switching the running API, when history exists.
    stamp="delta-$(date -u +%Y%m%dT%H%M%SZ)-$$"
    state=$(dc run -T --no-deps --rm api python -m scripts.delta_setup prepare "$stamp")
    if [[ "$state" == TRAIN ]]; then
      dc --profile batch build research
      if dc --profile batch run -T --no-deps --rm research --mode backfill --market-db \
        --input "data/backfill/$stamp" --out "results/backfill/$stamp"; then
        state=$(dc run -T --no-deps --rm api python -m scripts.delta_setup publish "$stamp")
      else
        code=$?
        if [[ "$code" != 3 ]]; then exit "$code"; fi
        state=INSUFFICIENT_SAMPLES
      fi
    fi
    case "$state" in
      READY|NO_BACKFILL_SCORES|NO_MINUTE_DATA|INSUFFICIENT_SAMPLES|SYNTHETIC_INPUT) echo "DELTA_MODEL=$state" ;;
      *) echo "Unexpected delta training status" >&2; exit 1 ;;
    esac
    dc run -T --no-deps --rm api python -m scripts.delta_setup live
    dc up -d --wait --wait-timeout 240 api
    curl -fsS http://127.0.0.1:8002/health; echo
    curl -fsS http://127.0.0.1:8002/v1/factors/NVDA -o /dev/null
    # The old API has stopped accepting requests. Finish its pending Live rows.
    dc exec -T api python -c 'from app.database import recover_live; print("Recovered Live batches", recover_live())'
    dc exec -T api python -m scripts.delta_setup live
    # Retire only the two former services in this project. Leave volumes and batch jobs alone.
    for service in worker backend; do
      ids=$(sudo docker ps -aq --filter "label=com.docker.compose.project=agent2-ec2" \
        --filter "label=com.docker.compose.service=$service")
      for id in $ids; do
        sudo docker stop "$id"
        sudo docker rm "$id"
      done
    done
    dc ps
    ;;
  demo|demo-qlib|research|qlib)
    svc=research
    args=()
    if [[ "$1" = "qlib" || "$1" = "demo-qlib" ]]; then svc=qlib; args+=(--qlib); fi
    dc --profile batch build "$svc"
    if [[ "$1" == demo* ]]; then
      args+=(--input data/reopen_demo --out results/demo --as-of 2026-12-15T23:00:00Z)
    else
      if [[ "${2:-}" == "--market-db" ]]; then
        dc exec -T api python -m scripts.research_db market
        args+=(--market-db)
      else
        test -s runtime/live/bars.csv || { echo 'Upload runtime/live/bars.csv first.' >&2; exit 1; }
      fi
      args+=(--input data/live --out results/live)
    fi
    dc --profile batch run --no-deps --rm "$svc" "${args[@]}"
    ;;
  novelty)
    mode="${2:-backfill}"
    [[ "$mode" == live || "$mode" == backfill ]] && [[ $# -le 3 ]] &&
      [[ -z "${3:-}" || "$3" == --llm ]] || {
        echo 'Usage: bash deploy.sh novelty [backfill|live] [--llm]' >&2
        exit 2
      }
    args=()
    if [[ "${3:-}" == --llm ]]; then args+=(--llm); fi
    stamp="novelty-$(date -u +%Y%m%dT%H%M%SZ)-$$"
    src="data/$mode/$stamp"
    out="results/$mode/$stamp"
    dc --profile batch build research
    dc exec -T api python -m scripts.novelty --mode "$mode" --market-db --out "$src" "${args[@]}"
    dc --profile batch run --no-deps --rm --entrypoint python research \
      -m research.novelty --input "$src" --out "$out" --mode "$mode" --market-db \
      --as-of "$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    result_dir=results
    if [[ "$mode" == backfill ]]; then result_dir=backfill-results; fi
    echo "runtime/$result_dir/$stamp/comparison.json"
    ;;
  backfill)
    shift
    dc --profile batch build research
    delay=3
    options=("$@")
    for ((i=0; i<$#; i++)); do
      case "${options[i]}" in
        --delay-minutes) delay="${options[i+1]}" ;;
        --delay-minutes=*) delay="${options[i]#*=}" ;;
      esac
    done
    if [[ "${1:-}" == "--news" ]]; then
      shift
      args=()
      if [[ "${1:-}" == "--raw" ]]; then args+=(--raw); shift; fi
      if [[ " $* " == *" --market-db "* ]]; then args+=(--market-db); fi
      dc exec -T api python -m scripts.backfill data/backfill/news.jsonl --delay-minutes "$delay" "${args[@]}"
    elif [[ "${1:-}" == "--db-news" ]]; then
      shift
      dc exec -T api python -m scripts.research_db export --mode backfill --delay-minutes "$delay"
    fi
    if [[ " $* " == *" --market-db "* ]]; then
      dc exec -T api python -m scripts.research_db market --mode backfill
    fi
    dc --profile batch run --no-deps --rm research --input data/backfill --out results/backfill --mode backfill "$@"
    dc exec -T api python -m scripts.research_db store --mode backfill
    ;;
  export|store|financials)
    dc exec -T api python -m scripts.research_db "$1"
    ;;
  status) dc ps ;;
  logs) dc logs --tail 60 api db ;;
  stop) dc stop ;;
  backup)
    dest="runtime/backups/agent2-$(date -u +%Y%m%dT%H%M%SZ).dump"
    dc exec -T db pg_dump -U agent2 -d agent2 -Fc > "$dest.partial"
    dc exec -T db pg_restore --list < "$dest.partial" >/dev/null
    mv "$dest.partial" "$dest"
    echo "$dest"
    ;;
  *) echo 'bash deploy.sh {demo|demo-qlib|start|status|logs|financials|export|research|backfill|novelty|qlib|store|backup|stop}' ;;
esac
