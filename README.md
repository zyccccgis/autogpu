# AutoGPU

用一台公网服务器管理多台 Linux GPU 主机。管理员在浏览器里查看显卡负载、分配 GPU、创建或回收 Docker 容器。用户拿到 SSH 命令和一次性展示的密码后，直接以 `gpu` 账号登录分配的容器。

适合实验室、个人设备和可信团队。当前没有陌生租户所需的网络隔离、磁盘配额和计费能力。部署前请阅读[安全说明](SECURITY.md)。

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

Agent 主动向云端发起连接。新节点无需对外开放宿主机 SSH 或 Docker API。控制台负责分配端口，网关按容器 ID 转发，用户身份验证在容器里完成。

## 本地体验

在仓库根目录运行以下命令。需要 Python 3.9+，可在 macOS 或 Linux 使用。

```sh
python3 -m cloud.server --demo
```

打开 [本地控制台](http://127.0.0.1:8787)。数据存放在 `.data/demo.db`，所有 GPU、容器和密码操作均为模拟，无需 Docker 或显卡。

## 部署到真实机器

1. 在开发机安装 Go 1.22+、Python 3、Bash 和 Make，运行 `make package`。
2. 只将 `dist/cloud.tar.gz` 上传到公网服务器，按[云端部署指南](docs/cloud.md)配置 HTTPS 和 Docker Compose。包内已经包含节点安装包。
3. 在「GPU 节点 → 添加节点」生成安装命令，按[节点接入指南](docs/node.md)在每台新主机运行一次。无需把仓库或云端密钥复制到 GPU 节点。
4. 在「容器管理」创建实例，选择一张空闲显卡。打开实例的「SSH」即可复制命令、重置密码或开关公网访问。

默认公网 443 端口同时承载 HTTPS 和一个实例的 SSH。多个实例需要同时登录时，启用[独立端口池](docs/cloud.md#多个实例同时开放-ssh)。

已有平铺目录版本请先阅读[升级与回滚](docs/upgrade.md)。保留传统 SSH 节点时，参见[兼容模式](docs/node.md#传统-ssh-节点)。

## 开发与许可

- `make test` 运行 Python 单元测试、JavaScript 语法检查和 Go 检查。
- `make package` 构建并核对两个部署包。
- `make smoke` 在隔离的 Docker 网络中验证注册、实例管理和 SSH 转发。

详见[贡献指南](CONTRIBUTING.md)。项目代码采用 [MIT 许可](LICENSE)。图标来自 Lucide，保留[原始许可](cloud/static/LUCIDE-LICENSE)。
