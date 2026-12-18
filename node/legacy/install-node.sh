#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
ip=${1:?Usage: install-node.sh NODE_IPV4}
/usr/bin/python3 -c 'import ipaddress,sys; ipaddress.IPv4Address(sys.argv[1])' "$ip"
ip -4 -o address show | grep -Fq " inet ${ip}/" || { echo '节点地址与本机不匹配'; exit 1; }
account=autogpu-node
dir=/opt/autogpu-node
ssh-keygen -lf cloud.pub >/dev/null
key=$(awk 'NR==1 && $1=="ssh-ed25519" {print $1,$2}' cloud.pub)
[[ $key =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ ]]
ssh-keygen -lf gateway.pub >/dev/null
gateway=$(awk 'NR==1 && $1=="ssh-ed25519" {print $1,$2}' gateway.pub)
[[ $gateway =~ ^ssh-ed25519\ [A-Za-z0-9+/=]+$ && $gateway != "$key" ]]
if id "$account" >/dev/null 2>&1; then
    [[ $(getent passwd "$account" | cut -d: -f6) == "$dir" && -f $dir/.managed ]] || exit 1
else
    [[ ! -e $dir ]] || exit 1
    useradd --system --no-create-home --user-group --home-dir "$dir" --shell /bin/sh -G docker "$account"
    install -d -m755 "$dir"
    touch "$dir/.managed"
fi
install -d -m755 "$dir/.ssh"
install -m644 node.py remote.py bridge.py "$dir/"
install -m644 /dev/null "$dir/.ssh/authorized_keys.new"
printf 'restrict,command="/usr/bin/python3 -Es %s/node.py %s" %s\n' "$dir" "$ip" "$key" >"$dir/.ssh/authorized_keys.new"
printf 'restrict,command="/usr/bin/python3 -Is %s/bridge.py" %s\n' "$dir" "$gateway" >>"$dir/.ssh/authorized_keys.new"
mv "$dir/.ssh/authorized_keys.new" "$dir/.ssh/authorized_keys"
touch "$dir/.autogpu.lock"
chown "$account" "$dir/.autogpu.lock"
chmod 600 "$dir/.autogpu.lock"
echo '{"action":"inspect"}' | runuser -u "$account" -- python3 -Es "$dir/node.py" "$ip" | python3 -c 'import json,sys; print(json.load(sys.stdin)["gpus"][0]["name"])'
echo 'AutoGPU 节点接入完成。首次接入还需构建 autogpu-ssh:1 实例镜像。'
