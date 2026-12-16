#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
python3 - <<'PY'
from pathlib import PurePosixPath
import re, subprocess, sys
files = subprocess.check_output(['git','ls-tree','-rz','HEAD']).split(b'\0')
for record in filter(None, files):
    info, name = record.split(b'\t',1)
    p = PurePosixPath(name.decode())
    if info.split()[0] not in (b'100644',b'100755'):
        sys.exit(f'No links or submodules allowed: {p}')
    if (p.name.startswith('.env') and str(p) != '.env.example') or any(
        re.fullmatch(r'(?i)(api_keys.*|\.aws|\.ssh|\.venv|secrets|runtime|results|credentials.*|id_rsa.*|id_ed25519.*|.*\.(pem|p12|key|pfx|dump|sqlite|db))', s) for s in p.parts
    ) or str(p).startswith(('data/live/','data/raw/','data/backfill/')) or (
        p.suffix.lower() == '.csv' and str(p.parent) not in ('data/templates','data/reopen_demo')
    ):
        sys.exit(f'Private or runtime file tracked: {p}')
PY
if git grep -IlE 'sk-[[:alnum:]_-]{32,}|-----BEGIN ([A-Z ]+ )?PRIVATE KEY-----|AKIA[A-Z0-9]{16}' HEAD --; then
  echo "Potential credentials detected. Remove and rotate exposed secrets." >&2
  exit 1
else
  test "$?" = 1 || exit 1
fi
git archive --format=tar.gz --prefix=agent2-ec2/ -o "${1:?output path}" HEAD -- \
  app backend data db research scripts tests requirements.txt Dockerfile.api Dockerfile.research \
  .dockerignore compose.ec2.yaml deploy.sh install-docker.sh ops/check.sh ops/check-bindings.sh ops/compose-options.sh ops/compose.vpc.yaml
