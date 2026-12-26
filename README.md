# AutoGPU

[新手入门指南](docs/quickstart.md)

用一台公网服务器管理多台 Linux GPU 主机。管理员在浏览器里查看显卡负载、分配 GPU、创建或回收 Docker 容器。用户拿到 SSH 命令和一次性展示的密码后，直接以 `gpu` 账号登录分配的容器。

适合实验室、个人设备和可信团队。当前没有陌生租户所需的网络隔离、容器系统盘配额和计费能力。

## 每部分部署在哪里

| 位置 | 源码 | 运行内容 |
| --- | --- | --- |
| 阿里云 ECS 或其他公网 Linux 服务器 | [cloud/](cloud/)、[compose.yaml](compose.yaml) | Python 控制台、静态前端、SQLite、SSH 网关和 Nginx |
| 每台 GPU 主机 | [node/agent/](node/agent/)、[node/runtime/](node/runtime/) | Go Agent 和 Python 辅助程序，采集指标、管理容器和转发 SSH |
| GPU 主机上的用户容器 | [node/images/](node/images/) | `autogpu-ssh:1` 镜像，含 CUDA 运行时、Python 和 SSH 服务 |
| 开发机或 CI | [scripts/](scripts/)、[tests/](tests/) | 构建两个部署包，运行单元测试和隔离集成测试 |

```text
管理员 ── HTTPS ──┐                     ┌── console ── SQLite
                 ├── 公网 Nginx :443 ──┤
用户 ──── SSH ───┘                     └── gateway ── 实例 SSH
                           ▲                   ▲
                           │ HTTPS 领取任务     │ 加密数据通道
                           └──── GPU 节点 Agent ┘
                                     │
                              Docker + NVIDIA GPU
```

Agent 主动向云端发起连接。新节点无需对外开放宿主机 SSH 或 Docker API。控制台负责分配端口，网关通过对应节点的 Agent 通道转发到指定容器，用户身份验证在容器里完成。

## 部署步骤

1. 在开发机安装 Go 1.22+、Python 3、Bash 和 Make，运行 `make package`。
2. 只将 `dist/cloud.tar.gz` 上传到公网服务器，按[云端部署指南](docs/cloud.md)配置 HTTPS 和 Docker Compose。包内已经包含节点安装包。
3. 在「GPU 节点 → 添加节点」生成安装命令，按[节点接入指南](docs/node.md)在每台新主机运行一次。
4. 在「容器管理」创建实例，选择一张空闲显卡。打开实例的「SSH」即可复制命令、重置密码或开关公网访问。

使用示例配置时，443 承载 HTTPS，公网 SSH 从[独立端口池](docs/cloud.md#多个实例同时开放-ssh)分配。请在云端为可信客户端放行 TCP 44607–44616。

## 单卡分时使用

例如在同一节点创建容器 A，关机后即可把同一张卡分配给容器 B。B 关机后，A 可以用原来的 SSH 命令和密码重新登录。开机需要原卡空闲，系统不会抢占其他容器或自动换卡。

| 操作 | 显卡 | 容器系统与软件 | 已挂载的数据盘 | 公网 SSH |
| --- | --- | --- | --- | --- |
| 关机 | 释放 | 保留 | 保持绑定 | 断开并保留端口 |
| 开机 | 重新占用原卡 | 保留 | 保持绑定 | 恢复原端口 |
| 删除容器 | 释放 | 永久删除 | 保留，可在同一节点重新挂载 | 回收端口 |

节点有可分配空间时，创建容器默认新建 50 GiB 数据盘（可用空间不足时取可分配值）。在「数据盘管理」查看使用量或在线扩容。容量限制只适用于挂载的数据盘，重要文件请写在 `/workspace`。也可以选择已有的空闲盘或不挂载。只有挂载数据盘后，该目录中的文件才会在删除容器后保留。详见[节点存储说明](docs/node.md#数据盘管理)。

## 开发与许可

- `make test` 运行 Python 单元测试、JavaScript 语法检查和 Go 检查。
- `make package` 构建并核对两个部署包。
- `make smoke` 验证节点注册、两种 SSH 转发模式、单卡轮换和 Docker 数据卷复用。

详见[贡献指南](CONTRIBUTING.md)。项目代码采用 [MIT 许可](LICENSE)。图标来自 Lucide，保留[原始许可](cloud/static/LUCIDE-LICENSE)。
