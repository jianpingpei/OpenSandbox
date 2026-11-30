# Linux 验证

集群回滚后，使用宿主机 Docker 上的一次性 Python 3.10 builder 容器验证同一提交。第一次仅挂载 server 子树，4 项测试因引用仓库其他目录的文件而失败。补入该提交的 release 描述、execd bootstrap、共享 FastPath fixture 和 lifecycle OpenAPI 后，以 uv.lock 安装 all-groups 依赖并重跑。Ruff 通过，全量 pytest 得到 **3259 passed、34 skipped、13 warnings，退出 0**，用时 62.11 秒。这个检查未改动集群。[Linux 退出码与输出](./linux-check.txt)
