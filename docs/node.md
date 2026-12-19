# 接入 GPU 节点

## 安装 Agent

准备一台 Linux x86_64 主机，安装 systemd、Python 3、curl、sudo、NVIDIA 驱动、Docker 和 NVIDIA Container Toolkit。确认系统有 `docker` 组，`/usr/bin/docker`、`/usr/bin/python3`、`/usr/bin/nvidia-smi` 可执行。主机需要能通过 HTTPS 访问[控制台](cloud.md)。

1. 在「GPU 节点 → 添加节点」填写唯一名称和可选分组，生成安装命令。
2. 在主机的交互式终端运行该命令。它从控制台下载 `dist/agent-linux-amd64.tar.gz` 对应的安装包并校验 SHA-256。按提示单独粘贴一次性注册令牌，30 分钟内有效。令牌只展示一次，页面关闭前请完成注册。
3. 安装程序检查 GPU 并在缺少 `autogpu-ssh:1` 时构建镜像。若主机不能访问镜像仓库，可先在可信环境中构建并导入相同标签的镜像。
4. 回到控制台核对显卡型号、数量和心跳。节点在 45 秒内没有有效上报会显示离线。

```sh
sudo systemctl status autogpu-agent --no-pager
sudo journalctl -u autogpu-agent -n 40 --no-pager
```

| 组件 | 作用 |
| --- | --- |
| `node/agent/main.go` | 编译为 `/opt/autogpu-agent/autogpu-agent`，主动注册、领取任务、上报结果和建立数据通道 |
| `node/runtime/node.py` | 校验允许的操作、容器 ID 和创建参数 |
| `node/runtime/remote.py` | 运行 `nvidia-smi` 和 Docker 命令 |
| `node/runtime/bridge.py` | 检查容器标签、镜像和状态，连接指定容器内部的 SSH 服务 |
| `node/images/` | 构建用户镜像，默认使用 `Dockerfile` 和 `entrypoint.sh` |

节点凭证位于 `/var/lib/autogpu-agent/config.json`，只供本机使用。吊销凭证后公网映射被取消，已运行的容器保留。Agent 下一次认证失败后以状态 77 退出。请勿重复安装或复制其他节点的凭证。

## 创建和交付实例

实例的 SSH 服务只监听容器内的 `127.0.0.1:22`。Agent 通过公网网关转发连接，GPU 主机无需开放实例端口。

在「容器管理」选择一张空闲 GPU，填写容器名称并选择公网或暂不开启 SSH。默认分配 4 CPU、16 GiB 内存和一张 GPU。在「SSH」弹窗复制命令并通过安全渠道交付密码。密码仅创建或重置时显示一次。

```sh
ssh -p 443 gpu@gpu.example.org
whoami
nvidia-smi -L
```

管理员可以在 GPU 主机执行 `sudo docker exec <容器名> ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 核对指纹。实例重建或公网端口重新分配时请重新核对。重置密码不会中断已建立的会话。停止实例保留文件和资源分配，删除实例会清除容器文件并释放显卡和端口。请提前备份训练结果。
