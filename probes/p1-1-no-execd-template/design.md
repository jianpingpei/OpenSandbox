# P1-1 · Native API 如何创建 envd-only 模板

**建议 Gate 0 第 1 条采用 Option (a)**。调用方在创建模板时选用 `injectExecd: false`，提供镜像内的 envd 入口和实际检查 envd 的探针。原有租户目录、构建状态、制品索引和沙箱创建协议都可以复用。Option (b) 适用于运维者需要向租户分发既有制品的场景，但要另行定义登记、授权、索引和注销。字段名仍待维护者决定。本文核查的 OpenSandbox 基线为 `a46553cc19a321a0ab200569ff149d7c80050b3e`。原型验证见[本次实测报告](./report.md)。[#2839 第 1、7 条](https://github.com/opensandbox-group/OpenSandbox/issues/2839#gate-0-decisions)

## 现有模板从请求到沙箱

1. 例如，一个调用方要从含 envd 的 OCI 镜像构建模板。它向 `POST /v1/templates` 发送镜像、`format: native`、S3 发布位置、envd 启动 argv 和探针。基线请求模型启用 camelCase 与 `extra="forbid"`，没有选择 guest daemon 的字段。服务端生成 `tpl-<uuid>`，用当前租户的 namespace（未启用租户上下文时用配置 namespace）写入 `Pending` 目录记录，再以同名创建 `SandboxTemplate`。建 CR 失败会尝试删除刚创建的行。HTTP 201 表示构建已受理。[请求模型](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/api/schema.py#L1851) · [创建与补偿](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/templates/template_service.py#L270)
2. 基线 `_build_crd` 无条件把 `runtime.execd_image` 写为 `spec.execd`。该配置必填且最少一个字符。默认开启的 `runtime.execd_run_as_init` 还会在拷贝出的 CR 环境中设置 `EXECD_INIT=1`，同名值以服务端为准。关闭这个全局启动选项仅影响 execd 的运行方式。服务端分别投影 entrypoint、readiness、用户环境、机器规格和可选 MITM CA Secret 引用。[CR 投影](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/templates/template_service.py#L505) · [配置定义](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/config.py#L1349)
3. Builder 发布后，按 namespace 的 informer 使用 `(namespace, CR 名称)` 查目录行，回写 phase 和 manifestRef。独立创建的 CR 没有对应行时，事件处理直接返回。沙箱请求中的 `templateId` 只解析到该 namespace 的目录行；不存在或未达到 `Succeeded` 返回同样的 404。SQLite 的 `spec_json` 为 TEXT，PostgreSQL 为 JSONB，两者的单项查询都限定 `template_id` **和** `namespace`。[状态观察](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/templates/template_service.py#L189) · [SQLite](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/repositories/templates/sqlite.py#L66) · [PostgreSQL](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/repositories/templates/postgresql.py#L102)
4. 当调用方发送 `POST /v1/sandboxes`，例如 `{"templateId":"tpl-<uuid>","timeout":180}`，组合后端选择 Fast Sandbox。对 native，解析器返回模板 ID；builder 已按这个精确的 `spec.indexKey` 发布索引，所以不同模板即使共用一个源镜像也能选择各自的构建。兼容用的源镜像索引可能被后一次发布覆盖。对 OverlayBD，解析器要求已存的不可变引用匹配 `<publish>@sha256:<64 hex>`。FastPath 收到对应的 `image`、模板 entrypoint、pool 和到期时间；ResourceAware pool 另接收模板固化的 CPU/内存。已有 pool 查询有 informer 缓存与回退路径。[解析器](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/templates/template_service.py#L453) · [创建服务](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/fast_sandbox/service.py#L435) · [索引发布](https://github.com/opensandbox-group/fast-sandbox/blob/95150e5fba8226f22765526194b9f076cc779e9d/cmd/sandboxtemplate-builder/publish.go#L84)

## 两个方案的取舍

| 维度 | (a) 模板选择是否注入 execd | (b) 用 templateId 引用运维预建 CR |
| --- | --- | --- |
| 变更位置 | 新请求/响应属性、目录 JSON 与 CR 投影。FastPath 创建映射、CRD 类型、builder 对无 execd 入口的支持均可复用。 | 至少需要受控导入或新增查找路径。还要取得外部 CR 的 phase、制品引用、entrypoint 和机器规格。仅允许填写一个 CR 名称不能完成导入。 |
| OpenAPI | 在模板请求和资源添加可省略的布尔值，默认 true；false 时要求非空白的 readiness.probe，缺失返回 400。沙箱 create 请求不加字段。 | 即使保留 templateId 字符串形状，其可指对象、跨角色授权、错误和删除含义都发生变化。若采用登记 API，还要定义导入契约。 |
| DB、租户边界 | 复用两种数据库已有的 spec JSON。旧行缺键按 true 解释。原有 namespace 过滤、列表及同形 404 继续生效。 | 若登记到目录，要验证租户对 CR 的授权并绑定来源 namespace、CR 身份及实际制品。若即时查 CR，需要相同的归属控制和 404 语义。只有共享 namespace 的部署还需有明确的管理边界。 |
| indexKey 与版本 | 服务端创建每个模板自己的 ID、设置同值 indexKey，native resolve 使用它。OverlayBD 跟随该次构建的不可变 manifestRef。 | 对 native 要证明外部 builder 已发布该 indexKey，或保存并使用实际发布的可信 key。CR 名字、CR UID 和索引 key 是不同概念。仅补目录行或对已完成的 CR 事后改名无法补出索引。OverlayBD 则要验证发布位置和 digest，并约定重建是否产生新版本。 |
| 生命周期与状态 | 目录拥有定义、CR 驱动构建、watch 收敛，DELETE 按目录行删除同 namespace 的 CR 和行。 | 应定义运维持有/服务端接管两种归属中的一种。只借用 CR 时，原有 DELETE 会误删运维资源；还要决定 CR 删除、同名重建、状态变化和已运行沙箱各如何处理。 |
| 热路径上的 apiserver | 已成功模板的解析只有一次目录读取。无需逐次 GET 模板 CR。模板构建的 CREATE/LIST/WATCH 与既有 pool 读取仍存在。 | 简单的逐次 CR 查询每次创建沙箱多一次模板 GET，并引入访问失败或过期数据的处理。受控登记加 watch 可消除稳态额外 GET，但要维护目录映射、失效与同步。 |

```mermaid
sequenceDiagram
    actor Ops as 模板运维者
    actor C as Native 客户端
    participant S as Lifecycle Server
    participant D as 租户模板目录
    participant K as Kubernetes API
    participant B as Builder
    participant F as FastPath
    alt a · 新建服务端管理的模板
        C->>S: POST /v1/templates (injectExecd=false, probe)
        S->>D: 创建 Pending 行并生成 templateId
        S->>K: 创建 CR，indexKey=templateId
        S-->>C: 201 + templateId
        K-->>B: 启动构建
        B-->>K: 发布制品并报告状态
        K-->>S: watch 更新
        S->>D: 记录 Succeeded、manifestRef
    else b · 受控登记（设计备选）
        Ops->>K: 预建模板并完成发布
        Ops->>S: 请求将既有 CR 登记给指定租户
        S->>K: 核实 CR 身份、状态和制品索引
        S->>D: 保存归属、实际制品标识和管理权
    end
    C->>S: POST /v1/sandboxes (templateId, timeout)
    S->>D: 限定 namespace 解析已成功的模板
    S->>F: 按解析出的制品和 pool 创建沙箱
    C->>S: GET /v1/sandboxes/{id}/endpoints/49983
    S-->>C: 返回网关路由
```

## execd 假设的核查结果

对上述基线执行 `git grep -n execd origin/main -- server/`，命中 736 行（`server/opensandbox_server/` 下 303 行，含配置、注释和示例）。另查大写端口常量、44772、模板路由及 FastPath 创建映射，逐项核对哪些路径会在这个请求上执行。

| 路径 | 对 envd-only 模板的含义 |
| --- | --- |
| 模板 schema、API 说明和模板 service | 当前实际阻塞是建 CR 时的 execd 镜像与启动环境注入。原型让 `injectExecd=false` 同时跳过两处自动注入，保留用户传入的 env。这个字段不清理用户镜像自带的 execd 或用户显式填写的同名环境变量；验收使用真正的 envd-only 镜像。 |
| Builder 的 readiness | 指定 `cmd://` 可直接检查 guest 内 envd 的 HTTP 健康端点。当前固定版本的 guest init 在没有显式 probe 时先检查 guest 内是否有可执行的 execd；没有则走 warmup 和可选镜像 HEALTHCHECK。要求显式 probe 的理由是确保模板确实探测到业务就绪，单靠 sleep 不能证明 envd 可用。[guest init](https://github.com/opensandbox-group/fast-sandbox/blob/95150e5fba8226f22765526194b9f076cc779e9d/cmd/sandboxtemplate-builder/convert.go#L423) |
| 沙箱创建、生命周期、扩展 | 请求模型已拒绝 templateId 与 image、snapshotId、entrypoint、env、资源、卷、platform、credentialProxy、启用的 secureAccess 及有 hooks 的 lifecycle 共用，并要求 timeout。无 hooks 的 idlePolicy 由控制面单独校验。FastPath 映射再次拦截不支持的扩展和 hooks；请求通过 FastPath 提交，进度来自平台状态。这里没有 execd 的 HTTP 就绪检查。[schema](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/api/schema.py#L1218) · [FastPath 映射](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/fast_sandbox/create_mapping.py#L194) |
| Endpoint、代理、诊断 | Fast Sandbox 的端口路由由 namespace、沙箱 ID 和用户请求的端口构造。header 路由返回 `OpenSandbox-Ingress-To`，拿到地址本身不能证明 guest 在监听。默认 execd 端口 44772 有专门的 proxy/auth 条件；本原型走 49983，由 envd 验证自己的 token。FastPath 的 lifecycle events 可独立读取；Sandbox 日志接口在该后端原本就返回 501。execd 的 command/files、客户端默认 execd ping、OSEP-0018 的 execd subreaper/launcher 加固均不能作为该模板的能力承诺。[Endpoint](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/fast_sandbox/endpoint.py#L37) · [代理限制](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/api/proxy.py#L413) · [诊断](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/fast_sandbox/service.py#L792) |
| 其他后端与基础库 | Docker、BatchSandbox、AgentSandbox、Windows profile 的引导、签名 token 注入、init container、端口解析、诊断和 egress 启动各有 execd 假设。组合后端看到 templateId 会选择 Fast Sandbox，这些代码不参与这条链路。FastPath 文件对 execd 的其余命中是组件例子或状态/日志注释；共享 egress 的 action binding 由 pool 数据面处理。[后端选择](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/server/opensandbox_server/services/composite_service.py#L74) · [共享 egress 实测](https://github.com/jianpingpei/OpenSandbox/tree/probe/issue-2840-envd-egress/probes/issue-2840-envd-egress) |

## envd 交付方式

| 交付方式 | 适用阶段、成本与验收 |
| --- | --- |
| 预烘焙业务镜像 | **Gate 1a 基线。** P0-1 的 Dockerfile 将上游 envd 0.8.0 放入镜像；二进制 SHA-256 为 `101e86ad3841eb289c4332c58f8d756b6f3bd0e166a98554cb687b7290bf7347`。用固定的源镜像 digest 构建 golden image，记录模板制品身份并检查运行时版本。每个业务镜像要携带 envd、运行依赖和探针工具；升级后需重建。[复现材料](https://github.com/jianpingpei/OpenSandbox/blob/probe/issue-2840-envd-egress/probes/issue-2840-envd-egress/Dockerfile) |
| Builder 注入 payload | **长期方案。** 由 fast-sandbox 确定可选的 envd payload 来源、固定 digest、rootfs 落点、启动和 readiness 契约，并在产物中保留来源用于验证。业务镜像可共用同一受控版本。需要 upper-layer API 至 CRD、builder 和镜像发布的协作。R2 要求固定任何实际注入的 payload digest，并以操作级实测验收；R2 本身不要求现在就实现这条路。[OSEP-0027 R2](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/oseps/0027-optional-e2b-compatibility.md#requirements) |
| Kubernetes InitContainer | 针对未来的普通 Pod 后端，可用共享卷给业务容器交付 payload。Fast Sandbox 的 guest rootfs 与 Fastlet Pod 的卷边界不同；给宿主 Pod 增加 InitContainer 并不能把文件交付到已构建的 guest。首期只验证 Fast Sandbox 的 Linux/amd64 profile。 |

envd 本身以 root 运行，`/run/e2b` 需可写。业务进程可使用镜像内实际存在的 `user`，由私有 `/init` 指定默认用户和工作目录；envd 0.8.0 缺省用户会回退到 root。上游 socat 转发使用固定链路本地地址，与 Fast Sandbox guest 网关约定不同；本路径使用已解析的 ingress 端口。正式 shim 的准入应在成功初始化后才放行。原型经 Native 网关执行的探针不覆盖 shim 的对外准入或整套 E2B SDK 验收。[Q4 实测](https://github.com/opensandbox-group/OpenSandbox/issues/2840#issuecomment-6971021092) · [P0-2 用户、环境与初始化](https://github.com/opensandbox-group/OpenSandbox/issues/2839#issuecomment-7184068900) · P1-2 路由与传输 · [P1-3 单节点恢复](https://github.com/jianpingpei/OpenSandbox/blob/9d6b08d1b82517e59e53675eae70d48d0eeb8638/probes/issue-2840-envd-egress/p1-3-pause-resume/report.md)

## MITM CA 的责任与兼容条件

| 时点与负责人 | 行为、收益与限制 |
| --- | --- |
| 构建期，平台与 builder | 配置 `kubernetes.template_mitm_ca_secret` 时，server 把租户 namespace 内的 Secret 引用和证书 key 写入 `spec.egressMitmCertificate`。正常 execd 构建中，builder 提取公开证书、记录证书指纹，guest bootstrap 负责将其纳入信任链。原型保留该投影。**当前基线固定的 builder 在有此引用且无 execd 时明确拒绝构建。** 较早 P0-1 验证环境的 CRD 则没有该字段。CR 字段存在、manifest 指纹、guest 实际 TLS 成功是三项独立证据。正式支持带全局模板 CA 引用的部署，还需约定 envd 的运行期交付策略，或新增 builder 原生无 execd 信任安装。[版本 pin](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/manifests/third-party/fast-sandbox.commit) · [builder 校验](https://github.com/opensandbox-group/fast-sandbox/blob/95150e5fba8226f22765526194b9f076cc779e9d/cmd/sandboxtemplate-builder/mitm.go#L81) |
| 运行期，shim 初始化器与 envd | 在启用 MITM 的运行时 profile 下，由可信初始化器向每个实例提交公开 PEM `caBundle`，并在完整 `envVars` 中给 `SSL_CERT_FILE`、`REQUESTS_CA_BUNDLE`、`NODE_EXTRA_CA_CERTS` 设置系统 bundle 路径 `/etc/ssl/certs/ca-certificates.crt`；显式用户配置可覆盖默认值。P0-1 中，curl、Python urllib/requests、Node HTTPS 完成 TLS 验证；更换不匹配的 CA 后 curl 失败，换回后恢复。P0-2 记录 envd 同步更新系统 bundle，另行写入 `/usr/local/share/ca-certificates/e2b-ca.crt`；同一 token 可更新 CA，传入 envVars 时用户变量整组被替换，Process/Start 可覆盖同名值。[P0-1 TLS 对照](https://github.com/jianpingpei/OpenSandbox/tree/probe/issue-2840-envd-egress/probes/issue-2840-envd-egress) · [P0-2 初始化契约](https://github.com/opensandbox-group/OpenSandbox/issues/2839#issuecomment-7184068900) |
| 模板作者，固定环境 | 模板 `env` 作为构建输入，经 CR 的 `envs` 写入 guest 环境。固定路径能供 entrypoint 和继承环境的程序使用，便于同一镜像重复部署。设置路径不会安装证书，也不能按实例选择租户变量或更新已构建的环境。需要对 envd 创建的子进程明确交付变量时，使用前述已验证的 `/init` 契约。 |
| 自动轮换与其他信任库 | envd 没有监听集群 Secret 的 watcher；换证需要编排层显式使用同一 token、当前 CA 和完整环境重新初始化，或重建模板/实例。全状态恢复会保留进程状态，重复初始化还需遵守 timestamp 规则。NSS 数据库和独立 JDK cacerts 需要专门导入和验证。已有证据覆盖表中系统/Python/Node 客户端，尚未验证 NSS/JDK。[P0-2](https://github.com/opensandbox-group/OpenSandbox/issues/2839#issuecomment-7184068900) · [P0-1](https://github.com/jianpingpei/OpenSandbox/tree/probe/issue-2840-envd-egress/probes/issue-2840-envd-egress) |

## 上游正式落地

| 顺序 | 所需改动与验证 |
| --- | --- |
| 1. 维护者决策与 docs | 在 #2839 第 1 条确认 (a)、字段名和 CA 配置兼容条件。在 `docs/architecture/fast-sandbox/templates.md` 修订「全部模板都具备 execd」的描述，在用户指南给一份含镜像、entrypoint、显式 probe、publish、可用端口和 execd 能力限制的例子。先写 docs，再改契约与实现。[架构页](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/docs/architecture/fast-sandbox/templates.md) |
| 2. specs | 在 `specs/sandbox-lifecycle.yml` 的 CreateFsbTemplateRequest/FsbTemplate 添加可选 boolean、默认值、条件校验和 400 示例；模板 create/get/list 使用统一 wire 拼写。原有 templateId 的沙箱创建契约继续适用。[OpenAPI](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/specs/sandbox-lifecycle.yml#L3209) |
| 3. server | 与 OpenAPI 对齐请求/响应、旧行默认、投影和相关说明；补默认模式、非空 probe 正例与拒绝路径的回归。无须增加全局 daemon 开关、数据库迁移或新的 FastPath RPC。以本次 KVM 路径作为平台回归，并对需要 CA bake 的 profile 单独验收。 |
| 4. SDK 与 CLI | Python、JavaScript、Kotlin、C#、Go 均有模板模型。按各语言已有生成/手写边界同步创建、回显与序列化，验证显式 false 能送达 server，缺省请求仍保持兼容。CLI 的 `osb template create --file` 会按 Python SDK 模型拒绝未知键，必须随模型升级；若公开命令行开关，补 help、文件模式互斥与参数转发测试。原型范围仅使用 Native HTTP，生成客户端尚待正式契约确认。[SDK 规则](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/sdks/AGENTS.md) · [CLI 文件输入校验](https://github.com/opensandbox-group/OpenSandbox/blob/a46553cc19a321a0ab200569ff149d7c80050b3e/cli/src/opensandbox_cli/commands/template.py#L158) |

OSEP-0027 已约定 envd-only 的首期边界。建议用现有 #2839 记录本选项决议，以一个关联实现 Issue 或 PR 交付原生模板变更。外部模板导入的归属协议、跨项目的 builder payload 注入或 CA 交付契约分别涉及新的运维接口，适合有具体需求时另开设计讨论。
