#!/bin/bash
# Cross-compile the node installer without copying any operator state.
set -euo pipefail
cd "$(dirname "$0")/.."
command -v go >/dev/null || { echo '需要 Go 1.22+ 构建 Agent' >&2; exit 1; }
umask 022
mkdir -p dist
stage=$(mktemp -d "$PWD/dist/build.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
mkdir -p "$stage/package/images"
(cd node/agent && CGO_ENABLED=0 GOOS=linux GOARCH=amd64 go build -trimpath -buildvcs=false -ldflags='-s -w' -o "$stage/package/autogpu-agent" .)
cp LICENSE node/agent/{install.sh,autogpu-agent.service,autogpu-storage.service} node/runtime/{node.py,bridge.py,remote.py,storage.py} "$stage/package/"
cp node/images/{Dockerfile,entrypoint.sh} "$stage/package/images/"
python3 scripts/archive.py "$stage/agent.tar.gz" "$stage/package" \
  LICENSE autogpu-agent autogpu-agent.service autogpu-storage.service install.sh node.py bridge.py remote.py storage.py images/{Dockerfile,entrypoint.sh}
mv "$stage/agent.tar.gz" dist/agent-linux-amd64.tar.gz
