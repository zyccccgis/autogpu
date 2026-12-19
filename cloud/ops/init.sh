#!/bin/bash
# Fresh Linux hosts only. Never replace credentials or initialize over a database.
set -euo pipefail
cd "$(dirname "$0")/../.."
[[ $EUID == 0 && -f .env ]] || { echo '请以 root 运行并先配置 .env' >&2; exit 1; }
[[ ! -e .runtime/config && ! -e .runtime/db && ! -e .runtime/routes ]] || {
  echo '配置或数据目录已存在，已取消初始化。' >&2; exit 1;
}
for tool in openssl install; do command -v "$tool" >/dev/null; done
umask 077
mkdir -p .runtime/{certs,acme/.well-known/acme-challenge}
install -d -m700 -o 10001 -g 10001 .runtime/{config,db,routes}
openssl rand -hex 24 > .runtime/config/admin
chown 10001:10001 .runtime/config/admin
echo '初始化完成。管理员密码已写入 .runtime/config/admin，请妥善保管。'
