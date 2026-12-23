# 接入 GPU 节点

## 安装 Agent

准备一台 Linux x86_64 主机，安装 systemd、Python 3.9+、curl、sudo、NVIDIA 驱动、Docker 和 NVIDIA Container Toolkit。确认系统有 `docker` 组，`/usr/bin/docker`、`/usr/bin/python3`、`/usr/bin/nvidia-smi` 可执行。主机需要能通过 HTTPS 访问[控制台](cloud.md)。

数据盘需要 Linux loop 设备、ext4、`e2fsprogs` 和 `util-linux`，以及本机 rootful Docker。安装前确认 `sudo losetup -f` 可返回空闲设备，`/var/lib/autogpu-disks` 所在文件系统支持稀疏文件。如果要使用独立的物理硬盘，可提前将它挂载至这个目录。安装程序不会重新分区。

1. 在「GPU 节点 → 添加节点」填写唯一名称和可选分组，生成安装命令。
2. 在主机的交互式终端运行该命令。它从控制台下载 `dist/agent-linux-amd64.tar.gz` 对应的安装包并校验 SHA-256。按提示单独粘贴一次性注册令牌，30 分钟内有效。令牌只展示一次，页面关闭前请完成注册。
3. 安装程序检查 GPU 并在缺少 `autogpu-ssh:1` 时构建镜像。若主机不能访问镜像仓库，可先在可信环境中构建并导入相同标签的镜像。
4. 回到控制台核对显卡型号、数量和心跳。节点在 45 秒内没有有效上报会显示离线。

```sh
sudo systemctl status autogpu-agent autogpu-storage --no-pager
sudo journalctl -u autogpu-agent -u autogpu-storage -n 40 --no-pager
```

| 组件 | 作用 |
| --- | --- |
| `node/agent/main.go` | 编译为 `/opt/autogpu-agent/autogpu-agent`，主动注册、领取任务、上报结果和建立数据通道 |
| `node/runtime/node.py` | 校验允许的操作、容器 ID 和创建参数 |
| `node/runtime/remote.py` | 运行 `nvidia-smi` 和 Docker 命令 |
| `node/runtime/storage.py` | 本机存储服务以 root 运行，通过仅本机 Agent 组可访问的 Unix 套接字管理 ext4 镜像 |
| `node/runtime/bridge.py` | 检查容器标签、镜像和状态，连接指定容器内部的 SSH 服务 |
| `node/images/` | 构建用户镜像，默认使用 `Dockerfile` 和 `entrypoint.sh` |

节点凭证位于 `/var/lib/autogpu-agent/config.json`，只供本机使用。吊销凭证后公网映射被取消，已运行的容器保留。Agent 下一次认证失败后以状态 77 退出。请勿重复安装或复制其他节点的凭证。

## 创建和交付实例

实例的 SSH 服务只监听容器内的 `127.0.0.1:22`。Agent 通过公网网关转发连接，GPU 主机无需开放实例端口。

在「容器管理」选择一张空闲 GPU，填写容器名称并选择公网或暂不开启 SSH。默认分配 4 CPU、16 GiB 内存和一张 GPU。在「SSH」弹窗复制命令并通过安全渠道交付密码。密码仅创建或重置时显示一次。

```sh
ssh -p 44607 gpu@gpu.example.org
whoami
nvidia-smi -L
```

管理员可以在 GPU 主机执行 `sudo docker exec <容器名> ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` 核对指纹。实例重建或公网端口重新分配时请重新核对。重置密码不会中断已建立的会话。

## 单卡轮换

关机会中断训练和 SSH 会话，保留原容器、密码、数据盘和已分配的端口。确认关机后，其他实例才能使用这张显卡。开机在原节点按 GPU UUID 重新检查并占用原卡，卡被占用或已移除时无法启动。请先保存训练进度。重启会中断任务，不能用于让出显卡。

请通过 AutoGPU 操作受管容器。节点在同一把锁内读取 Docker 状态并执行操作，暂停、重启中等状态仍保留显卡。外部进程和绕过 Agent 启动的工作负载不受调度约束。

## 数据盘管理

在「数据盘管理」单独新建，或创建容器时选择新建。容量为 1–16384 GiB 的整数，默认 50 GiB，受节点可分配空间限制。盘名默认和容器同名，也可单独填写。名称以英文字母或数字开头，最多 48 位，其余可用英文字母、数字、点、下划线、短横线。无可分配空间时只能挂载已有盘或不挂载。

- **写入**　每块新盘使用 `/var/lib/autogpu-disks/<id>/disk.img` 中的独立 ext4 文件系统。登录后执行 `cd /workspace`。只有写到挂载目录内的文件受此盘配额保护。家目录和系统盘仍使用 Docker 存储，删除容器时会丢失。
- **用量**　容量是镜像上限，ext4 元数据会占用部分空间。用量和百分比来自文件系统统计，随节点上报更新。可在容器内用 `df -h /workspace` 查看。新盘按需占用物理空间，分配时会扣除其他限额盘尚未写入的容量，并预留 1 GiB。其他程序仍可能占用宿主空间，请监控所在磁盘。
- **扩容**　在「数据盘管理」选择「扩容」，输入新的总容量。绑定的盘也可在线扩容，不提供缩容。扩容中断后如果显示「重试扩容」，检查存储服务日志后重试同一目标容量。
- **复用**　每块盘只绑定一个受管容器，关机后仍保持绑定。删除容器后可在同一节点新建容器并挂载原盘。挂载前请核对使用者，新用户将能读取原盘文件。若创建容器失败，请先刷新并检查是否已有同名数据盘。
- **删除**　单独删除未绑定的数据盘会永久清除盘内文件。服务启动时自动重新挂载保留的镜像，不能手动改动镜像或挂载目录。请定期将重要文件另行备份。
- **旧盘**　已有 Docker 命名卷标记为「未限额」，可继续挂载，不会自动转换。不提供这类卷的用量统计和在线扩容。
