#!/bin/bash
# Run on the cloud host before replacing files, including on flat v0.2 installations.
set -euo pipefail
cd "${1:-/opt/autogpu}"
umask 077
backup=$(mktemp -d .runtime/pre-upgrade.XXXXXXXX)
name=${backup##*/}
image=$(docker inspect -f '{{.Image}}' "$(docker compose ps -q console)")
tag="autogpu-console:$(echo "$name" | tr '[:upper:]' '[:lower:]')"
docker tag "$image" "$tag"
printf '%s\n' "$tag" > "$backup/image-tag"
files=(.dockerignore compose.yaml .env)
if [[ -f cloud/Dockerfile ]]; then
  files+=(LICENSE cloud node/runtime/remote.py dist/agent-linux-amd64.tar.gz)
else
  files+=(Dockerfile *.py static deploy)
fi
for optional in compose.pool.yaml agent-linux-amd64.tar.gz; do
  if [[ -f $optional ]]; then files+=("$optional"); fi
done
tar -czf "$backup/app.tar.gz" "${files[@]}"
tar -tzf "$backup/app.tar.gz" >/dev/null
docker compose exec -T console python3 - "$name" <<'PY'
import os, sqlite3, sys
from pathlib import Path
os.umask(0o077)
base = Path('/app/.data')
source = sqlite3.connect((base/'live.db').as_uri()+'?mode=ro', uri=True)
target = base/(sys.argv[1]+'.db')
target.touch(exist_ok=False)
copy = sqlite3.connect(target)
source.backup(copy)
if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
    raise SystemExit('SQLite backup failed quick_check')
print('SQLite OK, nodes:', copy.execute('SELECT COUNT(*) FROM nodes').fetchone()[0])
copy.close()
source.close()
PY
mv ".runtime/db/$name.db" "$backup/live.db"
chown root:root "$backup/live.db"
chmod 600 "$backup/live.db"
echo "Snapshot: $PWD/$backup  Image: $tag"
