# 参与开发

从仓库根目录执行命令。项目使用 Python 3.9+ 标准库、Go 1.22+ 和原生 JavaScript。测试另需 Node.js、Bash、Make 和 OpenSSL。完整集成测试还需要 Docker。

```sh
make test       # Python、JS 语法、Go 测试与 vet
make package    # dist/cloud.tar.gz 和 dist/agent-linux-amd64.tar.gz
make smoke      # 使用临时 Docker 网络和模拟 GPU
```

`tests/agent-smoke.sh` 启动临时控制台、网关、Nginx 和 Agent，模拟节点上的 `docker` 与 `nvidia-smi`。它不需要真实节点、宿主机 Docker 套接字挂载或公网端口。分别验证共享 443 和独立端口。随后 `tests/docker-runtime.py` 使用真实的临时 Docker 容器与命名卷，替换 GPU 和 SSH 依赖，验证关机、开机、端口保留与跨容器读写。首次运行需拉取测试镜像。真实 GPU 驱动和 systemd 安装需在专用测试机上另行验证。

修改节点行为时同步检查 `node/runtime/`、`node/agent/`、`cloud/agents.py` 的参数和返回值。新增运行时文件时同步检查 `.dockerignore`、`cloud/Dockerfile`、`scripts/` 中的发布清单以及 `tests/check_packages.py`。Go 源码使用 `gofmt` 格式化。

提交前运行 `git diff --cached --check` 并检查暂存内容。使用示例域名和模拟数据。提交合并请求时说明影响的部署端和验证方法。

`tests/storage-linux.py` 在一次性 Linux 测试环境运行，需要空的存储目录、可用 loop 设备、挂载和在线扩容权限，不能直接在生产节点运行。它验证文件系统写满、用量、在线扩容、禁止缩容、重挂载和清理。常规 `make smoke` 无需特权，因此不包含此测试。
