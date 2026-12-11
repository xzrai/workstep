# WorkStep documentation

- [项目概览](overview.md) *(简体中文)* — 定位、子应用架构、核心概念、快速开始与文档导航，新开发者的入口。
- [Architecture](architecture.md) *(简体中文)* — components, storage, engine boundary, and event flow.
- [Multi-engine architecture](multi-engine-architecture.md) *(简体中文)* — engine base classes, auto-discovery, ACP/AG-UI event boundary, capability declarations, and the engine list.
- [Workflow engine execution](workflow-engine-execution.md) *(简体中文)* — task creation, DAG scheduling, stage prompts, reviews, artifact routing, reruns, coordinator actions, and recovery.
- [工作流真实引擎验收](workflow-live-acceptance.md) *(简体中文)* — 可重复执行的真实 HTTP／WebSocket／模型场景、上下文校验与覆盖边界。
- [圆桌真实 Codex 验收](roundtable-live-acceptance.md)
- [Engine runtime management](engine-runtime-management.md) *(简体中文)* — version selection, measured package downloads, and rollback.
- 自定义引擎： [CLI 接入流程](../apps/daemon/data/skills/workstep-cli/references/custom-engine.md)、[接口契约](../apps/daemon/data/skills/workstep-cli/references/custom-engine-contract.md)、[测试规范](../apps/daemon/data/skills/workstep-cli/references/custom-engine-testing.md)。
- [桌面沙箱模式](desktop-sandbox.md) *(简体中文)* — Podman 下载、独立 Home、项目挂载、配置导入、模式切换与清理。
- [容器 Home 与运行时持久化](container-runtime.md) *(简体中文)* — 整体 Home 挂载、基础运行时初始化、引擎持久化与旧挂载迁移。
- [Development](development.md) — setup, test commands, module boundaries, Git management, onboarding, and pull-request checks.
- [动态皮肤开发规范](skins.md) *(简体中文)* — 包格式、全站样式部位、PC/手机布局、事件边界与聊天制作。
- [决策模型与代理](decision-models.md) *(简体中文)* — 可选模型下载、宿主目录、代理地址、共用密钥与性能边界。
- [决策模型固定评测标准](decision-model-evaluation.md) *(简体中文)* — 166条固定UI指令、初筛与串联轨道、统一入口及不可混用的评分口径。
- [记忆系统 LoCoMo 完整版评测（2026-11-16）](memory-locomo-evaluation-2026-11-16.md) *(简体中文)* — 10 组、5,882 条消息、1,540 题的准确率、用量、性能与版本边界。
- [Code map](code-map.md) *(简体中文)* — find feature owners, API and service boundaries, tests, and change workflow.
- [Gateway 开发与部署](gateway-development.md) *(简体中文)* — Gateway 分层、账号、授权、接口及部署入口；未完成验收仍以平台计划为准。
- [Gateway 运维](gateway-operations.md) *(简体中文)* — 域名、TLS、备份恢复和客户端发布。
- [第三方登录接入](gateway-third-party-login-integration.md) *(简体中文)* — 回调白名单、code 与登录流水号兑换用户信息，含可复制示例。
- [企业微信与钉钉渠道机器人](channel-bots.md) *(简体中文)* — 平台凭证、长连接配置、任务群绑定与路由限制。
- [Project skill center](skill-center.md) — discovery, project selection, mirroring, API, and engine isolation.
- [GitHub settings](github-settings.md) — repository features, rulesets, security, Pages, and analytics.
- [Release checklist](releasing.md) — unsigned desktop packaging, SBOM, checksums, approval, and clean-machine validation.
- [Plan index](../plans/README.md) — remaining proposals, evolving behavior boundaries, and pending acceptance.
- [统一设计规范](../DESIGN.md) — 工作台、官网与平台后台的视觉规格、组件选型、响应式及界面验收唯一入口。
- [工作台组件展台](ui.html) — 本地浏览器可直接打开的桌面／手机交互示例；规范以 `DESIGN.md` 为准。
- [后台页面模板](ui.html#admin) — 桌面分组侧栏、移动端菜单抽屉，以及供应商列表的多条件查询、状态筛选、排序和行操作。

Repository-agent instructions start at the root [`AGENTS.md`](../AGENTS.md), which indexes the scoped rules for [daemon](../apps/daemon/AGENTS.md), [Web](../apps/web/AGENTS.md), [desktop](../apps/desktop/AGENTS.md), and [landing/manual](../apps/landing/AGENTS.md). Read the rules for every application touched; merge and release work must also read the landing/manual rules. Detailed architecture and engine contracts live in the corresponding documents above.

- [渠道消息协议与接入开发](channel-message-protocol.md)：统一适配器、能力声明和图片/文件收发。

- [用户操作手册维护](../apps/landing/README.md#用户操作手册) — 官网功能指引、SDK 入门、截图与发布前同步要求。
- [固定手册演示环境](manual-demo.md) — 独立配置、模拟项目与 `8777` 端口的启动和复用。

- [项目数据存储位置与迁移](project-storage.md)

- [流程钩子：统一地址、设备身份和网关转发](workflow-hooks.md)

- [通知钩子](notification-hooks.md)：流程事件、平台投递、预览与重试。

- [自定义草稿共享工作区](customization-workspace.md)：技能、引擎、皮肤制作目录与普通会话复用。

- [通话麦克风生命周期](call-microphone-lifecycle.md)：数字人通话的静默超时、收音开关与清理路径。

- [移动客户端接口与断线联调](mobile-client-api.md)：会话建立、授权兑换与断线恢复的接口约定。
