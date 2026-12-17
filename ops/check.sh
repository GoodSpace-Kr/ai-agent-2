#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
[[ "${GITHUB_ACTIONS:-}" = true && ! -e .env && ! -e runtime ]] || exit 1
export POSTGRES_PASSWORD=ci_placeholder APP_UID=$(id -u) APP_GID=$(id -g)
mkdir -p runtime/{live,results,secrets}
printf 'ci-placeholder\n' > runtime/secrets/openai
dc() { docker compose -p "agent2-ci-$GITHUB_RUN_ID" -f compose.ec2.yaml --profile batch "$@"; }
dc config --quiet
bash ops/check-bindings.sh
trap 'dc down --volumes --remove-orphans' EXIT
dc build api research qlib
dc up -d --wait --wait-timeout 200 db
dc exec -T db psql -X -v ON_ERROR_STOP=1 -U agent2 -d agent2 < db/schema.sql
dc up -d --no-build --wait --wait-timeout 240 api
test "$(dc exec -T api python -m scripts.delta_setup prepare delta-ci)" = NO_BACKFILL_SCORES
dc exec -T api python -m scripts.delta_setup live
dc exec -T api sh -c 'TEST_MARKET_DATABASE_URL="$DATABASE_URL" python -m unittest tests.test_live_delta.LiveDeltaDatabaseTests tests.test_observations.LiveDatabaseTests tests.test_market.MarketDatabaseTests tests.test_forecast.ForecastDatabaseTests tests.test_novelty_store.ReplayDatabaseTests -q'
curl -fsS http://127.0.0.1:8002/health
curl -fsS http://127.0.0.1:8002/v1/factors/NVDA -o /dev/null
docker run --rm --network none agent2-qlib:ec2 python -m research.run \
  --input data/reopen_demo --out /tmp/check --as-of 2026-12-15T23:00:00Z --qlib
