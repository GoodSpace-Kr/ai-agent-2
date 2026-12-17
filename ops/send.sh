#!/usr/bin/env bash
set -euo pipefail
archive=${1:?archive}
[[ "$GITHUB_SHA" =~ ^[a-f0-9]{40}$ && "$GITHUB_RUN_ID" =~ ^[0-9]+$ && "$GITHUB_RUN_ATTEMPT" =~ ^[0-9]+$ ]] || { echo 'Invalid deployment parameter' >&2; exit 2; }
[[ "$BUCKET" =~ ^[a-z0-9][a-z0-9-]{1,61}[a-z0-9]$ && "$INSTANCE" =~ ^i-[a-f0-9]{17}$ ]] || { echo 'Invalid deployment parameter' >&2; exit 2; }
[[ "$AWS_REGION" =~ ^[a-z0-9-]+$ ]] || { echo 'Invalid deployment parameter' >&2; exit 2; }
id="$GITHUB_SHA-$GITHUB_RUN_ID-$GITHUB_RUN_ATTEMPT"
uri="s3://$BUCKET/agent2/$id.tar.gz"
digest=$(sha256sum "$archive" | cut -d' ' -f1)
aws s3 cp "$archive" "$uri" --only-show-errors
# No secrets travel through SSM. All substituted values are validated above.
script=$(cat <<'REMOTE'
set -euo pipefail
umask 077
cd /home/ubuntu
base=$PWD/agent2-ec2
test -s "$base/.env" && test -s "$base/runtime/secrets/openai" || { echo "Bootstrap EC2 first"; exit 1; }
exec 9>"$base/runtime/release.lock"
flock -n 9 || exit 1
mkdir -p agent2-releases
dest="$PWD/agent2-releases/$RELEASE_ID"
mkdir "$dest"
cd "$dest"
aws s3 cp "$URI" release.tar.gz --region "$REGION" --only-show-errors
echo "$DIGEST  release.tar.gz" | sha256sum -c -
# Docker COPY preserves modes but assigns root ownership. Make only the
# packaged source readable by the non-root image user inside the private release.
(umask 022; tar xzf release.tar.gz)
cd agent2-ec2
ln -s "$base/.env" .env
ln -s "$base/runtime" runtime
bash deploy.sh backup
# Keep build output on EC2. SSM truncates stdout and we need the final receipt.
if ! bash deploy.sh start > "$dest/start.log" 2>&1; then
  echo "Startup failed. Inspect $dest/start.log on EC2." >&2
  exit 1
fi
curl -fsS --max-time 10 http://127.0.0.1:8002/health | python3 -c 'import json, sys; sys.exit(json.load(sys.stdin).get("scorePolicy") != "delta-v1")'
# The previous API can still be healthy if the new one was never started.
active=$(sudo docker inspect -f '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' agent2-ec2-api-1)
test "$active" = "$PWD"
if [[ -f runtime/api-private-ip ]]; then
  curl -fsS --max-time 10 --noproxy '*' "http://$(<runtime/api-private-ip):8002/health" -o /dev/null
fi
ln -s "$PWD" "$dest/next"
mv -Tf "$dest/next" /home/ubuntu/agent2-current
test /home/ubuntu/agent2-current -ef "$PWD"
grep -Ex 'DELTA_MODEL=(READY|NO_BACKFILL_SCORES|NO_MINUTE_DATA|INSUFFICIENT_SAMPLES|SYNTHETIC_INPUT)' "$dest/start.log"
echo "AGENT2_ACTIVE=$RELEASE_ID"
REMOTE
)
# Parse the entire block before executing it. Compose exec -T can otherwise
# consume the rest of the shell script from stdin during the database backup.
command="set -e
sudo -H -u ubuntu env RELEASE_ID=$id URI=$uri REGION=$AWS_REGION DIGEST=$digest /bin/bash <<'AGENT2END'
{
$script
} </dev/null
AGENT2END"
params=$(jq -cn --arg c "$command" '{commands:[$c],executionTimeout:["2100"]}')
cid=$(aws ssm send-command --instance-ids "$INSTANCE" --document-name AWS-RunShellScript \
  --parameters "$params" --timeout-seconds 120 --query Command.CommandId --output text)
echo "SSM command $cid for revision $GITHUB_SHA"
for i in $(seq 1 230); do
  sleep 10
  if ! state=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$INSTANCE" --query Status --output text 2>&1); then
    [[ "$state" = *InvocationDoesNotExist* ]] && continue
    echo "Cannot read command status. Inspect SSM." >&2
    exit 1
  fi
  case "$state" in
    Success)
      receipt=$(aws ssm get-command-invocation --command-id "$cid" --instance-id "$INSTANCE" \
        --query StandardOutputContent --output text)
      if ! grep -Fxq "AGENT2_ACTIVE=$id" <<< "$receipt"; then
        echo "Missing active release confirmation for $id. Inspect $cid in AWS." >&2
        exit 1
      fi
      grep -Ex 'DELTA_MODEL=(READY|NO_BACKFILL_SCORES|NO_MINUTE_DATA|INSUFFICIENT_SAMPLES|SYNTHETIC_INPUT)' <<< "$receipt"
      echo "Deployed $id"
      exit 0
      ;;
    Pending|Delayed|InProgress) continue ;;
    *) echo "SSM returned $state. Inspect $cid in AWS."; exit 1 ;;
  esac
done
echo "Timed out waiting for SSM. Check command before retrying." >&2
exit 1
