#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/../.."
umask 077
RELAY_UID=$(sed -n 's/^RELAY_UID=//p' .env)
RELAY_GID=$(sed -n 's/^RELAY_GID=//p' .env)
[[ $RELAY_UID =~ ^[1-9][0-9]*$ && $RELAY_GID =~ ^[1-9][0-9]*$ ]]
install -d -m700 -o "$RELAY_UID" -g "$RELAY_GID" .runtime/{gateway,routes}
if [[ ! -f .runtime/gateway/id_ed25519 ]]; then
    ssh-keygen -q -t ed25519 -N '' -C autogpu-data -f .runtime/gateway/id_ed25519
fi
cp .runtime/config/known_hosts .runtime/gateway/known_hosts
chown "$RELAY_UID:$RELAY_GID" .runtime/gateway/{id_ed25519,known_hosts}
cat .runtime/gateway/id_ed25519.pub
