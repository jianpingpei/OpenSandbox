# P1-1 · Native envd-only 模板原型验证

**建议 Gate 0 第 1 条选择 Option (a)。本地原型已在真实 KVM 上走通 Native API，从创建模板到命令、文件和清理的闭环通过。** Option (a) 复用 server 已有的租户目录、模板状态 watch 和制品解析。Option (b) 还需给预建 CR 定义租户可见性、已发布索引的绑定，以及删除责任。[设计对照与时序图](./design.md)

## 本地原型

| 项目 | 实际记录 |
| --- | --- |
| 基线 | `origin/main`，`a46553cc19a321a0ab200569ff149d7c80050b3e` |
| 分支与提交 | `proto/p1-1-no-execd-template`，`48b0ead2a0d2648ba22c877383e95a00c0b3648a`，仅保存在本机 |
| 独立 worktree | 主仓库同级目录 `OpenSandbox-p1-1-no-execd-template`，提交后工作树干净 |
| 生产改动 | `server/opensandbox_server/api/schema.py` +6/−2；`server/opensandbox_server/services/templates/template_service.py` +17/−5 |
| 测试改动 | `server/tests/test_templates.py` +30；合计 3 个文件、+53/−7 |
| 原工作区 | 保留原分支和已有修改；本次报告与证据位于 Git 已忽略的本地任务目录 |

`injectExecd` 缺省为 true；旧目录行缺少此键时，CR 投影和响应也按 true 处理。显式传 false 时，server 在写目录和创建 CR 前校验非空白 `readiness.probe`。校验通过后持久化该布尔值，使用调用方的环境变量，略过服务端的 `spec.execd` 及 `EXECD_INIT=1` 注入。模板的入口、readiness、indexKey 和已配置的 CA Secret 引用继续按原规则投影。原型的 API 变更限于 server，正式 OpenAPI、docs、SDK 和 CLI 的同步点列在设计文档中。

## 验证结果

| 检查 | 结果 |
| --- | --- |
| Linux Ruff 与全量 pytest | 临时 Linux 容器使用同一提交、仓库测试依赖和锁定的 Python 依赖，Ruff 通过，pytest 为 3259 passed、34 skipped、13 warnings，退出 0，62.11 秒 |
| 提交前 OCR | 显式纳入默认排除的测试路径后复审，覆盖全部 3 个变更文件，退出 0，0 条意见 |

[Linux 验证环境与结果](./evidence/verification.md)

## 真机 KVM Native API 实测

2026-11-30 在 Linux/amd64 KVM 上，从本地提交的 `server/` 归档按仓库 Dockerfile 构建临时镜像并加载到 Kind。镜像内两个生产文件的 SHA-256 与构建输入一致。使用原服务的挂载配置，默认 pool 为 `firecracker-egress-pool`，容量固定 1/1。测试复用了 P0-1 的 envd-only 源镜像，实取二进制 SHA-256 与 P0-1 相同。Firecracker 为 1.16.1，builder 内核文件含版本串 6.18.36+。[版本及文件哈希](./evidence/versions.txt)

| 操作 | 观测结果 | 耗时 |
| --- | --- | --- |
| POST 模板，关闭 execd 且省略探针 | 400，`SANDBOX::INVALID_PARAMETER` | 117.2 ms |
| POST 模板，设置 envd 入口和健康探针 | 201 Pending。实际 CR 无 `spec.execd`、无 `EXECD_INIT`，`indexKey` 与 API 返回的模板 ID 相同，保留入口和 probe | 请求 43.7 ms，从提交到观测到 Succeeded 共 62.806 s |
| POST 沙箱，仅传 templateId、timeout 和本轮 metadata | 202 Pending，轮询同一 ID 得到 Running | 请求 82.2 ms，从提交到观测到 Running 共 40.434 s |
| GET 49983 endpoint，经返回的签名头访问 ingress | endpoint 200；首次私有 POST /init 即返回 204，`X-Envd-Version: 0.8.0` | 20.1 ms / 53.4 ms |
| 用错误 token 访问 /metrics | 401 | 16.2 ms |
| 用正确 token 调用 Connect Process/Start | 200；解析到 stdout `p11-native-ok`、退出状态 0 和 Connect 结束帧 | 66.4 ms |
| /files multipart 上传与下载 | 200 / 200；16 字节逐字节一致 | 25.0 ms / 34.7 ms |
| DELETE 沙箱、模板 | 各返回 204，随后 Native GET 均为 404，集群内两种对应 CR 均消失 | 189.7 ms / 62.6 ms |

完整记录含请求体、回包、每次轮询、客户端耗时和 Connect 帧；地址、路由签名、token、内部仓库和自由文本诊断已脱敏。首次部署时探针的 HTTP 辅助函数与 Python 模块重名，在发送请求前失败，外层清理恢复了原部署。修正探针后重新部署同一原型镜像，完成上表中的实测。503 短退避分支已在探针实现，本次初始化首次即成功。[逐请求记录](./evidence/native-http.jsonl) · [实机 SandboxTemplate CR](./evidence/live-template-cr.json) · [可运行探针](./evidence/native_probe.py)

**MITM CA。** 实测配置未设置 `template_mitm_ca_secret`，集群所装 CRD 也没有 `egressMitmCertificate` 属性，实际 CR 相应无该字段。开启时保留 Secret 引用的行为由模板单测覆盖。当前主干所固定的 builder 对配置 CA 且无 execd 的构建有显式限制，详见设计文档。本次通过的是 Gate 0 第 1 条所需的 Native API 路径；完整 Gate 1a 还需要未修改的 E2B SDK 经 shim 做验收。

## 集群与制品恢复

原 server 镜像 `server:metadata-e2e-f44561a` 已恢复且 **Ready 1/1**。部署前后运行的 imageID、deployment UID 和 spec、ConfigMap 数据、实际挂载配置字节、SQLite 逻辑内容均一致。原有 1 个沙箱和 2 个模板的 UID 均保留，唯一 Ready Fastlet 的 UID 相同。已移除原型 ReplicaSet、临时镜像标签、此次模板独占的节点缓存，以及远端临时工作目录。[回滚核对](./evidence/rollback.json)

原生 builder 除模板专属索引外，还会改写同一源镜像的共享索引。删除 API 资源后，对象存储仍保留该索引和本轮制品。按原模板 status 和 Fastlet 源镜像缓存交叉验证旧 manifest，并在存储中排除 checkpoint、确认旧 golden manifest 唯一，再使用 ETag 条件写将共享索引指回原 manifest。删除了测试模板的专属索引和 5 个专属构建对象，并读回核验。共享索引的 `updatedAt` 为恢复时间；存储未启用版本控制，原索引的时间戳未保留。[制品恢复证据](./evidence/artifact-cleanup.json)




## 重放真机验证

1. 从上表所列原型提交取干净的 server 构建上下文。在已获授权的 KVM 环境中使用仓库 `server/Dockerfile` 构建唯一标签，再用 `kind load docker-image <prototype-image> --name fsb` 加载。源镜像可复用 P0-1 的 envd-only 镜像。使用 Fastlet 已配置的发布根；复用源镜像引用时，先备份其共享索引，或为相同镜像内容分配独立测试引用。
2. 部署前确认原服务 Ready、目标 namespace 和默认 FastPath pool 正确，pool 的最小/最大容量都是 1 且只有一个就绪 Fastlet。记录 deployment UID、目标容器名、精确镜像引用、运行中 imageID、原始 pod template 及挂载配置的指纹。原始值仅在本次会话中用于回滚，报告仅保留脱敏指纹。
3. 仅替换目标 server 容器的镜像。等待 rollout 完成，再确认 Ready、实际运行的 imageID，以及 pod 使用的配置是否与快照一致。给探针设置 `P11_API_URL`、`P11_API_KEY`、`P11_IMAGE`、`P11_PUBLISH` 和反映实际 CA 配置的 `P11_EXPECT_CA`。使用 ingress 端口转发时另设 `P11_INGRESS_URL`。参数不能指向其他集群。
4. 在能访问该集群并能执行 kubectl 的客户端运行 `python native_probe.py > native-http.jsonl`。探针按实测 HTTP 状态记录请求，并检查 CR、等待模板 Succeeded 和沙箱 Running、检查签名路由、执行私有初始化和错误 token 测试、解析命令输出并比较上传下载字节。
5. 在部署操作外层设置 finally/trap，即使探针失败也执行清理和回滚。按返回 ID 定向 DELETE 并轮询到 API 404 与 CR 消失。如果请求受理后连接提前断开，使用本轮的唯一 metadata 标签核对遗留对象。仅回收本次创建的资源。确认目标 deployment 仍是本次原型后恢复原镜像，等待 Ready，逐项比较原模板、挂载配置指纹、imageID、单 Fastlet 和资源清单。若有人并发修改 deployment，先核对变化，避免覆盖他人配置。



## KVM 补测结果

**Gate 0 第 1 条的 Native 路径通过。未修改的 E2B SDK 经当前 fork shim 的 Gate 1a 验收停在创建阶段。** 本轮将原型 server 放入独立 Pod，复用原服务账号和挂载配置。adapter 和 router 均从 fork 提交 `345b536ae06232212aad59510edce42b0267377d` 构建并启动。客户端为 Linux Python 3.12 容器内的 PyPI `e2b==2.62.1`，使用 SDK 自带的 HTTP/1.1、API URL 和 sandbox URL 配置。

| 检查项 | 实测 |
| --- | --- |
| A · readiness 反例 | 省略 readiness、只传 warmupSeconds、probe 全为空格，均返回 400。响应为顶层 `code: SANDBOX::INVALID_PARAMETER`。逐次比较请求前后模板 CR 的 UID 集合，三次均一致。 |
| B · 模板构建 | POST 201，随后用 67.210 秒观测到 Succeeded。模板索引等于 API 模板 ID，入口和探针一致，无 execd 字段及注入标记。builder 日志中含 execd 的行数为 0，探针未匹配到明确的 guest-ready 日志行。 |
| C1 · Pool 和沙箱 | Pool 的 InfraReady、RegistryReady、RuntimeReady、CapacityAvailable 均为 True，infraComponents 只有 egress。沙箱的 ResourceResolved、Ready 均为 True。SDK 冷启动尝试后，同一模板的两次 Native 创建分别于 POST 返回后 12.327 秒、1.045 秒观测到 Running。 |
| C2 / C4 · 路由和初始化 | 49983 和 44772 查询路由均返回 200，路由头名只有 OpenSandbox-Ingress-To。实际请求 49983 的 /health 返回 204，/init 返回 204 和 X-Envd-Version 0.8.0。44772 的 /health 返回 503。部署配置未显式配置 execd 签名密钥文件。 |
| C3 · guest 现场 | 通过 envd Connect 在 guest 内枚举进程、读取 envd 自身的环境，并检查 IPv4 和 IPv6 TCP 监听表。envd 进程 1 个、execd 进程 0 个，EXECD_INIT 不存在。49983 有监听，44772 无监听。检查进程退出 0，Connect 有正常结束帧。 |
| C5 · 续期和销毁 | renew-expiration 返回 200，重新 GET 的 expiresAt 与请求的 UTC 时间一致。Native 沙箱和模板 DELETE 返回 204，随后 GET 为 404，CR 清单恢复。 |
| D · 可选项 | 默认注入已有单测；暂停恢复已有 P1-3 独立实测。本轮未在该模板重跑这两项，也未启用 MITM CA 或 execd 签名。 |

首轮对照探针预期 /health 返回 200，收到 204 时提前停止并删除了沙箱。按接口成功码接受 2xx 后，在新沙箱完成 C2–C5。[实测 CR](./evidence/followup-template-cr.json) · [guest 检查代码](./evidence/guest_execd_check.py) · [逐项观测](./evidence/kvm-followup.jsonl)

### SDK 经 shim 的两次创建

| 场景 | SDK 观测 | adapter 观测 |
| --- | --- | --- |
| 新构建模板首次启动 | Sandbox.create 在 30.248 秒抛出 ServiceBusyException，HTTP 503 | 30,170 ms，sandbox_readiness_failed。adapter 的默认 readiness 等待为 30 秒。 |
| 同一模板已成功启动过 | Sandbox.create 在 0.335 秒抛出同一异常，HTTP 503 | 275 ms，envd_init_failed。已经过 Running 和 endpoint 查询，失败于私有初始化。 |

热启动暴露了地址契约差异。本轮 Native 返回不带 scheme 的网关地址。fork 的 native client 原样传递 endpoint，initializer 在发出 /init 前要求绝对 HTTP(S) URL。只延长冷启动等待时间仍会遇到这个错误。两次失败分配的沙箱都由 adapter 回收，之后用 Native GET 分别读回 404。SDK 没有取得沙箱对象，命令、文件、router 数据流和 SDK kill 均未执行。上轮 Native 命令和文件链路已独立通过。[fork 的创建顺序](https://github.com/hpliStartAgain/OpenSandbox/blob/345b536ae06232212aad59510edce42b0267377d/components/e2b-shim/pkg/adapter/adapter.go) · [endpoint 传递](https://github.com/hpliStartAgain/OpenSandbox/blob/345b536ae06232212aad59510edce42b0267377d/components/e2b-shim/pkg/native/client.go) · [初始化地址校验](https://github.com/hpliStartAgain/OpenSandbox/blob/345b536ae06232212aad59510edce42b0267377d/components/e2b-shim/pkg/envdinit/initializer.go)

原 Deployment 的 UID、spec、原 Pod UID 和运行镜像 ID 均一致，Ready 1/1。挂载配置和 ConfigMap 一致，原 3 个资源 UID、原唯一 Ready Fastlet UID 和 Pool spec 均一致。实验前备份了共享索引的原始字节，清理后核对字节及发布前缀下全部对象的键和 ETag。已移除测试模板的专属索引、5 个制品对象、专属节点缓存、原型 Pod、临时镜像标签和远端实验临时目录。
