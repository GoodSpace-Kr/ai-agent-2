#!/usr/bin/env bash
# Render only. Never bind the test IP on the CI host.
set -euo pipefail
cd "$(dirname "$0")/.."
export POSTGRES_PASSWORD=ci_placeholder
check_ports() {
  source ops/compose-options.sh
  [[ "$private_ip" == "$1" ]] || exit 1
  export AGENT2_PRIVATE_IP="$private_ip"
  docker compose "${compose_files[@]}" config --format json | python3 -c '
import json, os, sys
services = json.load(sys.stdin)["services"]
def hosts(service, port):
    rows = services[service]["ports"]
    assert all(str(p["published"]) == str(port) and p["target"] == port for p in rows)
    return sorted(p["host_ip"] for p in rows)
expected = ["127.0.0.1"]
if os.environ.get("AGENT2_PRIVATE_IP"):
    expected.append(os.environ["AGENT2_PRIVATE_IP"])
assert hosts("api", 8002) == sorted(expected)
assert not {"worker", "backend"}.intersection(services)
assert not services["db"].get("ports")
'
}
tmp=$(mktemp -d)
trap 'rm -rf "$tmp"' EXIT
ln -s "$PWD/ops" "$tmp/ops"
ln -s "$PWD/compose.ec2.yaml" "$tmp/compose.ec2.yaml"
cd "$tmp"
mkdir runtime
check_ports ""
printf '%s\n' '172.31.12.34' > runtime/api-private-ip
check_ports 172.31.12.34
printf '%s\n' '0.0.0.0' > runtime/api-private-ip
if (source ops/compose-options.sh) 2>/dev/null; then
  echo 'Wildcard binding unexpectedly accepted' >&2
  exit 1
fi
