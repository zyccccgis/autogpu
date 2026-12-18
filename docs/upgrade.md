# 升级与回滚

## 从旧版平铺目录迁移

本次整理保留 SQLite 表结构、容器标签、网关路由格式和节点安装路径。云服务器上的 `.runtime/` 和 `.env` 必须保留。升级会重建服务，可能中断公网 SSH，请安排维护窗口并提前保存任务。

1. 在开发机执行 `make package`。将 `dist/cloud.tar.gz` 上传到服务器的临时目录，并解包到一个全新的暂存目录。以下示例使用 `/opt/autogpu-next`。
2. 在服务器上运行 `sudo bash /opt/autogpu-next/cloud/ops/backup.sh /opt/autogpu`。确认出现 `SQLite OK`，记下快照路径和回滚镜像标签。另行加密备份 `.runtime/config`、`.runtime/gateway`、`.runtime/certs` 和系统中继服务配置。快照包含 `.env` 和数据库，请限制访问并复制到安全位置。
3. 在原 `.env` 中保留 `PUBLIC_IP`、`GPU_IP`、`RELAY_UID`、`RELAY_GID` 及已有端口池设置。从旧 `compose.yaml` 的挂载源抄录 `/relay` 对应的主机目录到 `RELAY_DIR`，将 Certbot 验证目录写入 `ACME_CHALLENGE_DIR`。旧版写死在 Compose 内的这两项必须显式迁移。不要运行新装初始化脚本。
4. 确认暂存目录只有云端发布包的内容，再执行以下命令。新版使用 `cloud/Dockerfile` 和 `cloud/nginx/`，旧的平铺文件可以等验收后再归档。

```sh
cd /opt/autogpu
sudo cp -a /opt/autogpu-next/. .
sudo docker compose config --quiet
sudo docker compose build console
sudo docker compose up -d --wait --force-recreate console gateway web
sudo docker compose exec -T web nginx -t
sudo docker compose ps
```

检查控制台中的节点、GPU、容器 ID 和端口映射。确认已有 SSH 中继可用、证书续期任务正常。只更新云端不会更新已经安装的 Agent，也无需重复注册节点。

## 回滚

先暂停管理操作，记录当前节点及实例状态。停止新版 Compose 服务，将快照内 `app.tar.gz` 恢复到空的应用目录，保留原 `.runtime/` 挂载路径和所有者。使用快照中 `image-tag` 所列镜像重新标记为 `autogpu-console`，执行 `docker compose up -d --no-build --wait` 并重新验收。旧版与新版使用不同的构建文件路径，恢复时确保使用快照中的 Compose 文件。

应用回滚通常保留当前数据库。确需恢复 `live.db` 时，先停止写入、另存当前数据库并核对快照后发生的节点、端口和实例变化。恢复后检查数据库所有者和权限，避免旧路由指向已经回收的实例。数据库快照不包含 GPU 主机上的容器文件。
