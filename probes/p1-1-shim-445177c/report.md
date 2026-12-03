# P1-1 + fork `e2b-shim` (`445177c`) KVM 预热重测报告

2026-12-03（UTC `2026-12-02T17:10–17:20`）在 Linux/amd64 KVM（`kind-fsb`，`firecracker-egress-pool` 固定 1/1）上完成 `@hpliStartAgain` 在 [Issue #2839 评论 7348140013](https://github.com/opensandbox-group/OpenSandbox/issues/2839#issuecomment-7348140013) 请求的预热闭环重测。

## 1. 测试版本与配置

- **Server 原型**：本地分支 `proto/p1-1-no-execd-template` 提交 `48b0ead2a0d2648ba22c877383e95a00c0b3648a`（基于 `a46553cc19a321a0ab200569ff149d7c80050b3e`），以独立隔离 Pod `p11-server-proto` 运行，复用 `opensandbox-server` ServiceAccount 与只读配置 `opensandbox-server-config`（`gateway.address = "<gateway-address>"`、`gateway.route.mode = "header"`）。
- **Shim 候选**：`hpliStartAgain/OpenSandbox@445177cb73ea17a9182cb0f2870a11a3c5df2a30`（Go 1.26.3，`CGO_ENABLED=0` `linux/amd64`，二进制 SHA-256 `1b88557f0657404f00025c195779c06814ddbde2d4c9e8a20823a4d223b3d29c`）。`adapter` 与 `router` 分别监听 `127.0.0.1:18081` 和 `127.0.0.1:18082`，配置 `default_user: "ubuntu"`、`expected_envd_version: "0.8.0"`、`domain: "sandbox.example.invalid"`。
- **SDK 客户端**：`python:3.12-slim` 容器内未修改的 PyPI `e2b==2.62.1`。

## 2. 模板构建与 Native 预热

- 创建 `injectExecd: false` 模板 `tpl-928779fc-3058-4c47-9004-5cdb5159cf78`，`56.539 s` 达到 `Succeeded`（`artifactDigest=3a8125b62ce734995fa9a9627a19453f8e4af8612eb90c8d3254c338c995ab36`）。
- Native 预热沙箱 `fsb-1cc64ab7-2bf5-43ff-9b9a-54632f38eda8` 用时 `38.447 s` 达到 `Running`，在 guest 内确认 `uid=1000(ubuntu)` 与 `/home/ubuntu`（`drwxr-x--- ubuntu:ubuntu`）存在后销毁并等待 `404`（`2.44 s`）。

## 3. `e2b==2.62.1` 验收结果

### Run 1（零延迟直连）— Checkpoint 1 通过，Checkpoint 2 命中状态收敛竞态

| 检查点 | 结果 | 观测与说明 |
| --- | --- | --- |
| Checkpoint 1 (`create`) | **PASS**（`0.322 s`） | `sandbox_id=fsb-ad624b93-9fa1-4ad9-9f52-ef2cc931f3a7`，`envd_version=0.8.0`，`adapter` 返回 `201`（`229 ms`）。证实 `445177c` 的 `normalizeEndpoint` 已修复 `/init` 的无 scheme 503 问题。 |
| Checkpoint 2 (`commands.run`) | **FAIL** | 立即抛出 `SandboxUnreachableException: Service Unavailable`。`router.log` 连续记录两次 `503`（`21 ms`、`13 ms`）；`p11-server-proto` 日志显示 `router` 调用了 `GET /sandboxes/{id}`（200），但未调用 `GET /sandboxes/{id}/endpoints/49983`。 |

**根因定位**：`POST /v1/sandboxes` 直接返回 FastPath gRPC 的 `Running` 状态（`156 ms`），因此 `adapter` 跳过 `GET` 轮询并直接完成 `/init` 返回 `201`；而 `router.lookup()` 在 38 ms 后调用 `GET /v1/sandboxes/{id}`（读取 K8s `Sandbox` CR，非 FastPath gRPC），此时 `fast-sandbox-controller` 尚未将 `Ready=True` 写回 CR（`lastTransitionAt` 为下一秒 `17:14:13Z`），`router` 看到 `state != Running` 后直接返回 `503`。

### Run 2（等待 Native `GET` 收敛到 `Running` 后执行数据面）— 4 个检查点全通过

| 检查点 | 结果 | 耗时与实测输出 |
| --- | --- | --- |
| Checkpoint 1 (`create`) | **PASS** | `0.376 s`，`sandbox_id=fsb-1b879f15-c1c3-400b-bbf5-dec626cd27f3`，`envd_version=0.8.0`，`adapter` 返回 `201`（`312 ms`）。 |
| Native `GET` 收敛观测 | — | `create` 返回后立即以 100 ms 间隔轮询 `GET /v1/sandboxes/{id}`：第 1 次读到 `Pending`，第 8 次（`857.3 ms`）收敛为 `Running`。 |
| Checkpoint 2 (`commands.run`) | **PASS** | `0.111 s`：`id -un && pwd && echo e2b-kvm-445177c-ok` 返回 `exit_code=0`，stdout 为 `ubuntu\n/home/ubuntu\ne2b-kvm-445177c-ok\n`；非零退出检查 `exit 7` 触发 `CommandExitException`（`exit_code=7`，stdout `nonzero-out\n`）。 |
| Checkpoint 3 (私有目录文件读写) | **PASS** | `0.117 s`：写入 `/home/ubuntu/e2b-probe.txt`（58 字节 UTF-8）并读回一致；覆写较短内容（9 字节 `short-ok\n`）并读回一致；`stat` 为 `ubuntu:ubuntu 644 9`。 |
| Checkpoint 4 (`kill` & Native 清理) | **PASS** | `sbx.kill()` 返回 `True`（`0.055 s`）；Native `GET` 经 `Stopping` 后在 `1.581 s` 转为 `404` 且 `Sandbox` CR 消失；等待 3 秒（超过 `router` 2 秒缓存）后再次 `files.read` 触发 `FileNotFoundException: Not Found`（`router` 返回 `404`）。 |

## 4. 集群与 S3 恢复

- 测试沙箱、测试模板 `tpl-928779fc-3058-4c47-9004-5cdb5159cf78` 与独立 Pod `p11-server-proto` 均已删除。
- S3 `s3://sandbox-images/publish/` 删除本轮新增的 6 个对象，1 个被改写的共享索引 `publish/index/fd8a6c99c0d928f4a44aa4fc4fee9f3ff8df22c4bac4847d73a45221a723c526.json` 已按备份字节恢复并读回校验 SHA-256 一致，最终对象数恢复为 41。
- Fastlet 节点缓存中 `3a8125b62ce73499` 相关目录、临时容器镜像 `opensandbox/p11-server:48b0ead2a-rerun` 与宿主机临时工作目录均已清理；`rollback.json` 核对 `opensandbox-server` UID、Pod UID、`imageID`、`firecracker-egress-pool` 1/1 单 Fastlet UID、原有 2 个模板与 1 个沙箱 UID 均保持不变。

## 5. 证据索引

[versions.txt](./evidence/versions.txt) · [template_info.json](./evidence/template_info.json) · [sdk-checkpoints.jsonl](./evidence/sdk-checkpoints.jsonl) · [adapter.log](./evidence/adapter.log) · [router.log](./evidence/router.log) · [rollback.json](./evidence/rollback.json)
