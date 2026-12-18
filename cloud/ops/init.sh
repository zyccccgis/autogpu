#!/bin/bash
# Fresh Linux hosts only. Never replace credentials or initialize over a database.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $EUID == 0 && -f .env ]] || { echo '请以 root 运行并先配置 .env' >&2; exit 1; }
[[ ! -e .runtime/config && ! -e .runtime/db && ! -e .runtime/gateway ]] || {
  echo '检测到已有部署，已取消初始化。升级时请沿用原配置。' >&2; exit 1;
}
for tool in openssl ssh-keygen install; do command -v "$tool" >/dev/null; done
uid=$(sed -n 's/^RELAY_UID=//p' .env)
gid=$(sed -n 's/^RELAY_GID=//p' .env)
[[ $uid =~ ^[1-9][0-9]*$ && $gid =~ ^[1-9][0-9]*$ ]] || { echo '请在 .env 设置 RELAY_UID 和 RELAY_GID' >&2; exit 1; }
umask 077
mkdir -p .runtime/{certs,relay,acme/.well-known/acme-challenge}
install -d -m700 -o "$uid" -g "$gid" .runtime/{config,db,routes,gateway}
openssl rand -hex 24 > .runtime/config/admin
ssh-keygen -q -t ed25519 -N '' -C autogpu-control -f .runtime/config/id_ed25519
touch .runtime/config/known_hosts
chown "$uid:$gid" .runtime/config/{admin,id_ed25519,known_hosts}
echo '初始化完成。管理员密码已写入 .runtime/config/admin，请妥善保管。'
