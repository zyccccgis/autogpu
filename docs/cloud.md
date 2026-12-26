# 公网控制台部署

目标环境为 Linux 云服务器、Docker Engine 和 Compose v2。默认安装路径是 `/opt/autogpu`。请准备一个空目录，并安装 OpenSSL。

## 1. 上传云端部署包

在构建机的仓库根目录执行，替换示例主机名。

```sh
make package
scp dist/cloud.tar.gz ops@gpu.example.org:~/cloud.tar.gz
```

在云服务器上解包。配置域名的 DNS 解析和安全组，允许可信来源访问 TCP 443，包括 GPU 节点的出口地址。请勿公开 8787、8789、4443 或 Docker API。示例配置还要求为可信 SSH 客户端放行 TCP 44607–44616。SSH 需要直接的 TCP 连接，只代理 HTTP 的服务无法转发 SSH。

```sh
sudo install -d -m 755 /opt/autogpu
sudo tar --no-same-owner -xzf ~/cloud.tar.gz -C /opt/autogpu
cd /opt/autogpu
sudo cp .env.example .env
sudoedit .env
```

`PUBLIC_IP` 填与证书匹配的域名或公网 IPv4，不带协议、端口或路径。控制台和网关使用 UID 和 GID 均为 10001 的非特权用户，请确认这两个 ID 在主机上未被其他用户或组占用。

## 2. 初始化并配置证书

```sh
sudo docker compose config --quiet
sudo ./cloud/ops/init.sh
```

初始化脚本生成管理员密码并创建数据目录。请勿重复执行。

以下命令使用已有可信证书。请将源路径替换为实际文件，并确保完整证书链匹配 `PUBLIC_IP`。

```sh
sudo install -d -m 700 .runtime/certs/live/autogpu
sudo install -m 644 /path/to/fullchain.pem .runtime/certs/live/autogpu/fullchain.pem
sudo install -m 600 /path/to/privkey.pem .runtime/certs/live/autogpu/privkey.pem
```

使用外部证书时，由运维方负责续期并更新这两个文件。证书更新后运行 `sudo docker compose exec -T web nginx -t` 和 `sudo docker compose exec -T web nginx -s reload`。

若已有 HTTP 服务提供 ACME 验证，可选择 Compose 中的 Certbot。设置 `ACME_CHALLENGE_DIR` 为该服务实际提供的 `.well-known/acme-challenge` 目录，确保域名的 80 端口能访问验证文件。在空证书目录中申请域名证书，替换示例域名。

```sh
sudo docker compose run --rm certbot certonly --webroot -w /var/www/acme --cert-name autogpu -d gpu.example.org
```

Certbot 使用相同证书路径。服务启动后可将 `cloud/ops/autogpu-renew.{service,timer}` 安装到 `/etc/systemd/system/`，执行 `sudo systemctl daemon-reload` 和 `sudo systemctl enable --now autogpu-renew.timer`。定时器每 8 小时检查一次，使用固定工作目录 `/opt/autogpu`。

## 3. 启动和验收

```sh
sudo docker compose build console
sudo docker compose up -d --wait
sudo docker compose exec -T web nginx -t
sudo docker compose ps
```

访问 `https://gpu.example.org`，按实际域名替换。在登录页输入账号 `admin` 和初始密码。密码保存在 `.runtime/config/admin`，只在受信任的服务器终端查看。登录会话有效期为 12 小时，控制台重启后需重新登录。首次启动时节点列表为空，按[节点接入指南](node.md)接入第一台主机。

`console` 和 `gateway` 复用同一镜像，分别运行 `python3 -m cloud.server` 和 `python3 -m cloud.gateway`。`web` 使用 `cloud/nginx/` 中的模板。控制台保持单进程，节点任务队列位于内存中，超时或重启后应先核对实例实际状态。

## 多个实例同时开放 SSH

示例 `.env` 默认设置 `COMPOSE_FILE=compose.yaml:compose.pool.yaml`。确认云服务安全组和主机防火墙允许可信客户端访问 TCP 44607–44616。端口池在整个控制台内共享，可为 10 个实例各保留一个端口。开关机不会改变端口，关机时网关停止转发。

「容器管理」显示剩余端口数。端口用完时可以暂不开启 SSH，或在闲置实例的「SSH」中关闭公网访问来回收端口。再次开启时可能分配不同端口。

只需一个 SSH 入口时，可在全新部署前注释掉 `COMPOSE_FILE` 行，使用共享 TCP 443 模式。已配置的端口不会自动迁移，切换模式前应先关闭受影响实例的公网访问，重新执行 `sudo docker compose up -d --wait` 后再开启。

## 日常维护

```sh
sudo docker compose logs --tail 40 console gateway web
sudo openssl x509 -in .runtime/certs/live/autogpu/fullchain.pem -noout -dates
```

`.runtime/db/live.db` 保存节点、监控、事件和端口分配。`.runtime/routes/active.json` 由控制台写入，网关只读。路由超过 75 秒未更新时网关断开连接。
