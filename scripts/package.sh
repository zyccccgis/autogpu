#!/bin/bash
# Only ship the runtime, build files, public templates and prebuilt node installer.
set -euo pipefail
cd "$(dirname "$0")/.."
scripts/build-agent.sh
archive=$(mktemp "$PWD/dist/cloud.XXXXXXXX")
trap 'rm -f -- "$archive"' EXIT
python3 scripts/archive.py "$archive" . \
  .dockerignore .env.example LICENSE compose.yaml compose.pool.yaml \
  cloud/Dockerfile cloud/{__init__,agents,control,gateway,server}.py \
  cloud/static/{index.html,login.html,app.js,icons.svg,style.css,LUCIDE-LICENSE} \
  cloud/nginx/{edge.conf.stream-template,nginx.conf.template} \
  cloud/ops/{init.sh,autogpu-renew.service,autogpu-renew.timer} \
  dist/agent-linux-amd64.tar.gz
chmod 644 "$archive"
mv "$archive" dist/cloud.tar.gz
printf 'Cloud: dist/cloud.tar.gz\nNode:  dist/agent-linux-amd64.tar.gz\n'
