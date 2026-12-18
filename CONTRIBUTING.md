# 参与开发

从仓库根目录执行命令。项目使用 Python 3.9+ 标准库、Go 1.22+ 和原生 JavaScript。测试另需 Node.js、Bash、Make 和 OpenSSL。完整集成测试还需要 Docker。

```sh
make demo       # 仅本地回环，默认 8787
make test       # Python、JS 语法、Go 测试与 vet
make package    # dist/cloud.tar.gz 和 dist/agent-linux-amd64.tar.gz
make smoke      # 使用临时 Docker 网络和模拟 GPU
```

`tests/agent-smoke.sh` 启动临时控制台、网关、Nginx 和 Agent，模拟节点上的 `docker` 与 `nvidia-smi`。它不需要真实节点、宿主机 Docker 套接字挂载或公网端口。首次运行需拉取测试镜像。真实 GPU 驱动和 systemd 安装需在专用测试机上另行验证。

修改节点行为时同步检查 `node/runtime/`、`node/agent/`、`cloud/agents.py` 的参数和返回值。新增运行时文件时同步检查 `.dockerignore`、`cloud/Dockerfile`、`scripts/` 中的发布清单以及 `tests/check_packages.py`。Go 源码使用 `gofmt` 格式化。

提交前运行 `git diff --cached --check` 并检查暂存内容。使用示例域名和模拟数据，遵守[安全说明](SECURITY.md)。提交合并请求时说明影响的部署端、验证方法、是否需要升级节点和回滚步骤。
