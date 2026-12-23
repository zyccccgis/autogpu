#!/bin/bash
set -euo pipefail
export PATH=/usr/sbin:/usr/bin:/sbin:/bin
cd "$(dirname "$0")"
[[ $EUID == 0 && $(uname -sm) == 'Linux x86_64' && ${1:-} == https://* ]] || { echo '请在 Linux x86_64 节点以 sudo 运行安装命令'; exit 1; }
state=/var/lib/autogpu-agent
app=/opt/autogpu-agent
user=autogpu-agent
[[ ! -e $state/config.json ]] || { echo '已接入过 AutoGPU，请勿重复安装'; exit 1; }
for tool in /usr/bin/docker /usr/bin/nvidia-smi /usr/bin/python3 systemctl runuser mkfs.ext4 resize2fs losetup mount umount findmnt; do command -v "$tool" >/dev/null || { echo "缺少 $tool"; exit 1; }; done
getent group docker >/dev/null
losetup -f >/dev/null
nvidia-smi -L
docker info >/dev/null
if docker ps -aq --filter label=io.autogpu.managed=1 | grep -q .; then echo '已有受管实例，拒绝重复接入'; exit 1; fi
if ! docker image inspect autogpu-ssh:1 >/dev/null 2>&1; then
    docker build -t autogpu-ssh:1 images
fi
docker run --rm --gpus all --entrypoint nvidia-smi autogpu-ssh:1 -L
if id "$user" >/dev/null 2>&1; then
    [[ $(getent passwd "$user" | cut -d: -f6) == "$state" && -f $app/.managed ]] || exit 1
else
    [[ ! -e $app && ! -e $state ]] || exit 1
    useradd --system --no-create-home --user-group --home-dir "$state" --shell /usr/sbin/nologin --groups docker "$user"
    install -d -m755 "$app"
    touch "$app/.managed"
fi
install -d -m700 -o "$user" -g "$user" "$state"
install -m755 autogpu-agent "$app/"
install -m644 LICENSE node.py bridge.py remote.py storage.py "$app/"
install -m644 autogpu-agent.service autogpu-storage.service /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now autogpu-storage.service
for i in {1..50}; do [[ -S /run/autogpu-storage/control.sock ]] && break; sleep 0.1; done
[[ -S /run/autogpu-storage/control.sock ]] || { echo '数据盘服务未启动'; exit 1; }
cd "$app"
read -rs -p '请粘贴后台的一次性注册令牌，按回车继续：' token </dev/tty
echo
printf '%s' "$token" | runuser -u "$user" -- ./autogpu-agent register "$1"
unset token
systemctl enable --now autogpu-agent.service
systemctl is-active --quiet autogpu-agent.service
echo '节点已注册，请在控制台核对显卡和节点状态。'
