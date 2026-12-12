# WorkStep LLM 引擎开发指南

本文说明如何为 WorkStep 新增或维护 LLM 执行引擎。适用于本地 CLI、ACP Agent、OpenAI-compatible API、Anthropic API、Agent SDK 或其他可流式输出的 Agent Runtime。

从 Agent 规则迁入的[多引擎支持约束](#多引擎支持)集中说明能力声明、会话分叉、stdout 分块读取、Pydantic AI Harness 及 ACP / AG-UI 事件边界；修改这些路径前须阅读。

相关代码：

- 自定义函数基类：`apps/daemon/engines/core/base.py`（`BaseLLMEngine`）
- ACP 协议基类：`apps/daemon/engines/core/acp_base.py`（`AcpEngineBase`）
- 统一事件：`apps/daemon/engines/core/events.py`
- 交互与计划：`apps/daemon/engines/core/interactions.py`、`apps/daemon/engines/core/plans.py`
- 配置模板：`apps/daemon/engines/core/schema.py`
- 引擎注册：`apps/daemon/engines/core/registry.py`
- 账号目录：`apps/daemon/engines/core/provider_accounts.py`
- 对外事件翻译：`apps/daemon/engines/core/agui.py`（AG-UI）
- 参考实现：`apps/daemon/engines/hermes.py`（单文件 ACP 原生）、`apps/daemon/engines/grok_build.py`（单文件 ACP）、`apps/daemon/engines/codex/cli.py`（目录包 CLI）、`apps/daemon/engines/claude/sdk.py`（目录包 SDK）、`apps/daemon/engines/pydantic_ai/engine.py`（目录包进程内 Agent）
- 工作流消费端：`apps/daemon/services/task_runner.py`
- 引擎管理 API：`apps/daemon/api/engine.py`
- 前端引擎元数据：`apps/web/src/engineMeta.ts`

安装包元数据、真实下载进度和回退约束见 [引擎版本管理](engine-runtime-management.md)。新增可管理引擎时声明 `RUNTIME_PACKAGE`，复用统一服务及前端组件。

## 0. 基类层次（先读）

### 会话传输复用

`supports_process_reuse` 声明原生连接能否在一轮结束后继续接收下一轮。它不等同于 `supports_resume`：一次性 `codex exec resume` 能恢复历史，但已退出的进程不能复用。会话状态及消费者必须按 `(engine, cwd, native session ID)` 独立绑定；同会话拒绝重叠执行，不同会话独立并发。除下述 Codex SDK 多路复用外，其他持久传输仍独占客户端。任务的每个任务／步骤分别保存原生 ID，不能按模型或工作流模板把会话混用。

`engines/core/session_pool.py` 提供共享缓存和 `ManagedConnection` 常驻所有者协程。默认成功完整收流后空闲 600 秒、每个引擎最多缓存 8 个空闲客户端；正在执行、等待审批不计空闲。启动参数、供应商、认证、权限、连接器、技能或来源身份变化时重建；取消、错误、提前关闭不得返回可用缓存。新请求必须绑定自己的回调和队列，空闲客户端不得保留上一轮的审批授权。进程树回收走 `core/process_cleanup.py`，daemon 在消息生产者／任务停止后关闭全部池。

Codex SDK 的 `codex_sdk_clients.py` 将普通会话在同项目目录及兼容启动指纹内共享 app-server，每个共享进程最多承载 5 个活动会话，第 6 个另开进程；审批／提问等待仍占活动名额。每会话保留独立 `AsyncThread`、轮次消费者、审批和授权缓存；空闲槽可释放给新会话，被淘汰的会话稍后通过原生 ID 恢复。默认最多保留 8 个普通空闲会话槽（受保护主会话另计），普通空闲槽在 600 秒（10 分钟）后卸载。普通共享池使用后最多保留 1 个完全空闲的 app-server，其最后一个已加载会话槽不因空闲超时退出；数字中枢主会话另用独占常驻进程，不占普通池的空闲进程名额（两侧都空闲时可各保留一个）。不预启动，也不在异常后自动拉起。出现新的完全空闲进程时，优先回收最久未归还成功轮次的旧进程及其子进程。显式关闭会话、错误、停止及 daemon 退出仍执行回收；测试可通过 keep_warm=False 验证普通 TTL 策略。活动槽（含等待审批）所在的进程不参与淘汰。回收期间重新打开同一会话时，等待旧进程退出后按原生会话 ID 恢复。供应商、来源身份、凭据、权限或其他启动指纹不兼容时不共享；普通停止和错误只中断、卸载本会话，整个进程崩溃会影响同进程活动会话，其历史仍可按原生 ID 恢复。`codex_sdk_approvals.py` 按原生 thread ID 路由服务器请求，异步完成后写回对应 RPC ID；等待用户不能阻塞 SDK 唯一 stdout 读取线程。取消旧轮次后的迟到审批不得进入新轮次；无法路由的请求默认拒绝。辅助工具子进程仍可能按会话独立创建。验收入口为 `tests/test_codex_sdk_multiplex.py`、`tests/test_codex_sdk_transport_lifecycle.py`。

Codex SDK 读取线程报告传输失败时，池立即撤销该进程所有会话租约及待回答请求，不能依赖上层继续消费事件才发现断连。助手和任务的审批等待通过 `services/intervention.py::wait_for_interaction_response` 同时观察引擎侧请求结束，记录取消终态并移除待办；迟到确认返回失效，恢复会话产生新的审批 ID，不能继承旧 RPC 的确认。测试：`test_codex_sdk_transport_lifecycle.py::test_process_death_invalidates_visible_approval_and_old_click_cannot_authorize_restart`、`test_intervention_lifecycle.py`。

Codex 关闭必须等待 SDK 启动工作线程结束后再回收进程，禁止 Popen 尚未返回就宣告停止完成；`stop()` 在等待 pump 前保存租约，避免外层流提前清空引用而漏等清理。`codex_sdk_clients.py::_close_worker` 在进程回收后等待 stdout／stderr 与审批回写线程退出，SDK close 报 BrokenPipeError 也不能跳过 join，管道在线程退出后关闭。`codex_sdk_approvals.py` 的迟到 EOF 仍唤醒原生等待者，但路由已关闭、循环已停止／关闭时不再派发任务；检查与调度间关闭的竞态也必须处理，调度失败要关闭未提交的 coroutine。审批回写使用独立有界执行器，不能与 SDK notification waiters 竞争默认线程池导致相互等待。`test_codex_sdk_shutdown.py` 覆盖关闭／已排队回调、迟到审批、调度竞态、同步回调、SDK close 失败及执行器耗尽 canary。它和真实 SDK 生命周期模块永久将 PytestUnhandledThreadExceptionWarning、PytestUnraisableExceptionWarning 和 RuntimeWarning 视为错误，不能只按业务断言判定验收通过。

Claude Agent SDK／Qoder SDK 由 `core/sdk_reuse.py` 保留双向客户端，轮次收尾只结束本轮消费者；Hermes／OpenCode／自定义 ACP 通过 `core/acp_reuse.py` 保留连接与原生 session，不重复 initialize/load；Claude CLI 通过 `core/cli_reuse.py` 固定 JSONL stdin/stdout，普通轮次结束后归还客户端；Cursor 保留 bridge 和 agent，通过同一 agent.send 发起下一轮。DeepSeek Harness 已按项目与配置共享原生运行时；其不具备持久化恢复的旧 SDK 仍须保留运行时，不能通过空闲淘汰丢失历史。Pydantic AI 是进程内运行，没有对应的主引擎子进程缓存。Codex CLI／OpenClaw 当前一次性命令不复用。

Claude Agent SDK／Qoder SDK／Claude CLI 若本轮有运行中插入消息，原生传输可能合并或排队输入，不能按输入数量推算结果数量；此时关闭输入、消费到 EOF 后回收，下一轮按原生 session ID 恢复，防止旧回复串入下一请求。

自定义引擎声明、宿主隔离 worker 的复用和必测项见 [测试规范](../apps/daemon/data/skills/workstep-cli/references/custom-engine-testing.md#进程复用声明与验收)。导入、安装、验证及注册遵守同一约定；公共 `session_transport_reuse` 之外，专属测试必须核对内层原生客户端 PID／连接，不能只证明外层 worker 常驻。

### 跨会话共享支持边界

#### 数字中枢主会话的常驻保护

主会话身份由业务层读取 `digital_person_runtime` 的当前 `main_session_id` 确认，不以助手名称、默认工作区或某个固定 UUID 代替。`ChatSessionModule._prepare_turn_context` 将宿主所有者键交给统一 `invoke_engine/run_engine_turn(session_retention_key=...)`。`engines/core/session_retention.py` 在本轮任务上下文中传递策略，公共 `session_pool.py` 与 Codex 池领取租约时应用；不把它发给模型、第三方 SDK 或自定义 worker 的原生请求。

受保护租约不计普通空闲 LRU、不受 600 秒 TTL 淘汰。Codex 为主会话创建独占的 app-server，保留已加载 thread；普通会话仅进入另一个共享分区，每个共享进程仍有完整的五个活动槽位。进程记录所属宿主所有者，缓存命中与新分配都检查分区；解除保护后也不能把原专属进程分给普通会话。专属进程不参与普通池的空闲进程淘汰。同一宿主所有者已有在途轮次时，即使请求另一个原生 ID 也拒绝重叠执行，不另开第二个专属进程；普通共享池继续独立执行。普通会话继续原来的回收策略，停止、错误、配置不兼容和 daemon 退出仍执行清理。保护不会自动重启进程，也不会保证远端首 T。

`/new`、`/clear`、内部重置、引擎交接、归档／删除及归档后主会话替换会撤销旧保护；旧租约恢复普通空闲回收，不主动中断仍在执行的旧轮次。下一次调用给当前主会话的新原生上下文重新加保护；不同引擎池中同一宿主所有者最多保护一个最新租约。原专属进程存活且配置兼容时，重置或更换主会话可继续使用它；新建 thread 前卸载旧空闲槽，专属进程仅保留一个会话槽，新 thread 不继承旧 thread 的对话历史。解除保护后未重新使用的旧专属上下文按普通 TTL 回收，不能由共享池续用；显式停止、错误和关闭照常回收进程。数字中枢人设及长期记忆仍走原有新会话注入规则。

Claude/Qoder SDK、Claude 双向 CLI、Hermes/OpenCode ACP、Cursor 和支持复用的自定义 worker 由公共池执行保护；DeepSeek 已保留运行时，Pydantic AI 沿用进程内会话状态。一遍即退的引擎接受统一宿主调用策略但不伪造常驻能力，仍按原生 ID 恢复。测试：`test_codex_dedicated_worker.py`、`test_codex_dedicated_transport.py`、`test_session_retention.py`、`test_data_center_session_retention.py`、`test_native_session_retention.py` 和 Codex 生命周期测试中的 retained thread 用例。

以下原生能力边界基于 2026-11-17 对已安装 SDK 源码及官方协议的核对，WorkStep 接入状态随当前实现更新。连续复用连接和同进程并发托管会话分别判断；不能因为输出含 `session_id` 就共用客户端。

| 引擎 | 原生接口／限制 | WorkStep 当前状态 |
| --- | --- | --- |
| Codex SDK | app-server 按 thread/turn 分流，支持定向 steer、interrupt 和取消订阅 | 主会话独占常驻进程；普通会话同项目、兼容指纹内五个活动会话一个进程；已做真实模型与离线故障验收 |
| DeepSeek Harness | `run(session_id, on_notification)` 及会话树通知过滤可共享 server；当前接入未提供单会话原生取消 | 已按项目和配置共享运行时；停止时有其他在途调用就只摘除本轮结果，不能宣称原生计算立即停止，也不是 Codex 五槽池 |
| Hermes／OpenCode ACP | ACP 为 session/new、prompt、update、cancel 提供会话 ID；具体发行版是否真正并发、独立停止仍须验证 | `core/acp_reuse.py` 仍独占会话连接；handler 的队列、权限和生命周期尚未改成共享路由，不自动启用多会话共享 |
| Cursor SDK | 当前 SDK 的同一 AsyncClient 提供多个 agent，发送／停止和关闭均有 agent/run ID | 接口有共享 bridge 的基础，当前仍一会话一租约；未做共享 bridge 的真实隔离、审批和回收验收 |
| Claude Agent SDK／Claude CLI／Qoder Python SDK | 当前流式客户端维持会话状态，interrupt 针对客户端当前执行，不能仅凭 query 的 session_id 推断独立控制 | 仅保留同会话连续复用，不套用 Codex 五槽并发共享 |
| Codex CLI／OpenClaw | 当前接入为一次性命令 | 每轮启动；如需共享，须先更换为有多会话路由的持久原生入口 |
| Pydantic AI | 主引擎在 Python 进程内运行；工具可另起子进程 | 不存在需要套用该池的主引擎子进程 |

ACP 多会话上下文的依据是[官方 v1 Session Setup](https://agentclientprotocol.com/protocol/v1/session-setup)，它不能代替具体 Agent 的并发验收。[Claude Python SDK](https://code.claude.com/docs/en/agent-sdk/python) 与 [Qoder Python SDK](https://docs.qoder.com/cli/sdk/references-python) 分别说明其流式客户端、响应消费及 interrupt 行为；这里对当前接入不启用共享是依据控制粒度作出的保守判断，不是断言供应商所有版本都不可能支持。

自定义引擎的创建和导入共用 `services/custom_engine_onboarding.py::ENGINE_ONBOARDING_GUIDANCE`，只提供工作目录、流程和规范入口。[接口契约](../apps/daemon/data/skills/workstep-cli/references/custom-engine-contract.md#连接生命周期)定义连接边界，[测试规范](../apps/daemon/data/skills/workstep-cli/references/custom-engine-testing.md#同会话复用与跨会话共享)统一维护原生共享的必测项；提示词不再重复完整测试清单。

### 会话系统指令追加

统一执行入口在可安全重放时默认失败后立即重试一次。出现工具、交互、子代理、计划更新或实时插入消息事件后，原引擎重试和跨供应商重试均停止，错误交给调用方。Codex SDK 收到 `Selected model is at capacity` 容量错误时，改为等待 5、10、20、40 秒后重试，最多执行 5 次；保留原模型和已有会话，新线程尚无回合事件时仍重新创建。重试等待使用异步计时，调用停止或取消运行会打断等待；耗尽后才透出最终错误。手动 `/compact` 沿用不自动重试的规则。行为回归：`tests/test_codex_sdk_retry.py`、`tests/test_engines.py`。

`AcpEngineBase.spawn_with_retry` 和 `spawn_coordinator_with_retry` 接受独立的可选 `system_prompt`。这是 WorkStep 的基类扩展，不是 ACP `session/prompt` 的协议字段；语义是补充会话角色和来源背景，保留引擎内置指令。每轮调用可提供同一份配置，由适配器管理创建、恢复和重新创建会话时的传输，不能把配置重复追加成历史消息。`/compact` 不接收该指令。

原生适配器声明 `SYSTEM_PROMPT_MODE`：Codex SDK 使用 `developer`，映射为线程的 `developer_instructions`，保留 `base_instructions`；Claude/Qoder SDK 使用 `system`，分别通过 `claude_code` / `qodercli` 预设的 `append` 追加；Pydantic AI 使用 `system`，通过持久化的 `SystemPromptPart` 与现有 harness 能力指令共同生效，固定规则随会话历史恢复；相同规则不重新注入，变更／清空只替换 WorkStep 自己的系统消息，历史缺失时重新初始化。未声明的引擎默认为 `body`，基类只在新会话或无恢复能力时前置正文，恢复与恢复重试不重复前置。

流程设计助手 `WorkflowGenModule` 通过共享的 `system_prompt_each_turn` 入口每轮刷新生成规则，使恢复的原生会话也收到最新的步骤默认引擎约定。正文仍只包含当前画布和用户消息；正文降级适配器每轮前置规则，提示词查看按实传内容展示。步骤未指定引擎时生成空字符串，不把流程助手自身的引擎或当前默认引擎固化进画布；显式选择保持不变。默认引擎仅在既有工作流编译入口解析。回归见 `tests/test_workflow_gen.py`、`tests/test_workflow_definition.py`。

任务协调助手的固定规则由 `coordinator_context.py` 构建，当前任务与用户消息属于每轮正文上下文。渠道来源通过 `request_source_prompt` 追加到独立 `system_prompt`，沿用协调器既有的每轮规则刷新策略。Codex SDK 按会话恢复能力决定注入：有 session ID 且支持恢复时复用原会话指令，不扫描原生 rollout、不比较当前规则；首次、无恢复能力或显式 `system_prompt_each_turn=True` 时传入指令。已有会话沿用原指令，规则修改在新会话生效。内部空指令标记不表示新指令，提示词查看页不显示空的独立指令区块。渠道普通助手仍按自身传输约定提供每轮来源背景。

`agent_assistants/chat_session.py` 将项目设置中的「全局提示词」（`project_settings.chat_system_prompt`，不是跨项目的系统设置）作为独立 `system_prompt` 提供；正文仅保留用户输入及必要交接/重建背景，空配置不补默认角色。普通对话使用默认首次正文降级策略，固定规则不在恢复轮次重复插入；原生适配器按自身 system/developer 配置追加。

`agent_assistants/channel_chat.py` 通过同一 `system_prompt` 入口提供固定角色、项目配置和 `build_channel_background` 生成的当前渠道来源。渠道助手正文只包含用户输入和必要的会话上下文。来源变化时允许刷新已有指令；只支持正文传输的适配器在引擎层降级。用户原文单独保存。回归见 `tests/test_channel_prompt.py` 和 `tests/test_channel_bots.py`。

绑定到数字人的渠道对话复用主对话的系统提示分段指纹。Codex SDK 新建或重建原生会话时接收完整指令，恢复时仅接收变更的分段；运行统计变化不会连带重发人设。人设、项目委派规则和渠道来源分别计算指纹。渠道会话只读取自身的成功回合收据。

`capture_prompt_input=True` 在统一入口的降级与重试选择后捕获本轮实际适配器输入，不改变首次／每轮降级策略；参数由统一入口消费，不传给 SDK。`agent_assistants/prompt_input.py` 只展示实传独立指令、正文及明确传入的历史／图片；没有独立指令时不显示该区块。持久化助手复用原字段保存格式化输入：普通／渠道对话为 `chat_messages.prompt`，流程为 `gen_sessions.messages_json` 内消息的 `prompt`，协调与经验归档为 `messages.prompt_json` 的 `prompt`。用户正文仍独立保存在 `content`；内部 `prompt_input` 不进入过程日志。历史读取优先使用对应当轮记录，不使用当前配置重新组合；重启或缓存清除后已存输入仍可查看，未捕获的历史不补造。固定角色／输出规则通过独立指令提供，变化画布／草稿／任务状态作为本轮正文背景；协调恢复轮次刷新任务快照，权限和角色规则由协调助手上下文层统一提供，捕获路径不再由 ACP 追加第二套 guard。任务创建／定时生成等创建态会话仍默认仅内存；步骤／审核的固定角色与结果格式也通过此入口传入，任务要求留在正文；`messages.prompt_json` 和 `review_runs.prompt_json` 中 `prompt` 保存实际查看记录、`input_prompt` 保存恢复用原始输入，恢复读取兼容仅有 `prompt` 的旧记录。回归见 `tests/test_prompt_input.py`、`tests/test_engine_system_prompt.py`、`tests/test_chat_session.py`（真实 API、恢复后的实际输入、配置修改不改变历史、慢读取健康检查）、`tests/test_channel_bots.py`、`tests/test_workflow_gen.py`、`tests/test_coordinator.py`、`tests/test_review_gate.py`（执行与审核的原生／正文降级、同会话重跑、检查点恢复、慢输入保存健康检查）和 `tests/test_pydantic_ai_harness.py`。

缓存取决于实际发送的稳定前缀、模型及服务商策略，独立 system/developer 指令不会自动关闭缓存。固定规则保持内容和顺序稳定；规则修改或每轮变化的背景若位于历史前，会缩短可复用前缀。WorkStep 不在这次迁移中配置缓存断点，也不承诺缓存命中率。参考 [OpenAI 提示词缓存](https://developers.openai.com/api/docs/guides/prompt-caching)、[Claude 提示词缓存](https://platform.claude.com/docs/en/build-with-claude/prompt-caching)。

**所有引擎都必须继承 `AcpEngineBase`**；`AcpEngineBase` 继承 `BaseLLMEngine`。上层调用（`task_runner` / `coordinator` / `assistant_base` / API）只依赖 `AcpEngineBase`，不感知引擎类型。

接入任何 CLI、HTTP Agent 或 Agent SDK，本质上只做两件事：

1. **实现我方系统的 ACP 适配**：把下游的执行、会话、恢复、停止、审批、交互和事件流适配为 `AcpEngineBase` 定义的统一语义。
2. **实现 Base 引擎方法**：补齐 WorkStep 管理引擎所需的安装、发现、版本、配置、模型列表和能力声明。

Agent SDK 只是下游实现来源，不是第三套上层接口，也不得绕过 `AcpEngineBase` 新建一套 SDK 专用调用链。

```text
BaseLLMEngine(ABC)                        # 我方系统扩展：WorkStep 特有自定义函数（与协议无关）
├── 发现：is_installed / get_version / resolve_binary（抽象，必须实现）
├── 安装：install_command / install / inspect_capabilities
├── 配置：config_schema / stage_config_schema / merge_config_overrides /
│         get_config_values / get_config_secrets / save_config_values / reveal_config_value
├── 能力声明：capabilities / supports_message_history / supports_thinking_effort /
│         supports_workstep_tools / supports_vision
└── list_models

AcpEngineBase(BaseLLMEngine)              # 通用 ACP 协议调用（所有引擎继承）
├── 执行：spawn / stop / test_connection / spawn_coordinator / inject_response
├── 会话：supports_sessions / create_session / load_session / list_sessions /
│         resume_session / close_session / cancel_session / set_config_option / reset_options
├── 审批：supports_tool_approval / approve_tool / approve_tool_option
├── 交互：request_interaction / respond_interaction / handle_tool_permission /
│         normalize_event / normalize_interaction_event / send_live_stage_message
├── 恢复：supports_resume / supports_interactive / supports_live_stage_message /
│         build_resume_params
└── 能力元数据：acp_events（声明本引擎实际产出的 ACP 词汇事件集合）
```

- **ACP 原生引擎**（如 Hermes）：声明 `COMMAND` / `ENGINE_ID`，`get_command()` 非空（`_is_acp_native = True`），基类直接提供全部协议实现（ACP 客户端、会话、审批、elicitation）。
- **非 ACP 原生传输适配器**（Codex / CodexSDK / Claude Code / ClaudeAgentSDK / QoderSDK / DeepSeek Harness / PydanticAI / OpenClaw）：继承 `AcpEngineBase`，用下游传输覆盖 `spawn`，并**实现我方 ACP 接口的等价会话 / 审批语义**（无原生入口的如实声明能力并安全降级），事件统一产出 ACP 词汇。
- **新引擎 = 1 个 `.py` 文件或 1 个目录包**：继承 `AcpEngineBase`，实现 `BaseLLMEngine` 的抽象自定义函数，声明能力/元数据类属性与 `acp_events`，按第 2、3 节覆盖协议方法。

### 引擎目录与接入规范

`apps/daemon/engines/` 严格遵循「**`core/` 共用 + 单引擎独立单元（单文件或单目录包）+ 外部零硬编码**」架构，由 `tests/test_engine_layout_contract.py` 和 `tests/test_engine_config_ownership.py` 自动守卫：

1. **目录边界（单文件 vs 目录包）**：
   - `engines/core/` 是唯一公共层（基类、协议、会话池、注册表、账号目录 `provider_accounts.py`、安装包/原生运行时契约 `packages.py`、配置表单 `schema.py`、权限策略 `permissions.py`、登录/额度/交互契约）。
   - `engines/` 一级目录除 `__init__.py` 与 `core/` 外，**只能放引擎模块或引擎目录包**，禁止平铺非引擎辅助文件、禁止 `_` 开头辅助模块或 `_config/` 目录，禁止在 `services/` 新建单引擎专属 `*_runtime.py`。
   - **单文件引擎**（仅需 1 个模块，如 `grok_build.py`、`hermes.py`、`cursor_sdk.py`、`openclaw.py`）：直接放 `engines/<engine_id>.py`。
   - **目录包引擎**（需要拆出第 2 个模块，如 `login.py`、`quota.py`、`events.py`、`runtime.py`、`config.py`、`account.py`，或同家族 CLI+SDK 共享代码）：一律建 `engines/<engine_or_family>/`（如 `antigravity/`、`claude/`、`codebuddy/`、`codex/`、`deepseek_harness/`、`opencode/`、`pydantic_ai/`、`qoder/`、`tau/`）。
   - **惰性 `__init__.py` 约束**：目录包 `__init__.py` 只声明 `ENGINE_MODULES = ("engine",)`（同家族包如 `("cli", "sdk")`）并通过 `__getattr__` 惰性导出引擎类，**禁止在 `__init__.py` 顶层导入重量级适配器或 `registry`**，确保 `import engines.<pkg>.config` 零副作用。`engines/core/registry.py` 会按 `ENGINE_MODULES`（缺省为 `engine`）自动发现全部引擎类。

2. **声明式契约（外部零 `engine_id` 硬编码）**：
   外部层（`engines/core/registry.py`、`engines/core/acp_base.py`、`services/engine_runtime.py`、`services/engine_packages.py`、`services/shutdown.py`、`main.py`、`api/skills.py`、`services/usage_accounting.py`、`services/channels/card_status.py`、`apps/web/` 组件与权限工具）一律消费引擎声明，不得按引擎 ID 写分支：
   - **身份与展示**：`ENGINE_MODE`（`"acp" | "cli" | "sdk" | "agent"`）、`IS_BUILT_IN`、`COORDINATOR_PRIORITY`、`DISPLAY_ORDER`、`ENGINE_ICON`、`ENGINE_COLOR`、`CARD_DISPLAY_NAME`。
   - **运行时与生命周期**：
     - Python 可管理包通过 `RuntimePackage(..., import_modules=(...))` 声明顶层导入包名，由 `services/engine_packages.py` 自动扫描汇总；
     - 原生托管二进制通过覆写 `native_runtime_handler()` 返回符合 `NativeRuntimeHandler` 协议的处理器，由 `services/engine_runtime.py` 统一调度；
     - 进程/连接池清理通过覆写 `async def shutdown_runtime(cls)` 接入 `engine_shutdown_steps()` 与 `services/shutdown.py::run_shutdown`。
   - **能力与计费**：`SUPPORTS_GOAL_MODE`、`USAGE_CACHE_INPUT_INCLUDED`、`RETRY_FRESH_SESSION_ON_ERROR`、`SKILL_POLICY`（驱动 `api/skills.py` 动态生成 `compatible_engines`）。
   - **配置与权限表单元数据**：`EngineConfigField`（`label_key`、`show_native_value`、`settings_hidden`、`settings_hidden_values`、`chat_menu_visible`、`chat_menu_hidden_values`、`chat_menu_include_default`）与 `EngineConfigOption`（`label_key`、`native_label`）由后端随 `/api/engine/list` 下发并经 `services/project_scope.py::workspace_engine_catalog` 透出；前端 `engineMeta.ts`、`EngineAvatar.tsx`、`permissionLabels.ts`、`enginePermissions.ts`、`MessageResponseFooter.tsx`、`EngineSettingsPanel.tsx`、`ChatPage.tsx` 均按声明元数据驱动。

3. **新引擎接入最小清单**：
   - 后端：仅在 `engines/` 新增 1 个 `.py` 或 1 个目录包 + 对应行为测试；`engines/core/`、`services/`、`api/`、`main.py` 改动量为 **0**。
   - 前端：仅按需补充品牌图标资产与多语言显示名称/简介，无需在组件或权限/额度/用量工具中增加引擎 ID 分支。

> **禁动 base 规则：为接入单个 LLM 引擎，不得修改 `engines/core/` 下的基类
> （`base.py` / `acp_base.py` 等共享协议实现）。引擎侧的服务端 quirk、恢复
> 失败形态、历史重播、事件形状差异，一律在引擎自己的适配器文件内部兼容
> （覆写 `spawn` / 事件映射 / 能力声明，或在引擎内加兜底与重试），并附
> 引擎级回归测试。基类只承载全引擎通用的协议语义。

> **统一接口不等于底层必须使用 ACP 传输。** `AcpEngineBase` 是 WorkStep
> 面向上层的通用协议接口和事件语义；CLI、HTTP、厂商 SDK、JSONL、JSON-RPC
> 都可以作为底层传输。非 ACP 原生传输适配器必须把真实能力映射到这套接口，
> 上层与前端不得根据底层传输类型分叉。`_is_acp_native` 只说明是否直接连接
> ACP 服务端，不决定该引擎能否用于执行步骤、Agent 助手或聊天协调器。

### 编排模式下的端点切换

默认链沿用顶层 `entries` 和 `model_source=orchestration`。新增链存放在 `chains`，由稳定标识 `orchestration:<id>` 选择。新增时复制默认链，各链独立保存顺序、勾选项及默认模型，共用额度阈值。删除后仍引用该链的会话需要重新选链，不能自动改用其他链。

普通聊天、助手、任务协调器和工作流执行步骤按所选链的引擎顺序选取。在同一引擎内优先尝试勾选了会话指定模型的账号，其余按账号顺序尝试。账号的 `models` 限定可用模型，空数组跳过账号，未指定时兼容旧配置。对话选「默认跟随」时，按供应商标签指定的 `model`、链内引擎的 `default_model`、引擎自身默认模型、首个勾选项的顺序选择，始终限定在账号清单内。普通会话默认开关只影响后续新建的会话。每轮固定编排版本，轮内从失败账号后继续，下一轮重新从链首检查。

- 任一有效额度窗口归零或低于百分比阈值就跳过，无窗口时按单位分别比较积分或余额阈值，归零或低于阈值就跳过。无数据可尝试，未认证的账号跳过。额度错误优先等到已知重置时间，未知时冷却 5 分钟。限流优先使用 Retry-After 秒数，缺省 60 秒。鉴权失败冷却 15 分钟，账号缓存失效时提前解除。冷却状态保存在当前进程，链耗尽时报告原因和可用的重试时间。
- 适配器应在工具开始执行前发出 `tool_call`，如实报告交互、子代理、取消和额度错误。出现工具或交互事件后停止自动重放，保留原始执行记录。只有允许重试的失败才复用原助手消息并发布带 `retry` 的开始事件。不能将原端点的原生会话 ID 或引擎状态传给下一端点。
- 每个工作流执行步骤可独立设置 `config.model_source`，值为 `orchestration`（默认链）或 `orchestration:<id>`（指定链）。未设置时沿用固定引擎。步骤的 `model` 是模型偏好，任务内覆盖只作用于该任务。引擎或账号变更时重新交接，实时消息排队时停止自动切换。审核仍按独立审核配置执行。
- 聊天和助手使用智能交接日志，任务协调器使用已有的历史上下文组装逻辑。授权只来自本轮服务端解析。消息上的 `orchestration.path` 是展示数据，不得用于授权或用当前配置重建历史。

## 提示词分段规范

程序生成并注入模型的规则、记忆、任务、阶段要求、历史、渠道来源和工具背景使用固定的 XML 风格成对标签。标签名为有语义的英文小写下划线名称，如 `project_memory`、`task`、`step_requirements`、`conversation_history`。同一含义复用同一名称，不再以 Markdown 标题、中括号或冒号作为外层分段边界。段内的 Markdown 标题、列表和步骤编号可以保留。

使用 `services.prompt_sections.prompt_section(name, content)` 生成文本。开始与结束标签各占一行，结束标签后换行，相邻分段之间空一行：

```text
<project_memory>
## 回复规则
保留用户填写的原始内容。
</project_memory>

<task>
当前任务内容。
</task>
```

标签仅用于模型阅读，不要求正文满足严格 XML 语法；不转义、改写用户 Markdown，不生成随机后缀，不增加标签碰撞处理，也不将长正文改成 JSON 字符串。原始消息、配置和持久化数据仍沿用各自的数据格式，程序不要反向解析展示文本来替代已有结构化字段。统一的是外层分段边界，不是内部数据格式。原有 JSON 对象／数组保持完整 JSON，通过 `prompt_context(values, name, description=...)` 在外层包一对 XML 标签，并用一句话说明这段 JSON 的用途；禁止把 JSON 字段逐个改成 XML，保留字段名、数组、空值、布尔值和字符串类型。

协调助手将项目、任务与整个流程各步骤状态保留为 `task_context` JSON；项目记忆、历史摘要、历史对话和本轮用户输入分别使用独立的 `project_memory`、`coordinator_summary`、`conversation_history`、`user_request` 分段，不再嵌入任务快照。本轮用户原文只在 `user_request` 中携带一次，历史对话不包含本轮消息。续聊仍由引擎维护历史，记忆仍按原始内容摘要进行增量注入与清空通知。结构化快照与历史消息数组继续保留 JSON，不逐字段转 XML。例如任务快照：

```text
<task_context>
Current project, task and workflow state as JSON.

{"project_id": "demo", "task": {"status": "completed", "status_reason": null}, "steps": []}
</task_context>
```

修改分段时同步提示词内对具体标题／标签的引用，以及程序中按旧标题或前缀识别内容的逻辑。旧历史的读取保留兼容：先按应用外层边界识别旧 Markdown 或新 XML 布局，再读取对应分段，不能让旧正文中的 XML 示例抢占应用标题；不重写已经保存的实际输入。新增标签开销不得收紧原有角色／专家团的内容长度预算。摘要比较继续基于原始内容，不改变会话恢复、增量更新、清空通知和每轮注入策略。输出格式协议（如 `<json>`、`<experience>`、`<workstep-affect>`、A2UI 和界面代码围栏）独立维护，不随输入标签改名。

system/developer/user 的传输边界和指令优先级由已有引擎入口负责；标签不创建新的授权。实际输入查看显示本轮真实发送的标签文本，不另造展示版本。回归至少覆盖用户正文含标题／标签、边界换行、更新与清空、旧历史恢复、角色识别及既有输出协议。

### LLM 返回 JSON

程序从模型回复正文读取 JSON 时，要求模型用一对 `<json>` 和 `</json>` 包住完整 JSON，两个标签各占一行。解析器读取标签内的 JSON 并校验业务字段。标签外说明可以忽略；缺少闭合标签、内容损坏或出现多个结果块时走格式错误路径。流式预览可显示已收到的正文字段，保存结果前必须校验完整回复。已有调用方可兼容裸 JSON 和 Markdown JSON 围栏。引擎原生工具参数按其结构化传输协议交付。

圆桌会话采用正文与控制分离：用户可见回复先按普通 Markdown 流式输出，不装进 JSON 的 `content` 字段；分工、点名、看板及其他控制元数据放在正文末尾唯一的 `<json>` 块内，闭合标签后不追加内容。无控制元数据的成员回复可只输出正文；协调决策仍需输出对应 `action` 及证据等控制字段。`agent_assistants/roundtable_reply.py` 在流式阶段隐藏控制块及跨 chunk 标签前缀，代码围栏以及四个空格或 Tab 缩进代码块中的标签只作正文示例，不提取控制指令；完成后验证整个控制对象，再由圆桌事务应用操作。无外部正文时，旧会话的完整裸 JSON、JSON 围栏和带 `content` 的标签回复继续兼容；有外部 Markdown 时，最终 `content` 必须与已显示的外部正文一致，控制对象里的同名字段不覆盖正文。所有控制块之后的非空白尾文均报格式错误，不能因包含 `content` 而豁免。正文与过程事件通过公共 AG-UI 翻译层发送给公共消息 ID，内部结构化回复不广播；快照用于持久化状态收敛与断线恢复。

## 1. 引擎在系统中的位置

```text
WorkflowRuntime / CoordinatorModule / AssistantRuntime
                │
                ▼
          AcpEngineBase（统一协议接口）
                │
                ▼
 CLI / ACP / HTTP API / Agent SDK
                │
                ▼
      InternalEvent 流（ACP 词汇）
                │
       ┌────────┴────────┐
       ▼                 ▼
  SQLite 消息记录     AG-UI 翻译（engines/core/agui.py）→ WebSocket 实时消息
```

引擎适配器的职责归入两组：

1. `BaseLLMEngine`：检测和描述引擎是否可用，提供安装、配置、模型与能力元数据。
2. `AcpEngineBase`：接收标准参数执行 LLM 回合，把下游协议转换成 ACP 词汇 `InternalEvent`，并实现会话、恢复、审批、交互、取消与资源释放语义。

引擎不应自行修改任务、步骤、消息或审核状态，这些由 `TaskRunner`、`ReviewGate` 和协调模块统一处理。

## 2. 选择实现方式

### 2.1 ACP 原生 Agent（JSON-RPC）

继承 `AcpEngineBase`，声明启动命令、引擎 ID 和权限模式，并实现二进制定位、安装检测和版本查询三个宿主接口。事件、会话、审批和 elicitation 由基类提供。以下适配器仅在服务端需要时声明恢复方法。

```python
import shutil

from engines.core.acp_base import AcpEngineBase


class MyAcpEngine(AcpEngineBase):
    ENGINE_ID = "my_acp"
    COMMAND = ["my-agent", "--stdio"]          # ACP 网关启动命令
    REQUIRES_PERMISSION_MODE = False
    ACP_RESTORE_METHODS = ("resume",)

    @staticmethod
    def resolve_binary() -> str | None:
        return shutil.which("my-agent")

    @staticmethod
    def is_installed() -> bool:
        return MyAcpEngine.resolve_binary() is not None

    @staticmethod
    def get_version() -> str | None:
        return None                           # 没有可靠的版本查询时
```

`test_minimal_adapter_creates_and_restores_over_stdio` 运行同样结构的适配器，检查子进程实际收到的 ACP 握手、创建、恢复和请求顺序。恢复前关闭缓存进程，重新建立连接并核对原会话 ID。

基类已经处理：

- Agent 初始化（`initialize` / `new_session` / `load_session`）。
- 会话生命周期（`session/new`、`session/load`、`session/resume`、`session/list`、`session/close`、`session/cancel`、协商后的 `session/fork`）。
- 初始化后必须按 Agent capabilities 调用可选方法；图片、附加目录及 HTTP/SSE/ACP MCP transport 未声明时应显式拒绝，不能静默丢弃。
- 客户端只声明实际支持的能力：当前支持表单/URL elicitation、Plan 更新和 boolean config options；客户端文件系统/终端不声明。
- ACP 工具更新完整保留 `content`、`locations`、`status` 与 `_meta`，并继续透传到 AG-UI；未知通知仍进入 `acp_raw`。
- 兼容认证、旧 Session Mode 入口及通过扩展 transport 调用的 NES 草案方法。
- 模型配置（`set_config_option`）。
- 文本、思考、工具调用、计划、用量、MCP、elicitation 等全部 session update 的事件映射。
- 权限审批（`request_permission` → `interaction_request`）与表单询问（`create_elicitation` → `elicitation_request`）。
- 进程退出与异常转换。

原生 ACP 适配器可以按需声明以下差异。内置和自定义引擎均使用同一入口。

| 接入点 | 行为 |
| --- | --- |
| `ACP_RESTORE_METHODS` | 默认按 `("load", "resume")` 的顺序从服务端声明的能力里选择。兼容性验证发现某种方式不可用时，可限制为单一方式，例如 OpenCode 用 `("resume",)`，Hermes 用 `("load",)`。选定的恢复请求失败时，返回带原会话 ID 的错误，保留恢复点。 |
| `acp_session_metadata(operation)` | 为 `new`、`load` 或 `resume` 返回供应商命名空间下的扩展字段。公共层将其发送到对应请求的 `_meta`，工作目录、附加目录和 MCP 仍走标准字段。 |
| `ACP_MODEL_CONFIG_ID`、`ACP_EFFORT_CONFIG_ID` | 模型和推理档位的默认配置键分别为 `model` 和 `reasoning_effort`。如服务端只使用不同的键，可在适配器覆盖。公共模型目录读取使用同一个模型配置键。 |

参考：`apps/daemon/engines/hermes.py`。仓库内 `claude_acp` / `codex_acp` / `qoder_acp` 三个 ACP 引擎已移除，不再注册。

### 2.2 直接 CLI

继承 `AcpEngineBase`，用自己的传输实现 `spawn`。适用于 `claude -p`、`codex exec` 等命令行程序。

必须自行实现：

- 二进制定位和版本检测（`resolve_binary` / `get_version`）。
- `asyncio.create_subprocess_exec` 生命周期与 `stop`。
- stdin 输入协议与 stdout/stderr 流解析 → ACP 词汇事件。
- 取消和进程回收。
- 会话 ID 提取（`session_started`）与恢复（`spawn(session_id=...)`）。
- 审批语义（如 Codex 沙箱拒绝 → 弹窗 → 批准后提权重试）。
- 声明 `acp_events` 实际子集。

参考：`apps/daemon/engines/claude_code.py`、`apps/daemon/engines/codex.py`。

### 2.3 HTTP API 或进程内 Agent

继承 `AcpEngineBase`，`is_installed()` 通常返回 `True`，并通过 `is_configured()` 判断 URL、模型和密钥是否齐全；`spawn` 在进程内驱动 Agent 并映射事件。

参考：`apps/daemon/engines/pydantic_ai/engine.py`（内置 Pydantic AI 引擎，绑定供应商 base_url/key，配置由后端模板驱动）。

### 2.4 Agent SDK（Claude / Qoder / Codex / DeepSeek Harness）

图片输入由各引擎适配器决定，ACP 基类与助手调用层保持正文和附件分离。Codex CLI 用 `--image <本地路径>`，恢复和重试同样支持，远程 URL 明确拒绝；Codex SDK 用官方 `TextInput`、`LocalImageInput`、`ImageInput`，计划/目标模式通过原生 turn-start 输入图片块。两者声明 `supports_vision=True`，不把附图提示或 base64 拼入正文；WorkStep 提示词快照只保存图片引用，Codex 自己的会话历史仍由 Codex 管理。

Agent SDK 的接入仍然是“我方 ACP 适配 + Base 引擎方法”，没有 SDK 专用的上层接口。适配器继承 `AcpEngineBase`，在进程内调用官方 SDK 驱动 Agent（例如 Claude Code 的 `claude-agent-sdk`、Qoder 的 `qoder-agent-sdk`、Codex 的 `openai-codex`、DeepSeek 的 `deepseek-harness-sdk`）。

SDK 可以封装子进程、JSONL、JSON-RPC 或进程内消息流；这些都是适配器内部细节。适配器消费 SDK 的完整事件流，映射为 ACP 词汇 `InternalEvent`，并通过 `AcpEngineBase` 的统一会话和交互方法向上提供能力。上层不得直接依赖厂商 SDK 类型或消息对象。

- `is_installed()` 需要 SDK 可导入且二进制存在；`resolve_binary()` 按各 SDK 的查找顺序实现（配置覆盖 → 环境变量 → SDK 捆绑二进制 → PATH）。
- 会话恢复：Claude SDK `resume` 选项、Qoder SDK `options.resume`、Codex SDK `thread_resume`。
- DeepSeek Harness 在首次 `spawn` 生成并发布 `session_started`，上层保存 ID 并在后续轮次传回。适配器按项目和配置指纹分别池化 SDK 运行时，复用同一进程和 `session_id` 延续上下文；首次初始化及恢复在线程中加锁，防止并发握手。默认安装及更新跟随 PyPI 最新版本，不在适配器中固定版本；SDK 依赖由包管理器解析匹配的 runtime wheel。当已有 ID 尚未在当前运行时加载时，显式调用官方 `harness.resume_session(id)` 恢复持久化历史，再执行 `run`；同进程已加载的会话直接续跑。恢复必须复用原项目 `dsh_home` 与工作目录，日志位于项目数据目录的 `deepseek-harness/sessions/`；缺失、不可读、不兼容或被占用的会话直接报错，保留原 ID 与日志，不自动创建替代会话。旧版 SDK（如 `0.1.5rc1`）仍兼容，但没有显式恢复入口时仅能可靠续接原运行时中的会话。不同模型／供应商的会话互不替换运行时，不按空闲时间回收，实例保留到停止或 daemon 退出；恢复历史不会还原 shell、浏览器等外部进程。[官方 SDK 说明](https://pypi.org/project/deepseek-harness-sdk/)。同步 JSON-RPC 通知必须桥接为异步事件流。它通过统一 `spawn_coordinator` 入口支持 Agent 助手和聊天协调器，按配置状态声明 `supports_coordinator`；当前 SDK 不提供审批回调，独立声明 `supports_tool_approval=False`。WorkStep 固定选择 `standard` preset：旧 SDK 显式传入 `standard.cordis.yml` 和 `session_root`；新版传入 `standard.workstep.patch.yml` 和项目 `dsh_home`。支持显式恢复的新版 SDK 额外叠加 `chat-completions.workstep.patch.yml`，通过内置 pi-ai 适配器保留原 `deepseek-official` 路由名并明确使用 `openai-completions`，避免新版默认 Messages 协议破坏现有供应商；凭据仍通过 SDK 子进程环境传递，不写入补丁。Python SDK 通过 stdio JSON-RPC 启动官方捆绑的 Node 单文件运行时，默认不依赖系统 Node。回归入口为 `tests/test_deepseek_harness_engine.py` 和 `tests/test_deepseek_harness_chat.py`（真实 API、数据库 ID 保存及跨运行时恢复、慢初始化／恢复 canary）。按需运行真实供应商验证：`uv run --no-sync --directory apps/daemon python ../../scripts/verify_deepseek_session.py`，在临时项目/配置中验证三轮上下文、独立会话隔离、同 ID／PID 复用，并关闭运行时后验证原 ID 在新 PID 中恢复历史，不改现有项目或运行中的 daemon。
- 审批：Claude/Qoder 的 `can_use_tool` 回调、Codex SDK 的 `approval_handler` 都桥接到 `handle_tool_permission` / `request_interaction`（ACP `session/request_permission` 语义）。
- 表单询问：Qoder `on_elicitation` 桥接到 ACP `elicitation/create`。
- 参考：`apps/daemon/engines/claude_agent_sdk.py`、`apps/daemon/engines/qoder_sdk.py`、`apps/daemon/engines/codex_sdk.py`、`apps/daemon/engines/deepseek_harness.py`。

## 3. 必须实现的接口

### 3.1 `BaseLLMEngine` 自定义函数（抽象，必须实现）

| 接口 | 必须 | 说明 |
|---|---:|---|
| `is_installed()` | 是 | 本机是否具备运行条件。CLI 检查二进制，内置 API Adapter 通常返回 `True`。 |
| `get_version()` | 是 | 返回版本字符串；无法获取时返回 `None`。不得无限等待。 |
| `resolve_binary()` | 是 | 返回实际命令路径或 Adapter 标识；不可用时返回 `None`。 |
| `install_command()` | 否 | 返回该引擎可执行的安装命令字符串；不支持自动安装时返回 `None`。 |
| `install()` | 否 | 安装该引擎所需运行时（CLI 二进制或 Python SDK）。基类默认返回「无需安装」。 |
| `config_schema()` / `get_config_values()` / `save_config_values()` 等 | 否 | 有专属配置时声明（见 4.6）。 |
| `supports_vision` / `supports_workstep_tools` / `supports_thinking_effort` 等 | 否 | 如实声明能力，不夸大。`supports_workstep_tools` 只表示引擎能承载原生 `workstep_call` 工具（机制）；哪个助手加载它由助手配置决定。 |

### 3.2 `AcpEngineBase` 协议方法（按传输类型适配）

| 接口 | ACP 原生传输 | 其他传输适配器 | 说明 |
|---|---|---|---|
| `spawn(...)` | 基类实现 | **必须覆盖** | 启动一次执行并异步产出 ACP 词汇 `InternalEvent`。 |
| `stop()` | 基类实现 | 必须覆盖 | 停止当前执行。必须可重复调用，并在无运行任务时安全返回。 |
| `inject_response(...)` | 基类实现 | 按需覆盖 | 中途注入用户响应；不支持时记录日志并安全返回。 |
| `send_live_stage_message(content)` | 基类实现 | 按需覆盖 | 执行中注入普通用户消息；返回是否被接受，并同步 `supports_live_stage_message`。 |
| `supports_sessions` / `create_session` / `resume_session` / `close_session` / `cancel_session` / `set_config_option` / `reset_options` | 基类实现（ACP 客户端） | **按能力覆盖** | 见 3.3。 |
| `supports_tool_approval` / `approve_tool` / `approve_tool_option` | 基类实现 | 基类统一解析 + 按能力声明 | 见 3.4。 |
| `respond_interaction(...)` | 基类实现 | 基类实现 | 将统一的 ACP 响应送回引擎；只有原生协议需要覆盖。 |
| `supports_resume` / `supports_interactive` / `supports_live_stage_message` / `build_resume_params(...)` | 基类实现 | 按能力覆盖 | 如实声明。 |
| `acp_events` | 继承全集 | **必须声明实际子集** | 见 3.5。 |

### 3.3 会话方法（非 ACP 原生传输适配器）

非 ACP 原生传输适配器用自己的传输实现我方 ACP `session/*` 的等价语义，**无原生入口的如实声明能力并安全降级**：

- `supports_sessions`：是否按会话 ID 恢复（Codex `exec resume`、Codex SDK `thread_resume`、Claude `--resume`、Claude/Qoder SDK `resume` 为 `True`；Pydantic AI、OpenClaw 为 `False`）。
- `create_session(cwd)`：有原生空会话创建则返回真实 ID；无法脱离提示词创建空会话时返回 `None` 并记录日志（会话在首次 `spawn` 的 `session_started` 时建立）。
- `resume_session(session_id, cwd)`：支持恢复的引擎返回 `bool(session_id)`（`spawn(session_id=...)` 时实际恢复）；无会话能力的引擎返回 `False`。
- `close_session` / `cancel_session`：等价结束当前运行中的进程 / client；无运行任务时安全返回。
- `set_config_option` / `reset_options`：配置在 `spawn` 时从 `config_store` 读取，运行中修改无原生入口时安全 no-op。
- `load_session` / `list_sessions`：无原生实现时保持基类默认（`False` / `[]`）。

手动 `/compact` 只作用于已有引擎会话。ACP 原生 Agent 必须先通过 `available_commands_update` 声明 `compact`，WorkStep 才把它作为单个文本块送入 `session/prompt`；这不是独立的 ACP 方法。Codex CLI 与 Codex SDK 通过官方 SDK 的 `thread.compact()` 执行，并等待 `thread/compacted`。Claude Code、Claude Agent SDK 和 Qoder SDK 沿各自的斜杠命令传输发送，并以 `compacted` 事件确认。OpenClaw 的当前一次性 `agent exec`、Pydantic AI 及 WorkStep 当前的 DeepSeek Harness 组合没有同会话手动压缩入口，不展示该命令，也不得将其当普通提示词发送给模型。手动压缩不得使用执行失败自动重试，以免重复压缩。

### 3.4 审批方法（非 ACP 原生传输适配器）

非 ACP 原生传输适配器的 `request_permission` 在 `request_interaction` 中自动登记到基类 pending 审批注册表（`tool_call_id → interaction_request`）；上层调用 `approve_tool(tool_use_id, approved)` 或 `approve_tool_option(tool_use_id, option_id)` 时，基类把决定（`allow_once` / `reject_once` / 指定 `option_id`）写回挂起的交互。

- `supports_tool_approval`：有审批弹窗能力的引擎（Codex / CodexSDK / Claude / ClaudeAgentSDK / QoderSDK / PydanticAI）为 `True`，并确保 `interaction_request` 在 `acp_events` 中；无审批能力的引擎（OpenClaw）保持 `False`。
- 引擎的权限回调（`can_use_tool` / `approval_handler` / 沙箱拒绝路径）只需调用 `request_interaction` / `handle_tool_permission`，不要自己实现第二套审批通道。

### 3.5 `acp_events` 能力声明

普通对话支持逐轮指定 Codex CLI/SDK 的 `service_tier`，由对话配置的“速度”菜单选择。默认省略覆盖并沿用原生／上游配置；标准为显式 `default`，快速为 `priority`，超快为 `ultrafast`。加速档位同时打开 `features.fast_mode`，超快另打开 `features.ultrafast_mode`；不对供应商能力或计费作推断，不将选项可选当作上游已接受加速的证据。会话内选择保存在前端本地，换供应商／引擎和上下文交接时重置，不改写供应商或 Codex 的全局配置。

Codex SDK 在线程创建与恢复时默认传入 `tools.update_plan.enabled=true`，启用 Codex 0.160 默认关闭的待办进度工具；引擎自定义配置显式设置为 `false` 时仍尊重关闭。该工具不切换计划模式或目标模式，原生 `turn/plan/updated` 通知继续通过 `plan_event()` 归一为 ACP `plan`。回归见 `tests/test_p2_engines.py` 的 SDK 启动配置与计划通知测试。

**声明 = 实际**：每个引擎声明自己实际产出的 ACP 词汇事件集合（`frozenset[str]`），有原生等价就映射，无来源不发、不合成默认值。**能力覆盖原则**：引擎原生支持某类语义（子代理/后台任务、计划、思考、审批等），就必须映射为对应的 ACP/编排事件，不得降级为普通 `tool_call` 或丢弃；`acp_events` 缺席某类型即承诺“本引擎无此来源”。新引擎接入时先列出下游原生能力清单，对照 `ACP_EVENTS` 逐项打勾。契约测试（`tests/test_engine_base_hierarchy.py`）保证：

- `acp_events ⊆ ACP_EVENTS`（`engines/core/acp_base.py` 定义完整词汇，25 种）。
- ACP 原生引擎继承即声明全集。
- 非 ACP 原生传输适配器声明**实际子集**（如 Claude/Qoder SDK 无 plan 事件源，不声明 `plan`），且映射路径实际产出的事件类型都被声明。

```python
acp_events: frozenset[str] = frozenset({
    "agent_message_chunk", "agent_thought_chunk", "tool_call", "tool_call_update",
    "usage_update", "status", "session_started", "error",
})
```

## 4. 可选接口与能力声明

### 4.1 `is_configured()`

用于区分“Adapter 已安装”和“已经具备执行配置”。API、权限模式或外部 Provider 未配置时应返回 `False`。

### 4.2 `list_models(cwd)`

返回 `list[EngineModel]`：

```python
EngineModel(
    id="model-id",
    label="Model Name",
    description="可选说明",
)
```

无法动态读取模型时返回空列表，表示只使用引擎默认模型。读取模型列表应有明确超时。

模型列表只在用户展开选择时按需请求（`GET /api/engine/{id}/models`）；引擎列表接口 `/api/engine/list` 不会批量拉取每个引擎的模型，避免设置页打开时逐个请求拖慢响应。前端按引擎对结果做内存缓存，同一会话内切页、切引擎不再重复调用远程接口；只有用户点击「刷新」等手动操作（或引擎配置、可执行路径变更后）才会重新请求。

### 4.3 `test_connection(cwd, timeout_seconds)`

基类会发送无工具、无文件修改的最小测试提示词。通常无需覆盖。

以下场景可覆盖：

- Provider 提供更便宜的健康检查接口。
- 引擎必须使用特殊输入格式。
- 需要在测试前验证认证或权限模式。

连接测试必须验证真实对话链路，不能只检查二进制存在。

### 4.4 `install_command()` / `install()`

SDK 与 CLI 引擎不在项目内预装依赖，而是在设置页检测到未安装时，由用户点击「安装」按钮按需下载：

- `install_command()` 返回给人看的命令（如 `npm install -g @openai/codex`、`pip install claude-agent-sdk`），返回 `None` 表示不支持自动安装（内置引擎、占位后端），设置页不展示安装按钮。
- `install()` 执行实际安装，返回 `EngineInstallResult(success, message, already_installed)`。基类提供两个辅助函数：
  - `install_with_command(cmd, display=...)`：运行任意安装命令（npm 等）并归纳结果。
  - `install_python_package(package)`：安装 Python SDK 包；优先 `uv pip install --python <当前解释器>`（uv 虚拟环境通常没有 pip），回退 `python -m pip install`，保证装进 Daemon 运行环境、无需重启即可被 `is_installed()` 识别。
- 已实现：Claude Code CLI / Codex CLI 走 `npm install -g`；Claude Agent SDK / Codex Agent SDK / Qoder Agent SDK 走 Python 包安装（SDK wheel 自带捆绑 CLI，无需单独装 CLI）。
- 安装接口：`POST /api/engine/{engine_id}/install`。安装成功后自动 `refresh_registry()` 重新扫描，使该引擎立即进入列表。

### 4.5 `spawn_coordinator` / `coordinator_guard`

协调助手通过 `spawn_coordinator_with_retry` 提供自己的角色、权限与提案规则，ACP 捕获路径只做适配与传输，不追加规范。旧的未启用输入捕获的 `spawn_coordinator` 调用仍保留 guard 兼容。Pydantic AI 的历史及系统消息由 Harness store 恢复，不由宿主回传 `message_history`。

WorkStep 内部工具（`workstep_call`）不是引擎层能力：由助手在
`AssistantConfig.workstep_tools` 声明是否加载，引擎仅按 `workstep_tools`
标志决定是否注册原生工具；提示词不注入工具文档（docstring 即接口文档）。
PydanticAI 引擎在 `spawn(..., workstep_tools=True)` 时注册该工具；其他引擎
如实声明 `supports_workstep_tools=False`，不注册、提示词不变。

#### 4.5.1 `supports_coordinator` 的判定

`supports_coordinator` 表示引擎能否通过统一的 `spawn_coordinator(...)` 入口完成
Agent 助手和聊天协调器回合。它与以下能力互相独立：

- 是否为 ACP 原生引擎（`_is_acp_native`）；
- 是否支持工具审批（`supports_tool_approval`）；
- 是否支持 WorkStep 内部工具（`supports_workstep_tools`）；
- 是否支持运行中消息注入（`supports_live_stage_message`）。

只要适配器能接收协调器标准参数、通过 `spawn` 产出统一事件，并遵守
`spawn_coordinator` 加入的协调器约束，就应声明支持。通常沿用基类默认语义，
即 `supports_coordinator=self.is_configured()`。

不得因为引擎不是 ACP 原生传输，或因为它没有审批回调，就把
`supports_coordinator` 设为 `False`。例如 DeepSeek Harness 使用官方 SDK 的
JSON-RPC 通知，并且暂不支持工具审批，但它实现了统一协调器入口，因此声明
`supports_coordinator=self.is_configured()`、`supports_tool_approval=False`。

前端的「设置 → Agent 助手」和聊天框协调器选择器都要求
`supports_coordinator=True`；同时仍执行通用可用性检查：`installed`、
`configured`、`verified`。接入完成后必须覆盖这两个入口的选择器回归测试，
避免能力声明错误导致引擎被隐藏。

### 4.6 配置模板

引擎有专属配置时，在实现类上声明 `config_schema()` 并实现 `get_config_values()`、`get_config_secrets()`、`save_config_values()`、`reveal_config_value()`。设置页从 `/api/engine/list` 内嵌的模板自动渲染表单，保存走通用 `PUT /api/engine/{id}/config`，不需要为引擎编写专有配置接口。

不要复用其他引擎的 API Key、Base URL、权限模式或模型配置键；每个引擎的配置键只在自己的 schema 中声明。

供应商可以声明多个线协议，并为每个协议保存独立的 API 基础地址
（`protocol_base_urls`），API Key 仍由供应商共享。地址中的版本路径由供应商配置原样提供，
例如 `/v1`、`/v2` 或 `/v1beta/openai`；传入引擎的地址不增删版本段，按引擎要求填写。
获取 Anthropic Messages 模型列表时，先在所选协议地址后追加 `models`；HTTP 请求失败、
返回非 JSON 或模型列表格式无效时，再追加 `v1/models` 尝试一次。地址已经以 `/v1` 结尾时
不重复追加；有效空列表也不重试。此兼容仅用于模型列表读取，不改写供应商配置或引擎调用地址，
OpenAI 协议不使用该重试。旧版单值 `protocol` / `base_url` 继续作为
首选协议和所有协议共用地址的兼容输入。引擎绑定供应商时以协议集合交集判定兼容，并把该引擎
实际选择的协议及其对应地址传入运行时。

供应商类型是标记与默认配置预设，不作为引擎兼容性限制。当前线协议只有
`anthropic_messages`、`openai_responses`、`openai_chat_completions` 三种；
引擎只按自身声明的协议集合筛选和校验供应商。DeepSeek Harness 当前消费
`openai_chat_completions`，可绑定任意声明该协议的已启用供应商。

引擎级配置与步骤级覆盖关系（`merge_config_overrides`）：

| 引擎 | 配置键 | 写入目标 |
|---|---|---|
| Claude Code（`engines/claude_code.py`） | `permission_mode`（`acceptEdits` / `bypassPermissions` 等，需确认） | CLI `--permission-mode` |
| Codex（`engines/codex.py`） | `sandbox_mode`、`model_reasoning_effort`、`approval_policy` | CLI `--sandbox` / `-c model_reasoning_effort=...` / `-c approval_policy=...` |
| Claude Agent SDK（`engines/claude_agent_sdk.py`） | `permission_mode`、`max_turns`、`fallback_model` | 写入 `ClaudeAgentOptions`（`permission_mode` / `max_turns` / `fallback_model`） |
| Codex Agent SDK（`engines/codex_sdk.py`） | `model_reasoning_effort`、`approval_mode`（`auto_review` / `deny_all`）、`sandbox`（`read-only` / `workspace-write` / `danger-full-access`→SDK `full-access`） | `thread_start` / `thread_resume` 的 `config={"model_reasoning_effort": ...}`、`approval_mode=ApprovalMode(...)`、`sandbox=Sandbox(...)`；协调模式强制 `read_only` |
| Qoder Agent SDK（`engines/qoder_sdk.py`） | `personal_access_token`（PAT，敏感字段）、`permission_mode`（`default` / `acceptEdits` / `bypassPermissions` / `plan` / `dontAsk` / `auto`）、`model`、`allowed_tools`（工具白名单）、`max_turns`、`include_partial_messages`（流式输出） | 写入 `QoderAgentOptions`（`auth=access_token(token)`、`permission_mode`、`model`、`allowed_tools`、`max_turns`、`include_partial_messages`）；`bypassPermissions` 同时置 `allow_dangerously_skip_permissions=True` |
| DeepSeek Harness（`engines/deepseek_harness.py`） | `provider_id`、`max_tokens`、`preset`（当前为 `standard`） | 复用兼容供应商的 OpenAI Chat Completions 协议地址 / `api_key`，写入官方 `DeepSeekHarness`，不限制供应商类型；模型沿用通用引擎默认模型；`preset` 解析为我方随版本校验的 Cordis composition |
| Pydantic AI（`engines/pydantic_ai/engine.py`） | `provider_id` | 供应商 base_url/key 构建模型（`model` / `thinking_effort` 由助手配置经 `spawn` 参数传入）；`thinking_effort` 映射为 `Thinking` capability；Harness 核心能力固定挂载，压缩与持久化按 `auto` 处理（见 4.7） |

内置引擎专属规则和存储适配器由 `engines/_config/` 下对应引擎家族的文件维护：Claude CLI/SDK 共用 `claude.py`，Codex CLI/SDK 共用 `codex.py`，其余为 `qoder.py`、`opencode.py`、`pydantic_ai.py` 和 `deepseek_harness.py`。适配器接收通用 store，不导入全局单例、SDK 或注册表；`services/config.py` 的既有方法仅作兼容转发，保留原配置键和读写锁。新增引擎自行实现配置存取或复用 `CustomEngineBase`，不向公共配置文件追加专属常量/方法。`max_turns` 仍须为正整数，非法枚举仍抛 `ValueError`。

模型能力由 `EngineModel.supported_reasoning_efforts`（可省略）声明，`is_default` 标记官方默认模型；`to_dict()` 在没有这些元数据时保留旧响应形状。Codex CLI 解析官方 `supported_reasoning_levels`，SDK 解析 `supported_reasoning_efforts`，保留官方顺序。执行引擎配置展示 `config_schema()` 中声明的全部思考模式，不随所选模型变化，也不依赖模型目录是否刷新。字段的 `model_capability` 是能力元数据标记，不用于过滤或禁用配置选项。前端 `utils/thinkingEffort.ts` 统一中文显示和引擎 schema 选项读取；仅翻译名称，提交原生值。模型是否接受该值由引擎执行接口判断；新原生值可经目录校验后原样传递。

助手通用覆盖的合法性由 `services/engine_efforts.py` 检查通用值、引擎字段选项及所选模型目录，而不是依赖某一引擎的枚举；需要读取 schema/目录的路径须在线程或项目数据库执行器中运行。

#### DeepSeek Harness preset 与插件组合

Harness 的 Python SDK 接收的是 `cordis` composition 路径，不直接接收 CLI 的 preset 名称。CLI 随产品发布的 `standard`、`minimal`、`code`、`cordis` 是 Agent-plane preset，还依赖 CLI/Web Host composition，不能把对应的 `agent.cordis.yml` 单独传给 SDK。

WorkStep 因此定义一个 SDK 可独立启动的 `standard` preset，基于官方 `jsonrpc-agent` standalone composition 装配并固定以下能力：

| 能力 | Cordis 插件 |
|---|---|
| JSON-RPC SDK 服务 | `@deepseek-ai/dsh-sdk-jsonrpc-server` |
| DeepSeek 模型路由 | `@deepseek-ai/dsh-llm-deepseek` |
| 编码 Agent、工作区指令、Skills、Bash、后台任务 | `@deepseek-ai/dsh-agent-spine-demo` |
| 本地命令执行 | `@deepseek-ai/dsh-subprocess-local` + `@deepseek-ai/dsh-bash-local` |
| 文件读写 | `@deepseek-ai/dsh-fs-local` + `@deepseek-ai/dsh-fs-observation-policy` + `@deepseek-ai/dsh-tool-fs` |
| 子代理 | `@deepseek-ai/dsh-subagent` + `@deepseek-ai/dsh-subagent-spawn-in-process` + `@deepseek-ai/dsh-tool-subagent` |
| Todo / 计划投影 | `@deepseek-ai/dsh-tool-todo` |
| 会话恢复 | `@deepseek-ai/dsh-session-persistence-jsonl` + `@deepseek-ai/dsh-session-checkpoint-policy` |
| Token 计量与压缩 | `@deepseek-ai/dsh-token-meter` + `@deepseek-ai/dsh-compaction-basic` |

新增 preset 时必须提供一份能由 SDK runtime 独立启动的完整 composition，加入 `PRESET_COMPOSITIONS` 白名单并覆盖启动测试；不能仅把 CLI preset 名称透传给 SDK。插件产生的事件仍需按“声明 = 实际”映射为我方 ACP 事件，未知事件走 `acp_raw`，不得让前端直接消费 Cordis/SDK 通知。

### 4.7 Pydantic AI harness 能力

`pydantic-ai-harness` 是 PydanticAI 引擎的固定依赖（不是独立引擎、也不替代
`AcpEngineBase` 的会话/审批缝）。引擎在 `Agent(..., capabilities=[...])` 挂载：

- `WorkStepCoder(project_root)` 包装 Harness `Coder()`，显式挂载原生工作区（macOS/Linux 使用 `LocalWorkspace`，Windows 使用 `WindowsWorkspace`）、固定 `Planning(InMemoryPlanStore)`、Shell 命令白名单和子任务事件能力；项目记忆只使用流程层注入的 `.workstep/MEMORY.md`，不挂载 Harness 私有 Memory。文件及命令 I/O 通过 SDK 异步工作区执行，不再对整个文件工具嵌套运行事件循环；
- `WorkStepShellToolset._resolve_env` 每次命令显式传递 CLI 运行环境（daemon 目录、Python、URL、配置目录及适用的桌面凭据），因为 SDK 工作区仅默认继承 PATH/HOME/locale。会话身份由 `execution_env` 绑定当前上下文，协调来源先清除旧值再由 `coordinator_source_env` 绑定当前轮次；复用 Shell 不得沿用旧项目或协调轮次。仍应用 SDK 的 `denied_env_patterns`，不将凭据写入提示词。`test_pydantic_ai_harness.py::test_shell_cli_environment_rebinds_current_coordinator_turn` 通过真实 Shell 子进程验证运行环境、跨轮身份与旧值清除。
- `Skills(project_root / ".workstep" / "skills")`，目录内容只来自 SkillCenter 白名单镜像；
- 有效的 `thinking_effort` 通过 Pydantic AI `Thinking(effort=...)` 挂载，不再传入 `model_settings.thinking`。

- 压缩与持久化开关：动态配置不暴露 `harness` 字段（见 4.6），保存配置时统一写回 `harness="auto"`；旧配置显式为 `off` 时停用下列扩展，也停用跨轮历史恢复；不接受宿主回传的 `message_history` 作为替代。
- 扩展能力（`_harness_capabilities`）：
  - `TieredCompaction(target_fraction=0.9, tiers=[ClearToolResults(max_messages=200, keep_pairs=10), SlidingWindowCompaction(max_messages=200, keep_messages=60), SummarizingCompaction(max_messages=120, keep_messages=30, receipts=True)])`：上下文超限时自动压缩；
  - `StepPersistence(store, agent_name="workstep")`：会话持久化，store 为
    `SqliteStepStore(database=<项目数据目录>/harness_runs.db, max_snapshots_per_run=1)`。该限制按 run 生效，不是整个会话只保留一份快照；必要时额外保留最近的 complete 快照。Harness 0.69 使用 `snapshot_messages` 按单条消息 JSON 的 SHA-256 共享正文，`snapshot_message_refs` 保存每份快照的消息顺序。跨轮快照仍保留供搜索使用，正文不再随每份累计历史重复保存；引用行、事件和每轮新增数据仍会增长。
- 会话恢复：`spawn(..., session_id=...)` 开启时以 `conversation_id=session_id` 从最近一个有快照
  的 run 恢复（跳过重试时刚注册但尚无快照的新 run）；无可恢复快照时从当前输入开始，不接受宿主
  传入的历史兜底。持久化后不再依赖 `engine_state` 往返携带消息历史（`engine_state` 事件仍保留
  用于协调只读 turn）。读取走 `latest_snapshot(include_interrupted=True)` 并按 `state` 分支：
  `complete` 直接续接；`interrupted`（工具抛错或被取消，留下未结算的工具调用）必须先过
  `pydantic_ai.messages.repair_messages` 合成中断返回，否则 `Agent.run` 会以
  `Cannot provide a new user prompt when the message history contains unprocessed tool calls`
  拒绝新提示词——**开启 interrupted 读取与调用 repair 必须同进同出，只上前者比修复前更糟**。
  repair 不可用或结果仍未结算时回退到同一 run 的 complete 快照（依赖
  `max_snapshots_per_run=1` 同时保留最新与最新 complete 两条，见
  `tests/test_harness_snapshot_storage.py`），再不行才回退到更早的 run。
  `list_unresolved_tool_effects` 只做日志诊断，不参与判定——抛错的工具会写入终态 effect，
  拿它当门槛会让这条修复恰好在不该失效时失效。已知代价：合成的中断返回
  `outcome='interrupted'` 不在 `ERROR_OUTCOMES` 内，模型可能重发那次调用。
- 旧库兼容：0.27 的内联 JSON 快照可以继续读取；新写入使用去重格式，升级不会自动改写或缩小旧数据。新格式写入后不可降级到旧 SDK 读取；历史迁移、保留策略与 SQLite 空间回收须独立实施。删除会话时保留 SDK 的快照删除触发器，自动释放无引用消息，不能直接清空共享消息表。回归入口 `tests/test_harness_snapshot_storage.py` 覆盖 50 次真实引擎运行、旧新格式共存、共享消息删除隔离及慢写入健康检查；Windows 工作区选择有单元测试，Windows 原生运行仍需对应平台验收。
- 请求次数保护：每次 `Agent.run_stream_events()` 显式传入
  `UsageLimits(request_limit=1000)`，避免长编码任务撞上 SDK 默认 50 次上限，同时保留循环失控保护。
- 工具纠错：`Agent` 使用 `retries={"tools": 3, "output": 1}`，允许模型修正 Harness 工具的
  参数类型错误，同时保持最终输出校验的默认重试强度。
- Coder shell：`danger-full-access` 向 SDK 传空命令白名单，允许任意命令；`workspace-write` 和
  `read-only` 保留 `PYDANTIC_AI_CODER_COMMANDS` 白名单，前者额外允许 `cd`。命令从项目根启动；
  受限模式可使用 `yarn --cwd apps/web ...` 或 `uv --project apps/daemon ...`，不通过 shell
  包装器绕过白名单。完全权限只放开命令策略，不安装可执行文件或保证宿主 PATH 中存在它。
  `WorkStepCoder` 将 Shell 的
  命令策略拒绝转换为普通模型可见工具结果，不消耗 `run_command` 的工具重试预算；参数 schema
  错误等真正需要模型修正的调用仍使用上述 3 次重试限制。
- `compacted` 事件：本轮压缩接收（receipt）在 run 结束后经 `open_receipt_scope` /
  `drain_receipts` 排空，映射为 `InternalEvent("compacted", {"summary": ...})`
  （`acp_events` 已声明 `compacted`，见 5.2）。

关键参考：https://pydantic.dev/docs/ai/harness/compaction/ ；能力类位于
`pydantic_ai_harness.compaction` / `pydantic_ai_harness.step_persistence`。

### 4.8 引擎自行声明的权限与输入策略

权限选择由引擎拥有。`EngineConfigField(category="mode")` 声明原生权限配置，支持 select/checkbox 及多个字段（例如沙箱与审批策略分开）。`BaseLLMEngine.permission_config_options()` 输出 ACP configOptions 形状的 `id/name/description/type/currentValue/options`，目录 API 的 `permission_config_options` 仅公开非敏感权限字段；Web 依据声明展示，不按引擎 ID 或固定五档推断。没有声明时只使用引擎默认，不补造模式。

空选择表示跟随已保存的引擎配置，没有保存时用引擎原生默认；新步骤／审核配置不预填权限快照，已有明确覆盖继续保留；明确的原生 `default` 值仍是覆盖。会话选择复用权限文本字段，使用 `native-permissions:v1:` 加 `{"engine":"引擎ID","values":{"权限字段":"原生值"}}`，绑定引擎、校验字段与枚举，不能注入认证、供应商等其他配置。`run_engine_turn` 合并配置、明确覆盖、计划限制；每轮也传递空选择以清除复用实例的旧策略。切换引擎、跨引擎接力／分叉清除旧覆盖；同引擎可继承。运行中的原生命令不能追溯撤销；不支持热切换的适配器在下一轮应用配置。

`EnginePermissionPolicy` 保留旧五档的适配器映射和计划／审批声明，只用于历史读取兼容；新菜单不生成旧五档。旧 Pydantic `read-only` 仍硬拒绝写入与 Shell，不能解释成官方可批准写入。原生 `auto` 表示引擎自行判断；引擎升级为人工审批的请求不能被公共 ACP 层再次按名称自动批准。明确拒绝保持优先，提问表单始终由用户回答。

自定义引擎的 schema/category 经 `custom_worker.describe` 和安装元数据传递，proxy 重建同一声明。旧元数据没有 category 时继续可发现、选择和运行；新选项在重新 inspect/validate/register 后出现。新进程不得因未安装可选 SDK 而无法读取目录；SDK 仅执行时延迟导入。回归入口为 `test_native_permission_config.py`（全部引擎冷加载、原生覆盖、Pydantic 真实工具审批）、`test_custom_engines.py::test_native_permissions_survive_custom_worker_and_daemon_restart`（注册后新进程执行）、`test_engine_interactions.py`，Web `enginePermissions.test.ts` 与 `chatInputPermissions.test.tsx`。

技能策略改由适配器 `SKILL_POLICY` / `skill_policy` 声明，默认 unsupported；手动压缩由 `SUPPORTS_MANUAL_COMPACTION` / `supports_manual_compaction` 同时控制菜单和执行入口。默认沿用 ACP 命令入口，不具备能力的适配器必须关闭。自定义引擎均通过元数据传递上述声明。公共事件翻译、审批交互注册表、配置 schema、消息历史、图片、实时插入、会话恢复／分叉和 MCP 协议继续复用，不复制成每个引擎各一份。

回归：`tests/test_engine_permission_policy.py` 使用实际隔离 worker 验证自定义原生字段映射、计划限制优先、缺声明失败、默认审批以及技能／压缩声明；`test_engine_interactions.py` 与 `test_assistant_engine_invocation.py` 验证显式 ask 覆盖默认自动审批、用户问答不自动回答。Web `tests/chatInputPermissions.test.tsx` 覆盖引擎默认值及五个宽度的权限菜单筛选。

服务档位改由 `SUPPORTS_SERVICE_TIER` / `supports_service_tier` 声明；助手统一入口只向支持的引擎注入本轮 `service_tier`，目录与 Web 配置菜单使用同一能力。首轮持久化前接受宿主分配会话 ID 的引擎声明 `SUPPORTS_HOST_SESSION_IDS` / `supports_host_session_ids`，任务消息层按此能力预分配并写入恢复日志。两者默认关闭，均通过自定义 worker 元数据传递，不按引擎名称判断。历史回放中的 Codex 格式转换继续仅兼容既有数据。

当前内置权限接入边界：

| 引擎 | 原生权限配置 | 执行边界 |
| --- | --- | --- |
| Codex CLI | sandbox_mode、approval_policy | 原生沙箱与审批独立配置；空值沿用 Codex 配置；`danger-full-access` 沙箱由审批桥自动放行残余申请（`never`／`deny_all` 仍拒绝） |
| Codex SDK | sandbox、approval_mode | auto_review 由原生审查决定，deny_all 禁止提权审批，不表示禁止所有工具；`danger-full-access` 沙箱由审批桥自动放行残余申请 |
| Claude CLI／Claude Agent SDK | permission_mode | manual（SDK 转 default）、acceptEdits、plan、auto、dontAsk、bypassPermissions，按适配器 schema 展示 |
| Qoder SDK | permission_mode | 使用其 SDK 自身枚举 |
| CodeBuddy | permission_mode | 使用 CLI 声明的六种模式，每轮通过 ACP `session/set_config_option` 设置 `mode`。计划开关优先，设置模式失败时结束本轮。`bypassPermissions` 同时由审批桥自动放行残余申请。 |
| OpenCode | permission_mode | allow／ask／deny，控制已接入的工具审批，不提供宿主目录沙箱 |
| Pydantic AI | permission_mode | 仅官方 full／auto／read-only，不展示兼容模式 |
| Grok Build | permission_mode、sandbox | 启动 `agent stdio` 前传入原生参数。沙箱在引擎设置维护，会话／步骤可覆盖权限模式，跳过权限检查须在引擎设置确认。计划开关覆盖本轮权限模式，启动参数变化时用新进程恢复原会话。`bypassPermissions` 同时由审批桥自动放行残余申请。非空工具允许／拒绝规则在保存和运行前报错，原因及实测范围见[引擎运行时管理](engine-runtime-management.md#grok-build-本机接入)。 |
| Hermes／Cursor／OpenClaw／DeepSeek Harness | 当前没有可静态声明的原生权限字段 | 继续原生默认和既有审批通道，不生成虚构的模式 |

Pydantic 使用官方 Harness `Permissions` 与 deferred handler：full 直接执行、auto 对风险命令请求批准、read-only 对写入和命令请求批准。官方审批通过 ACP 请求交给用户。WorkStep 业务工具与连接器继续走自身审批；计划模式硬只读优先，子代理共享策略。文件工具根目录限制独立于审批；命令没有新增操作系统沙箱。旧会话保存的五档覆盖继续按旧读法执行；旧全局 sandbox 配置和此前保存的 legacy 选择内部转换为三种原生模式（只读→read-only、工作区→auto、完全访问→full），不再展示旧字段。聊天菜单中 Codex CLI／SDK 只发布沙箱权限这一个单选字段（只读／工作区写入／完全访问），另有跟随引擎的空覆盖；审批保持引擎设置，不在聊天权限菜单里同时选择。旧保存的审批覆盖仍可读取，新选择只保存当前可见字段，避免留下旧的隐藏覆盖。名称与短说明由前端 enginePermission 词典呈现，底层原生值保持不变。权限展示不请求单独接口；模型列表按引擎／供应商／项目缓存并合并并发读取，配置失效后旧请求不能回填缓存。

上述检查为本仓库的离线接入验收，不等同于每家服务商、每个平台的真实模型端到端验收。

## 5. `InternalEvent` 协议（ACP 词汇）

所有下游协议必须转换成以下统一事件。**引擎内容事件直接采用 ACP session update 词汇**（见 `engines/core/events.py` 的 `ACP_CONTENT_EVENT_TYPES`），编排事件（`status` / `session_started` / `live_message` / `error` 等）与非 ACP 词汇共存于 `InternalEvent`；对外由 `agui.py` 统一翻译为 AG-UI。

### 5.1 引擎内容事件（ACP 词汇）

| 事件 | 必要字段 | 用途 |
|---|---|---|
| `agent_message_chunk` | `content.text` | 助手正文增量，会拼接到最终消息。 |
| `agent_thought_chunk` | `content.text` | 思考或推理过程，显示在可折叠执行记录中。 |
| `user_message_chunk` | `content.text` | 用户消息分片（ACP 原生回显；其他传输无来源可不产出）。 |
| `tool_call` | `tool_call_id`、`title`、`raw_input` | 工具调用开始（完整快照）；`kind`（`read`/`edit`/`execute`/`other`）可选。 |
| `tool_call_update` | `tool_call_id`、`status` | 工具进度 / 结果：`status` ∈ `pending` / `in_progress` / `completed` / `failed`；`raw_input` 为参数增量（实时专用，不持久化），`raw_output` 为结果。 |
| `plan` | `entries` | ACP v1 stable 执行计划完整快照；每项为 `content`、`priority`、`status`。 |
| `plan_update` / `plan_removed` | `id` 等 | 计划增量 / 删除（ACP 原生）；其他传输无来源可不产出。 |
| `usage_update` | token 字段 | 上下文用量 + Token 统计 + 可选 `cost`（见 5.2）。 |
| `session_info_update` / `available_commands_update` / `config_option_update` / `current_mode_update` / `mcp_message` / `elicitation_completed` | 视字段 | ACP 原生会话 / 命令 / 配置 / 模式 / MCP / elicitation 完成通知；其他传输无来源不产出。 |
| `acp_raw` | 原样 | 未知 ACP update 透传，禁止静默丢弃（`_map_notification` 兜底）。 |

#### 小正文（commentary）分级

助手正文分两级，由 `agent_message_chunk` 的 `data.phase` 区分，构建时统一用 `agent_message_chunk(text, phase=..., source_item_id=...)`：

| phase | 含义 | 前端去向 |
|---|---|---|
| `commentary` | 工具调用前后的过程叙述（「我先读取文件」「正在核对」） | 不进正文，进入执行记录 / 数字人进度播报面板 |
| `final_answer` | 面向用户的最终答案 | 拼接进正文 `content`，数字人 TTS 朗读 |

- 只有 `commentary` / `final_answer` 两个合法取值（`engines/core/events.py::agent_message_chunk` 只写入这两个值）；没有证据表明是过程叙述时**省略 `phase`**，不要伪造。
- `source_item_id`（来自 ACP `messageId`）用于把同一条消息的多个 delta 归为一组。下游按它去重、合并和续播，同组 delta 必须携带稳定且唯一的 ID；无原生 `messageId` 的流可省略，保持原样透传。
- `engines/core/events.py::is_commentary` 只认 `phase == "commentary"`。下游据此做历史持久化、任务完成判定和渠道推送，不得把答案误判为过程文字；只发最终完整消息的引擎也不得用思考或工具记录冒充正文。

分级的判定与实时发射：

- 一轮里**除最后一条外的助手消息**是过程叙述，最后一条是答案。原生协议自带 `phase` / `_meta` 时以原生标记为准（如 Codex SDK 的 `item.phase`）；协议从不报相位的新旧自定义模型（如 Codex 第三方 Provider 模型）按无相位传输兜底，见 `docs/code-map/engines.md` 的 Codex SDK 条目。
- 传输不带 phase（如 CodeBuddy ACP、Qoder SDK）时，用 `UnphasedMessageClassifier` 或等价逻辑在消息边界收口：新 `messageId`、`tool_call` / `tool_call_update` 到达即把上一条标为 `commentary`；`status(done/stopped)`、`error`、`live_message(delivered)` 之前把最后一条标为 `final_answer`。
- **实时优先**：完整句子一到达句读边界（`。！？!?；;` 与换行）就立即作为 `final_answer` 发出，让数字人 TTS 边生成边播，不等 `status(done)`；未收尾的尾巴保留到下一边界按已确定的 phase 收口。代价是已发射的句子无法事后改判为 `commentary`。
- **相位在发射前确定**：前端按 chunk 读 `phase`、不做回溯重分类，禁止先把整段正文发出去、事后再补发相位修正事件。
- 音频播放侧：正文一开始出现即丢弃待播的 commentary 并取消尚未发声的合成（见 `apps/web/src/components/digital-person/DigitalPersonSpeech.tsx`），因此过程叙述必须出现在答案正文之前，不能交错。

各引擎的具体口径（哪些引擎可实时分级、哪些只有单条消息）记录在 `docs/code-map/engines.md`，不在此维护易漂移的清单。

### 5.2 编排事件（所有引擎）

| 事件 | 必要字段 | 用途 |
|---|---|---|
| `status` | `status` | `initializing`、`running`、`done`、`cancelled` 等生命周期状态。 |
| `session_started` | `session_id` | 本次运行的会话标识。**所有引擎必须产出**（真实会话 ID，或本次运行生成的 UUID）；支持恢复的引擎用它做 Session 复用。 |
| `live_message` | `message_id`、`status` | 执行中补充消息的送达状态（`delivered` / `error`）。`delivered` 必须在替换或追加回复产出任何正文/工具事件**之前**发射（会话层据此先封口旧回复、切出新气泡），且不得在消费插入消息后以 `status=stopped` 短路结束。ACP 原生引擎默认 `LIVE_INTERRUPT_ON_MESSAGE=False`（等整轮结束追发）；已验证 `session/cancel` 重发的引擎声明 `LIVE_INTERRUPT_ON_MESSAGE=True`（存在 CLI cancel barrier 时另设 `LIVE_CANCEL_COOLDOWN_SECONDS`）。 |
| `interaction_request` | `interaction_id`、`method` | 暂停执行并请求用户确认或输入；载荷采用 ACP `session/request_permission` 或 `elicitation/create` 形状。 |
| `interaction_response` | `interaction_id`、`method`、`response` | 用户响应已送回引擎；与请求一起持久化，供消息历史恢复交互状态。 |
| `subagent` | `task_id`、`status`、`stage` | 所有引擎共用的子代理生命周期。可选 `agent_name`（短名称）、`agent_path`（层级标识，非磁盘路径）、`prompt`（真实委派输入）、`started_at/ended_at`（Unix 毫秒）、`result`（最终输出）；兼容 `description/summary/usage/tool_use_id` 和嵌套 `event`。`status` 为 `pending/running/paused/completed/failed/stopped/killed`，`stage` 保留原生阶段。适配器自行使用原生事件、工具输入、回调或异步子线程查询提取字段；未知字段缺省，不拼造提示词或完成结果。`AcpEngineBase.normalize_event` 的共享 tracker 记录已观察到的生命周期时间并冻结终态，晚到结果不延长耗时。独立于 `plan` 展示，对外统一转换为 `CUSTOM workstep.subagent`。 |
| `compacted` | `summary`（可选） | 引擎上下文已自动压缩（Claude `compacted`/`compact_boundary`、Codex `thread/compacted`、Qoder `compact_boundary`、Pydantic AI harness `TieredCompaction` 接收）；`summary` 为压缩摘要。 |
| `engine_state` | `state` | 进程内引擎可序列化的恢复状态；仅支持该能力的引擎产出（Pydantic AI `report_engine_state`）。 |
| `error` | `message` | 可展示的错误；可附加 `detail`、`stderr`。 |
| `a2ui` | `payload` | A2UI 结构化载荷（前端按 messageId 追加）。 |

这是所有 LLM 引擎适配器的强制协议，不是可选增强：

- 下游提供正文增量时，必须映射为 `agent_message_chunk`。
- 下游提供 reasoning、thinking、analysis 或 thought 内容时，必须映射为 `agent_thought_chunk`，禁止混入正文或静默丢弃。
- 下游发起工具调用时，必须在工具开始执行前映射为 `tool_call`；参数分片可额外映射为 `tool_call_update(status=in_progress, raw_input=...)`。
- 适配器或 Agent 实际执行工具时，必须在执行结束后映射为 `tool_call_update`（`completed` / `failed`），并保持相同的 `tool_call_id`。
- 引擎发布执行计划时必须映射为 `plan`；这是当前 LLM run 的展示状态，不得修改 WorkStep 工作流 DAG。
- 引擎产生子代理 / 后台任务生命周期事件（如 Claude/Qoder 的 `task_started` / `task_progress` / `task_updated` / `task_notification`）时必须映射为 `subagent`，不得因子代理状态生成 `plan`。
- 协议没有独立子代理事件、且无任何子代理语义来源时，委托类工具调用（`Task` / `spawnAgent` 等）保持为 `tool_call` / `tool_call_update`；不要将委托提示词当作计划条目，也不要伪造 `subagent` 事件。Codex 的原生协作快照可以映射为 `subagent`。
- 有委托语义来源（`Task` / `task` / `spawnAgent` / `background` 工具、child session、可恢复 `task_id` 句柄）时必须提升为 `subagent`（原工具事件嵌 `data.event`，`stage` 保留原始帧，`status` 用语义状态）；如 OpenCode 的 `task` 工具创建 child session 即属此类，不得降级为普通 `tool_call`。
- Provider 没有返回思考内容，或当前模式没有工具能力时，可以不产生对应事件，但不得伪造思考、工具调用或工具结果。
- 只提供最终完整消息的协议也必须完成相同映射，只是无法承诺增量实时性；引擎说明和测试中必须明确该降级（如 OpenClaw 一次性信封只产出单个 `agent_message_chunk`）。

推荐使用 `engines/core/events.py` 的构建辅助函数，保证字段形状统一：

```python
yield InternalEvent("status", {"status": "running"})
yield agent_thought_chunk("正在分析任务")            # → {"type":"agent_thought_chunk","data":{"content":{"text":"..."}}}
yield tool_call_event("tool-1", "Read", kind="read", raw_input={"file_path": "README.md"})
yield tool_call_update_event("tool-1", "completed", raw_output="...")
yield agent_message_chunk("任务已完成")
yield usage_update_event({
    "input_tokens": 100,
    "output_tokens": 20,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 30,
    "total_tokens": 120,
})
yield InternalEvent("status", {"status": "done"})
```

### 5.3 Token 规范化

优先使用 `normalize_token_usage()`，统一 Provider 的不同字段名称。至少提供：

- `input_tokens`
- `output_tokens`
- `cache_creation_input_tokens`
- `cache_read_input_tokens`
- `total_tokens`

没有真实数据时填 `0`，禁止伪造估算值。`usage_update` 应在消息完成前产出，前端只在完成后展示统计。

缓存口径与自定义引擎相同：原生协议的输入若不含缓存读取／写入（如 Tau、OpenCode、Antigravity 分别计数），适配器必须显式传布尔值 `cache_input_included: False`，不能依赖 `normalize_token_usage()` 的默认值 `True`；输入已含缓存时才用 `True`。消息页脚、`services/usage_accounting.py` 与统计报表按此标记选择缓存率分母和成本口径，漏标会把缓存读取算进普通输入分母，导致缓存率虚高至 100% 且新鲜输入按 0 计费。完整字段约束与验收要求见自定义引擎契约[Token 与缓存用量口径](../apps/daemon/data/skills/workstep-cli/references/custom-engine-contract.md#token-与缓存用量口径)；各内置引擎的口径记录在 `docs/code-map/engines.md`。

#### 累计用量与当前上下文快照

`usage_update` 同时承载 Token/费用统计和上下文快照，适配器必须先区分两者的时间语义：

| 类型 | 典型来源 | 是否可携带 `size` | 压缩后表现 |
|---|---|---|---|
| 当前上下文快照 | ACP `usage_update.used/size`、Codex SDK `token_usage.last`、Claude SDK `get_context_usage()` | 可以 | `used` 可以下降 |
| 单次模型请求 usage | Claude assistant message usage 等 | 仅在已知该请求的窗口时可以 | 压缩后下一次请求会变小 |
| 会话/运行累计 usage | Claude `ResultMessage.usage`、Codex SDK `token_usage.total`、账单合计 | **禁止** | 单调增长，压缩不会清零 |

强制不变量：

- `size` 是“这条事件可用于计算上下文百分比”的语义标记，不是普通的模型元数据。
- 不得给累计 usage 补默认窗口；否则多轮合计会被误报为 `100%`，并在压缩后仍不下降。
- 缓存创建/读取 Token 只能在**单次请求快照**中加入当前上下文；禁止对会话累计缓存 Token 求和后当作当前上下文。
- Provider 只给累计用量时，仍应上报 Token/费用，但省略 `size`；前端将不显示不可信的百分比。
- 前端必须忽略快照自身 `used > size` 的不可能历史数据，但仍可在合法快照之后叠加未被快照覆盖的流式事件估算。
- `compacted` 只表示引擎确实发生压缩，不得人工清零累计 usage 或伪造新快照。

当前引擎口径：

- Claude Agent SDK：优先使用 `get_context_usage()` 的 `totalTokens/rawMaxTokens`；旧版本或控制请求不可用时，回退到 assistant message 的单次 usage。
- Claude Code CLI：使用 assistant message 的单次 usage，未上报窗口时按 WorkStep 的 Claude 默认 `256000`；`result.usage` 仅用于累计 Token/费用。
- Codex SDK：仅 `token_usage.last` 可与 `model_context_window` 组成快照；降级到 `token_usage.total` 时必须省略 `size`。
- ACP/Hermes：直接使用协议原生 `used/size`。
- Pydantic AI：从压缩后的当前消息历史估算 `used`，窗口由实际模型解析；这与 run 累计 usage 分开。
- Codex CLI、Qoder SDK、DeepSeek Harness、OpenClaw：当前只有 Token 统计时不补 `size`，直到接入可验证的当前快照来源。

数字中枢会话以 `usage_update.data.context_snapshot` 标记可靠样本。Codex SDK 使用 `last.total_tokens/model_context_window`，Claude Agent SDK 使用 `get_context_usage()` 返回的 `totalTokens/rawMaxTokens`，原生 ACP 与 Hermes 使用协议的 `used/size`。累计用量、Claude 单次请求的窗口降级值和 Pydantic AI 的历史估算仅用于现有统计。缺少实测占用或实际窗口的样本不参与 60% 判定。

`ChatSessionModule` 按事件顺序读取已完成回合的样本，首次达到 60% 后，下一次模型回合重新发送从档案组装的完整系统提示词。同一原生线程内持续高位只触发一次，刷新随成功回合确认。收到 `compacted` 时重置阈值并排定一次刷新，供有压缩事件但缺少可靠比例的引擎使用。上下文重置或原生线程重建时重读档案、重新计量。没有用量和压缩信号的引擎沿用新线程初始化与档案内容变更时的提示送达路径。

Codex SDK 的 [`thread/inject_items` 协议](https://learn.chatgpt.com/docs/app-server#inject-items-into-a-thread) 只追加模型历史。数字中枢在长期记忆增改、清空或打开缺少记忆指纹的旧线程时，沿用 WorkStep 会话 ID 和可见对话，通过既有会话重建路径启动原生线程。重建输入取自 WorkStep 可见对话与本轮指令，旧线程保存的开发者指令、原生工具状态和压缩摘要不参与重放。用户或助手在可见对话里引用的正文仍作为对话记录保留。重放前，Codex SDK 必须核对旧线程和新线程返回的原生 `modelProvider`，两者一致才发送可见对话。供应商冲突或读取失败时沿用供应商智能交接。待重建时，`/compact`、`/goal` 及目标模式会要求先发送普通消息。用量刷新与压缩刷新继续沿用当前原生线程。真实请求验证见 `tests/test_digital_person_codex_requests.py`。

新引擎的契约测试必须同时覆盖：当前快照能输出 `used/size`；累计 usage 即使超过窗口也不含 `size`；压缩后保留 Token/费用累计，但百分比跟随新的当前快照。

金额（`usage_update.data.cost`，`{amount, currency}`）来自各引擎提供方的账单字段：Claude Agent SDK / Claude Code CLI 的 `total_cost_usd`、Pydantic AI 的 `RunUsage.cost`（内置模型定价）、ACP/Hermes 的 cost 字段；Codex CLI / Codex SDK / OpenAI 风格 API 的 usage 不含金额，需要按模型定价表自行计算。`used` / `size`（上下文窗口用量）只能来自已确认的当前快照；只有适配器明确记录的窗口默认值可作降级，且绝不得与累计 usage 组合。

### 5.4 实时流要求

- CLI 支持 partial/delta 协议时必须开启。
- 如果同时收到增量事件和完整消息事件，只能选择一种作为正文来源，避免重复文本。
- 工具参数可能分片到达，应累计到完整后再产出 `tool_call`，或经 `tool_call_update(status=in_progress, raw_input=...)` 增量上报。
- 长时间只有思考或工具调用时，仍应持续产出对应事件，保证界面不是空白。
- 事件 `data` 应保持 JSON 可编码，不要放进程对象、异常实例或文件句柄。

### 5.5 Agent 事件流要求

使用 Agent SDK 时，禁止为了方便只消费最终正文流。如果 SDK 同时提供正文、思考、工具调用和工具结果事件，适配器必须使用完整事件流接口。

例如 Pydantic AI 必须使用 `Agent.run_stream_events()`，并至少映射：

| Pydantic AI 事件 | WorkStep 事件 |
|---|---|
| `PartStartEvent(TextPart)` / `PartDeltaEvent(TextPartDelta)` | `agent_message_chunk` |
| `PartStartEvent(ThinkingPart)` / `PartDeltaEvent(ThinkingPartDelta)` | `agent_thought_chunk` |
| `FunctionToolCallEvent` | `tool_call` |
| `FunctionToolResultEvent` | `tool_call_update` |
| `AgentRunResultEvent.result.usage()` | `usage_update` |

启用 harness 时（见 4.7），`run_stream_events` 传 `conversation_id=session_id`，种子历史优先从
`.workstep/harness_runs.db` 最近一个有快照的 run 恢复（无快照回退 `message_history`），并传
`UsageLimits(request_limit=1000)`；压缩接收经 `drain_receipts` 排空后映射为 `compacted` 事件。

预算耗尽（`UsageLimitExceeded`）不是瞬时故障：`_execution_retry_delays` 对它返回 `()`，因为重试会以
全新的 `UsageLimits` 重开一轮，等于静默把上限和账单翻倍后再以同样方式失败。会话本身仍可恢复，
用户再发一条消息即可继续。同时引擎会把本轮最后一段旁白补发为 `phase="final_answer"` 的
`agent_message_chunk`——工具调用早已把缓冲文本降级进思考通道，且预算在下一请求前检查，异常发生时
`pending` 已空，只刷缓冲区拿不回任何正文；不补发则落库消息体只剩「（生成失败：…）」占位，整轮工作
在界面上只以"思考"形式存在。

Claude Agent SDK 通过顶层 `query(prompt=..., options=ClaudeAgentOptions(...))` 驱动，`options.cli_path` 指定 `claude` 二进制，逐条产出消息，映射关系：

| Claude Agent SDK 消息 | WorkStep 事件 |
|---|---|
| `system`（`subtype=init`） | `status: initializing` + `session_started` |
| `system`（`subtype=error`） | `error` |
| `system`（`compact*`） | `compacted` |
| `StreamEvent.content_block_delta.text_delta` | `agent_message_chunk` |
| `StreamEvent.content_block_delta.thinking_delta` | `agent_thought_chunk` |
| `StreamEvent.content_block_delta.input_json_delta` | `tool_call_update(status=in_progress, raw_input=...)` |
| `assistant` 的 `text` block | `agent_message_chunk` |
| `assistant` 的 `thinking` block | `agent_thought_chunk` |
| `assistant` 的 `tool_use` block | `tool_call` |
| `user` 的 `tool_result` block | `tool_call_update` |
| `result` | `usage_update`，随后 `status: done` 或 `error` |

适配器必须设置 `include_partial_messages=True`。`result` 消息只在流式消息未产出正文时回退到 `result.output`，最终 `AssistantMessage` 也不得重复已经由 `StreamEvent` 发送的正文或思考；`result.usage` 经 `normalize_token_usage()` 规范化，`total_cost_usd` 附加为 `usage_update.data.cost`，`session_id` 附加为 `usage_update.data.session_id`。

`PartEndEvent` 中的完整内容不得在已经发送增量后再次发送，否则会造成正文或思考内容重复。工具参数和工具结果必须经过 JSON 安全转换后再写入事件总线。

### 5.6 执行计划快照

所有 Adapter 通过 Base 的 `normalize_event()` seam 暴露 ACP stable Plan：

```json
{
  "type": "plan",
  "data": {
    "entries": [
      {"content": "实现功能", "priority": "high", "status": "in_progress"},
      {"content": "运行测试", "priority": "medium", "status": "pending"}
    ],
    "explanation": "可选说明"
  }
}
```

- `priority` 只允许 `high` / `medium` / `low`，缺失时归一为 `medium`。
- `status` 只允许 `pending` / `in_progress` / `completed`。
- 每个事件都是完整快照；消息组件使用最新快照整体替换，不能按数组位置自行 patch。
- ACP/Hermes 的 `schema.Plan` 直接映射；Codex 的 `turn/plan/updated` 转换状态大小写；Claude/Qoder 的 `TodoWrite` 或 `TaskCreate` / `TaskUpdate` / `TaskList` 由 Base 聚合为快照。
- Pydantic AI 注册公共 `update_plan` 工具，多步骤任务开始或状态变化时由模型调用。
- 不具备专用 Plan 事件、但会发标准任务工具调用的 Adapter，也会自动获得相同能力。

## 6. 生命周期和异常处理

推荐生命周期：

```text
配置验证
  → initializing
  → 创建进程/连接
  → session_started（所有引擎必须产出）
  → running
  → agent_message_chunk / agent_thought_chunk / tool_call / tool_call_update
  → usage_update（可选）
  → done
  → 清理资源
```

异常规则：

| 场景 | 引擎行为 |
|---|---|
| 二进制不存在 | `is_installed()` 返回 `False`；若运行时发现则产出 `error`。 |
| 配置或权限未确认 | `is_configured()` 返回 `False`，或在 `spawn()` 开始时产出明确错误。 |
| 子进程非零退出 | 产出 `error`，包含退出码和经过限制的 stderr。 |
| HTTP 4xx/5xx | 产出可读 `error`，不要泄露 API Key。 |
| 输出不是合法协议 | 记录受限日志；若无法继续，应产出 `error`。 |
| 运行超时 | 停止进程/请求并产出超时错误。 |
| 用户取消 | `stop()` 终止执行，释放资源，不得遗留子进程。 |
| Adapter 内部异常 | 捕获、记录堆栈，并向上游产出简洁错误。 |

注意：当前工作流层尚未提供统一的长时间无响应 watchdog。新引擎应在自身网络请求、握手和退出等待上配置超时。

## 7. 会话恢复与交互

### 7.1 会话恢复

所有引擎（含无状态引擎）首次产出 `session_started`，携带本次运行的会话标识：

- 有原生会话的引擎上报真实会话 ID（如 Codex `thread.started.thread_id`、ACP `session_id`、Claude JSONL `session_id`）。
- 无状态引擎（Pydantic AI）生成本次运行 UUID；OpenClaw 优先采用 `agent exec --json` 信封的 `sessionId`，缺失时生成 UUID。
- OpenClaw 使用官方稳定的 `agent exec --json` 一次性信封，不提供 Token delta，也不声明恢复能力；适配器在信封完成后产出单个 `agent_message_chunk`，这是明确的协议降级。
- Codex CLI 上报 `thread.started.thread_id`（真实会话 ID），支持经 `codex exec resume <id> <prompt>` 恢复，因此 `supports_resume = True`、`supports_sessions = True`。

Codex CLI 的执行中插入消息（`live_message_queue`）不写入进程，而是由引擎在 `spawn` 内终止当前 `codex exec` 进程，再用插入消息作为提示词 `codex exec resume <thread_id> <消息>` 重启同一会话：`thread.started` 之后插入的每条消息都会开启新的响应段，并沿用原会话上下文，因此 `supports_live_stage_message = True`（`send_live_stage_message` 仍返回 `False`，直接注入不可用）。

支持恢复时：

1. 首次建立会话后产出 `session_started`。
2. `supports_resume` 返回 `True`；有原生会话存储的引擎同时 `supports_sessions = True` 并实现 3.3 的会话方法。
3. `build_resume_params(session_id)` 返回调用 `spawn()` 所需参数。
4. 收到 `session_id` 时使用原生恢复协议，不能悄悄新建无上下文会话。
5. 恢复失败时产出明确错误，不应无提示降级为新会话。
6. `usage_update` 事件可携带 `session_id` 复述会话标识（Claude Agent SDK、Qoder SDK），供错过 `session_started` 的场景兜底。

同一引擎切换模型、快速模型或视觉模型时保留原生会话。任务协调同时跟随默认引擎和供应商时，下一条消息发现有效配置变化会自动交接。新原生会话使用重置边界内的可见历史和项目记忆，成功后更新引擎、供应商和会话状态。普通聊天、步骤执行和任务协调的显式配置按各自的供应商校验处理冲突。聊天和步骤的智能交接沿用项目内的交接日志，确认只对当次选中的目标供应商有效。Codex SDK 报告原生供应商冲突时也提示交接，原生会话缺失的历史重建仅适用于已知未换供应商的会话。

### 7.2 执行中交互

WorkStep 后台通过 `core/interaction_policy.py` 和 `AcpEngineBase.request_interaction` 兜底处理授权。适配器读取全局配置并合并本次 `config_overrides` 后，调用 `configure_interaction_policy(effective_config)`；不得只读取全局默认值。助手通过共用 `run_engine_turn` 传入的显式 `permission_mode` 优先，具体覆盖语义由引擎适配器决定。Codex SDK 使用默认自动审批或显式选择 `auto_review` 时自动同意 MCP 无字段确认，任务、步骤或会话的通用 `ask` 也沿用该引擎设置，命令与文件审批仍由原生审查处理。Codex CLI 的 `full-auto`/`never`、Claude/Qoder 的 `auto`/`bypassPermissions`、OpenCode 的 `allow` 映射为后台自动确认；明确拒绝模式返回拒绝。未识别或局部授权模式不推断为全部允许。原生 ACP 客户端使用实际生效的权限模式，并复用相同空表单判断。

**全权限自动应答规范（所有引擎必须遵守）**：用户为引擎开到其最大权限（Claude／Qoder／Antigravity／CodeBuddy／Grok Build 的 `bypassPermissions`，Codex CLI／SDK 的 `danger-full-access` 沙箱，OpenCode／Tau 的 `allow`，Pydantic AI 的 `full`）后，即使底层原生引擎仍发来权限申请，WorkStep 审批桥也必须自动批准，不得弹窗等待。适配器须在 `PERMISSION_POLICY` 声明：`consent_values` 把最大权限值映射为 `True`；最大权限不由 `consent_key` 表达（如 Codex 的沙箱与审批策略分字段）时用 `full_access={字段: 值}`，匹配即视为 `True`。优先级：明确拒绝（`False`，含 `deny`／`dontAsk`／`never`／`deny_all`）与计划模式始终高于全权限；`auto`／`default` 等由原生判断的模式保持 `None`，不由 WorkStep 代批。新增引擎若接入审批回调，必须声明最大权限映射并在 `tests/test_engine_permission_policy.py` 的 `FULL_ACCESS_CONFIG` 登记；确无审批桥的引擎列入 `NO_PROMPT_ENGINES` 并保持 `supports_tool_approval=False`，不得发出权限申请。自动放行选项依次取 `allow_always`／`allow_once`，再取任意 `allow*` 类型，不能因选项命名不同而取消请求。**例外（不得代答）**：带输入字段的表单与 `ask_user` 提问，以及 URL 类交互（登录、账号／风控验证，如 Antigravity 的 `Verification Required`），始终交给用户。

自动处理仅适用于工具权限请求和无字段、无额外约束的确认表单；选择账号、文本/多选问题、URL 登录交互仍交给用户。自动响应在创建人工等待前直接返回，不伪造用户回答，也不保存为永久授权。没有原生交互回调的引擎不能仅靠此机制新增审批能力。

所有引擎统一通过 `interaction_request` / `interaction_response` 暴露执行中交互，不把 Claude、Codex、ACP 或 SDK 的私有事件泄漏到前端：

- 权限确认使用 ACP `session/request_permission`：请求带完整 `tool_call` 和 `options`，响应必须返回用户实际选择的 `option_id`，不得默认选择第一个允许项。
- 询问用户使用 ACP `elicitation/create` form：`requested_schema` 为 JSON Schema object，支持单选、多选、文本、数字和布尔输入；响应使用 `accept` / `decline` / `cancel`。
- 多选字段使用 `type: "array"`，具名选项放在 `items.anyOf`，普通字符串选项放在 `items.enum`；提交后保留数组。前端兼容历史 `items.oneOf`，新适配器应发标准格式。ACP SDK 的 schema 必须以 `by_alias=True` 序列化，保留 `anyOf` / `oneOf` / `minItems` 等 JSON Schema 字段名，不能变成 Python 字段名。
- Claude Code / Claude Agent SDK 的 `AskUserQuestion`、Qoder 的 elicitation 及其它 `ask_user` 别名，由 Base 层转换为上述 form。
- Codex SDK 的 `mcpServer/elicitation/request` form 复用同一个表单和响应 broker，原样保留多选 schema；`item/tool/requestUserInput` 按原生问题 ID 映射字段，响应转换回 `answers[id].answers`。SDK reader 线程等待用户时不得阻塞事件循环，超时须取消挂起请求。当前 Codex 异步问题只有 `title/options`，没有多选标记，继续按单选展示，不能因答案结构是数组而推断题目允许多选。
- 接入以原生入口为准：Hermes / OpenCode 的 ACP 表单、Claude 的 `multiSelect`、Qoder 的表单和 Pydantic AI 的 `multiple` 均共用 `InteractionPrompt`。Codex CLI 的 exec、OpenClaw 的一次性 exec，以及当前未暴露提问回调的 Cursor / DeepSeek 传输，不得伪造暂停或声明已支持原生多选。
- 进程内 Agent 调用 `request_interaction(event, publish)` 后必须停在原工具协程，直到 `respond_interaction(...)` 解析同一个 `interaction_id`。Pydantic AI 的 `ask_user`、`write_file`、`edit_file` 都走该通道。
- 非 ACP 原生传输适配器的 `request_permission` 会在 `request_interaction` 中登记到基类 pending 审批注册表，上层 `approve_tool` / `approve_tool_option` 可直接写回决定；引擎只需调用 `request_interaction`，不要重复实现审批通道。
- 工作流层先注册等待项，再发布请求，并在等待期间持久化请求；响应后追加 `interaction_response`，刷新页面仍能显示同一张交互卡片。
- `AssistantRuntime` 和任务协程在等待交互时不阻塞其他步骤执行；交互响应与工具结果一样走统一事件流。

## 8. 资源与安全

- `stop()` 必须幂等且可重复调用；`spawn()` 的 `finally` 必须归还成功完成的会话租约，或关闭失败／取消／不支持复用的子进程、SDK client 和连接。
- 不得把 API Key、PAT、权限令牌等敏感内容写入日志或消息。

后台启动和退出通过 `services/process_recovery.py` 管理跨重启的进程归属：本轮环境中的 `WORKSTEP_PROCESS_OWNER` / `WORKSTEP_PROCESS_SCOPE` 应随原生子进程环境继承，不在用户消息中暴露；如果自定义适配器必须重建环境，须保留这两个宿主字段。服务每秒在线程中保存 PID 与创建时间；下次启动确认旧后台已退出后，仅回收标记和身份匹配的后代，正常退出及业务启动失败也执行最后清理。活跃后台、其他配置目录及未登记的历史进程不按名称清理。 归属记录格式v2额外绑定系统启动身份；Linux还绑定PID/cgroup命名空间、命名空间PID 1创建时间和cgroup归属，防止共用数据卷或容器重建后的PID映射误判。命名空间编号可能被回收复用，不能单独用编号判定；不同运行环境及缺少身份信息的v1记录只跳过，不按其中PID回收。读取不到必要身份信息时禁用这层辅助兜底，不能降级为仅按PID扫描。原生组件既清空继承环境，又在首次检查点前脱离父树的情形没有可靠归属证据，不能保证自动找回。 回收属于辅助兜底，准备、扫描或写盘异常只告警，不阻止主业务启动；无法写入初始归属记录时不发布标记、不启动本轮监控，正常服务专属清理仍照常执行。单条旧记录失败不阻止其他记录回收；退出检查点失败仍尝试清理，失败时保留已有记录，不能覆盖主业务错误或吞掉启动取消。

### 8.1 空闲超时保护

`TaskRunner` 与共享聊天运行时 `AssistantRuntime` 的空闲看门狗默认 1200 秒（20 分钟），为长时间思考和工具执行留出更长等待时间，同时限制持续静默的执行。可在 `~/.workstep/config.json` 设置 `engine_idle_timeout_seconds` 调整（单位秒；默认 1200；0 表示关闭；无效配置回退到 1200）。启用后，超过设定时间没有引擎事件，运行时会调用 `engine.stop()` 停止执行；流程步骤标记为 `failed`，聊天回合标记为 `error`，错误信息含「引擎空闲超时」。**不会清除引擎 Session**：重新执行步骤或重新发送消息可使用保留的会话恢复。配置读取遵循 `WORKSTEP_CONFIG_DIR`。

Claude Agent SDK、Qoder SDK 使用流式 prompt 源把初始输入与运行中插入消息送入 `client.query(AsyncIterable)`。收到 `result` 后，共享 `sdk_turn_watchdog` 检查待注入队列及正在投递的输入：没有待处理输入就立即结束本轮输入源，并调用断开回调，不增加插入宽限窗口。复用包装层的 `disconnect()` 只结束本轮消费者；正常轮次保留原生传输，不向 CLI 发送 EOF。若本轮发生过运行中插入，则关闭原生输入、消费到 EOF 后回收；原生 CLI 可能把多条输入合并成一次结果，也可能分成多轮，因此不能按输入条数等待相同数量的 `result`。断开回调仍由 `escalate_seconds`（默认 15 秒）限制收尾时间，失败时销毁租约，不能继续缓存未完整收流的连接。

其余支持执行中插入的引擎遵循同一原则：**插入队列为空即收尾，不等待插入窗口**。`codex_sdk` 与 `pydantic_ai` 在每轮结束后直接检查队列，空队列立即结束（不再有轮间等待窗口）；`claude_code` 的普通轮次在 `result` 后归还原生 JSONL 连接；发生运行中插入时关闭输入并读到 EOF 后回收；`codex`（CLI）进程退出后检查队列，空队列直接结束。只有队列中已有待注入消息时才继续下一轮。回复完成后才发出的插入消息不再被接收（步骤已收尾），runner 会将其标记为 `failed`。

引擎侧注意：`spawn()` 的 `finally` 必须归还或销毁租约；仅成功完整结束的轮次可缓存，其余关闭子进程/SDK client，因为空闲超时路径会先调 `stop()` 再 `aclose()` 事件流；不要在 `finally` 中依赖再次 `yield` 才能完成清理。

## 9. 注册新引擎

假设新增后端 ID 为 `my_engine`，实现类为 `MyEngine`。

### 9.1 后端注册

`apps/daemon/engines/` 根目录只放引擎：每个引擎一个模块（单文件或包），模块内定义 `AcpEngineBase` 子类并声明 `ENGINE_ID`。启动时由 `engines/core/registry.py` 自动发现并注册，**无需改动任何其他代码**。

1. 新建 `apps/daemon/engines/my_engine.py`。
2. 定义 `class MyEngine(AcpEngineBase)` 并声明 `ENGINE_ID = "my_engine"`（ACP 原生引擎同时声明 `COMMAND`）。
3. 实现 `is_installed()`、`get_version()`、`resolve_binary()`（进程类引擎）与 `spawn()` 等接口。
4. 声明 `acp_events` 实际子集；非 ACP 原生传输适配器按 3.3 / 3.4 实现会话与审批方法。
5. `__init__` 必须调用 `super().__init__()`（基类维护 pending 审批注册表与运行状态）。

约定：

- 工具类、基类、事件与注册逻辑统一放在 `engines/core/`，引擎文件之间需要共享代码时引用 `core` 或抽取到独立模块，不要污染引擎根目录。
- 引擎类通过 `engines` 命名空间自动导出（`from engines import MyEngine`），不需要手动编辑 `engines/__init__.py`。
- 同一 `ENGINE_ID` 重复定义时保留先发现的实现；排序按模块名，保证结果稳定。

`get_available_engines()` 的结果会在内存中缓存：只有手动「重新扫描」（`refresh_registry()`）或二进制路径、引擎配置变更时才重新扫描；版本探测（`binary --version` 子进程）并行执行并带 300s TTL，避免每次打开设置页都启动一堆子进程。

引擎列表的 `mode` 字段由 `get_available_engines()` 推断：`issubclass(..., AcpEngineBase) and instance._is_acp_native` 为 `acp`、`pydantic_ai` 为 `agent`、`claude_agent_sdk` / `codex_sdk` / `qoder_sdk` / `deepseek_harness` 为 `sdk`、其余为 `cli`。新增 SDK 类型引擎时需在 `core/registry.py` 同步扩展该推断；协调 Agent 回退顺序 `COORDINATOR_FALLBACK_ORDER` 会自动把新引擎追加到末尾。

### 9.2 配置模板

新增或升级引擎时，按实际接入的 CLI、ACP 或 SDK 入口盘点原生配置。逐项记录依据与版本、原生键和值、默认值、实际传入位置和适用范围（引擎默认、会话或步骤覆盖）。至少核对权限模式、审批策略、沙箱与工具允许／拒绝规则，以及引擎特有参数（如推理强度、服务档位、轮次上限或结构化自定义配置）。

- **权限配置**按[原生权限声明](#48-引擎自行声明的权限与输入策略)接入。有独立语义的审批、沙箱和计划模式分别核对。选项须在实际运行入口生效，并覆盖新建、恢复或复用后仍适用的路径。只验证参数解析、ACP 握手或模拟审批，不能作为原生权限语义已生效的证据。对于省略、版本不支持或尚未验证的选项，记录原因和已测边界。
- **引擎专属参数**按[配置模板](#46-配置模板)声明。引擎提供可扩展配置时，采用其原生格式，明确允许的字段、值校验、敏感值处理和覆盖顺序。CLI 参数按独立 argv 元素传入，SDK／ACP 配置按结构化字段传入。自定义配置与统一权限、沙箱或计划限制冲突时，须保留适用的权限边界并覆盖冲突测试，不能让自定义参数静默改写它。

### 9.3 前端元数据

在 `apps/web/src/engineMeta.ts` 增加：

- `ENGINE_LABELS`
- `ENGINE_DESCRIPTIONS`
- `ENGINE_COLORS`

配置表单由 `apps/web/src/components/EngineConfigForm.tsx` 按后端模板自动渲染，无需新增专用表单；仅当需要新控件类型时才需要同步扩展该组件。

#### 引擎图标与截图

- 优先使用引擎官方品牌图标，将资源保存在 `apps/web/src/assets/engine-icons/`，按引擎 ID 在 `apps/web/src/components/EngineAvatar.tsx` 注册。同一品牌共用本地资源。没有可用的品牌资源时，沿用公共插头图标。
- 引擎图标统一通过 `EngineAvatar` 渲染，复用现有图标尺寸和运行模式标识。回归测试在 `apps/web/tests/engineSettingsPanel.test.tsx` 校验引擎卡片的图标映射和本地资源。
- 交付时附上「设置 → 执行引擎」中**展开该引擎配置后**的实际浏览器测试截图，覆盖桌面和窄屏，画面需同时显示图标、引擎名称和展开后的配置。截图保存在仓库根目录的 `tmp/` 任务子目录，交付说明标注视口及测试使用的模拟或真实数据。

## 10. 最小实现模板（CLI → 我方 ACP 适配）

```python
import asyncio
import shutil
from typing import AsyncIterator

from engines.core.acp_base import AcpEngineBase
from engines.core.events import (
    InternalEvent,
    agent_message_chunk,
    tool_call_event,
    tool_call_update_event,
    usage_update_event,
)


class MyEngine(AcpEngineBase):
    ENGINE_ID = "my_engine"

    #: spawn 实际产出的 ACP 词汇事件（声明 = 实际；无原生来源不合成）。
    acp_events: frozenset[str] = frozenset({
        "agent_message_chunk",
        "tool_call",
        "tool_call_update",
        "usage_update",
        "status",
        "session_started",
        "error",
    })

    def __init__(self):
        super().__init__()
        self._process: asyncio.subprocess.Process | None = None

    @staticmethod
    def is_installed() -> bool:
        return MyEngine.resolve_binary() is not None

    @staticmethod
    def get_version() -> str | None:
        return None

    @staticmethod
    def resolve_binary() -> str | None:
        return MyEngine.get_binary_override() or shutil.which("my-engine")

    @property
    def supports_sessions(self) -> bool:
        # 有原生会话恢复能力才声明 True（如 resume 子命令）。
        return False

    @property
    def supports_tool_approval(self) -> bool:
        return False

    async def create_session(self, cwd, add_dirs=None, mcp_servers=None) -> str | None:
        """无法脱离提示词创建空会话时返回 None，会话在首次 spawn 时建立。"""
        return None

    async def resume_session(self, session_id, cwd, add_dirs=None, mcp_servers=None) -> bool:
        return bool(session_id) if self.supports_sessions else False

    async def close_session(self, session_id, cwd=None) -> None:
        if self._running:
            await self.stop()

    async def cancel_session(self, session_id, cwd=None) -> None:
        if self._running:
            await self.stop()

    async def set_config_option(self, config_id, value, session_id=None) -> None:
        return None

    async def reset_options(self, session_id=None) -> None:
        return None

    async def spawn(
        self,
        prompt: str,
        cwd: str,
        model: str | None = None,
        add_dirs: list[str] | None = None,
        session_id: str | None = None,
        images: list | None = None,
        live_message_queue: asyncio.Queue | None = None,
        config_overrides: dict | None = None,
    ) -> AsyncIterator[InternalEvent]:
        binary = self.resolve_binary()
        if not binary:
            yield InternalEvent("error", {"message": "my-engine binary not found"})
            return
        command = [binary, "--stream"]
        if model:
            command.extend(["--model", model])

        yield InternalEvent("status", {"status": "initializing"})
        try:
            self._process = await asyncio.create_subprocess_exec(
                *command,
                cwd=cwd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            yield InternalEvent("status", {"status": "running"})
            yield InternalEvent(
                "session_started", {"session_id": "session-1"}
            )
            # 逐行解析 stdout，把正文 / 工具 / 用量映射为 ACP 词汇事件并立即 yield。
            yield agent_message_chunk("任务已完成")
            yield usage_update_event({
                "input_tokens": 1, "output_tokens": 1, "total_tokens": 2,
            })
            exit_code = await self._process.wait()
            if exit_code != 0:
                yield InternalEvent("error", {
                    "message": f"Process exited with code {exit_code}",
                })
                return
            yield InternalEvent("status", {"status": "done"})
        except Exception as exc:
            yield InternalEvent("error", {"message": str(exc)})
        finally:
            self._process = None

    async def stop(self) -> None:
        if self._process and self._process.returncode is None:
            self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=5)
            except asyncio.TimeoutError:
                self._process.kill()
                await self._process.wait()
        self._running = False

    async def inject_response(self, tool_use_id: str, content: str) -> None:
        return None

    @property
    def supports_resume(self) -> bool:
        return False

    @property
    def supports_interactive(self) -> bool:
        return False

    def build_resume_params(self, session_id: str) -> dict:
        return {}
```

实际实现必须按真实协议完成 stdin/stdout 处理；模板中的注释不能作为最终实现。

## 11. 测试要求

每个新引擎至少覆盖以下测试：

### 11.1 单元测试

- 二进制解析优先级和自定义路径。
- 命令参数构造，包括模型、工作目录、附加目录、权限模式和 Session。
- 每种下游事件到 ACP 词汇 `InternalEvent` 的映射。
- 多内容块和分片事件不会丢失或重复。
- Token 字段规范化。
- 非零退出、协议错误、认证错误和超时。
- `stop()` 能终止进程且可重复调用。
- Session 新建、保存和恢复。
- 协调模式禁止工具。

### 11.2 ACP 契约测试（必测）

引擎接入后必须满足 `tests/test_engine_base_hierarchy.py` 的契约（新引擎会自动进入 `_ALL_ENGINES` 参与断言）：

- `acp_events ⊆ ACP_EVENTS` 且非空。
- 非 ACP 原生传输适配器的 `acp_events` 是全集真子集，且映射路径实际产出的事件类型都被声明。
- 无运行进程时，`create_session` / `resume_session` / `close_session` / `cancel_session` / `set_config_option` / `reset_options` / `approve_tool` / `approve_tool_option` 不抛异常并返回合理值。
- 能力声明与行为一致：声明 `supports_tool_approval` 的引擎必须产出 `interaction_request`。

### 11.3 通用连接测试

设置页的“测试引擎”会调用：

```http
POST /api/engine/test
```

请求携带当前表单字段和模型（包括自定义模型）。省略模型会沿用已保存的默认值，显式空模型由适配器使用原生默认值。测试只运行最小对话。测试成功后，当前已保存配置与探测一致时直接设为已验证，否则暂存探测结果，配置保存且匹配时同步验证状态。执行和协调配置都会检查该验证状态。

### 11.4 工作流集成测试

至少使用 Fake Engine 跑通：

1. 创建包含三个步骤的工作流。
2. 第一个步骤接收用户任务。
3. 下游步骤读取上游产物和完整上下文。
4. 每个步骤产生实时消息、最终正文和 Token。
5. 自动审核产生 Review 消息。
6. 最终任务进入完成状态。
7. 从指定步骤重跑时，上游步骤标记为 `reused`，不会重复执行。

推荐命令：

```bash
cd apps/daemon
.venv/bin/pytest tests/test_engines.py -q
.venv/bin/pytest tests/test_pipeline.py tests/test_workflow_runtime.py -q
.venv/bin/pytest tests/test_coordinator.py tests/test_review_gate.py -q
```

### 11.5 配置模板测试

引擎声明 `config_schema()` 后至少覆盖：

- Schema 字段声明：key、类型、必填、options、confirm_values。
- 保存值与本轮覆盖传入预期的原生位置。权限行为按 9.2 验证，记录实际观察到的放行、等待确认、拒绝或沙箱限制，以及缺少真实账号或运行环境时尚未覆盖的结果。
- 敏感字段在 `get_config_values()` 中掩码为空串，`get_config_secrets()` 正确标记。
- 保存时未提供新密钥且未标记 `clear` 时保留原值；`clear` 标记会移除已保存密钥。
- `confirm_values`（如 `bypassPermissions`）未确认时保存被拒绝。
- Base URL 校验：远程 HTTP 被拒绝，localhost/127.0.0.1 允许。
- `POST /api/engine/{id}/config/reveal` 返回真实密钥，响应带 `Cache-Control: no-store`。

前端变更后：

```bash
cd apps/web
corepack yarn build
```

## 12. 提交前验收清单

- [ ] 继承 `AcpEngineBase`（不是直接继承 `BaseLLMEngine`），`__init__` 调用 `super().__init__()`。
- [ ] 实现 `BaseLLMEngine` 抽象自定义函数（`is_installed` / `get_version` / `resolve_binary`）。
- [ ] 声明 `acp_events` 实际子集且 `acp_events ⊆ ACP_EVENTS`；映射路径产出的事件都被声明。
- [ ] 非 ACP 原生传输适配器已实现我方 ACP 等价会话 / 审批方法（无原生入口时安全降级并如实声明能力）。
- [ ] 引擎不可用时不会导致 Daemon 启动失败。
- [ ] `spawn()` 开始后立即产生状态事件，并产出 `session_started`。
- [ ] 正文 / 思考 / 工具事件实时输出，不在结束时批量补发。
- [ ] 下游提供的 thinking/reasoning 事件没有被静默丢弃（映射为 `agent_thought_chunk`）。
- [ ] 每个工具调用都有稳定 `tool_call_id`，工具结果使用相同的 ID。
- [ ] Agent SDK 使用完整事件流接口，而不是只消费最终正文流。
- [ ] Provider 不支持思考或工具时有明确降级说明，且不伪造事件。
- [ ] 增量正文不重复、不丢失。
- [ ] 错误事件包含可理解的信息且不泄露密钥。
- [ ] `stop()` 可以可靠终止进程或请求。
- [ ] Token 使用量来自真实 Provider 数据。
- [ ] 专属配置通过 `config_schema()` 声明，前端可自动渲染表单。
- [ ] 已按 9.2 核对原生权限和专属参数，验证了实际传入与生效路径，并注明未接入或未验证的选项。
- [ ] 密钥在列表接口中始终掩码，只在 reveal 接口显式返回。
- [ ] 危险配置值（如 `bypassPermissions`）保存前要求显式确认。
- [ ] 已按 7.2 声明最大权限的自动应答映射（`consent_values` 或 `full_access`），并登记到 `FULL_ACCESS_CONFIG`；无审批桥的引擎登记到 `NO_PROMPT_ENGINES`。
- [ ] SDK 引擎使用完整事件流（正文、思考、工具、用量），不重复文本。
- [ ] Session 能力声明与实际行为一致。
- [ ] `supports_coordinator` 按统一协调器接口能力声明，不与 ACP 原生性或审批能力混淆。
- [ ] 支持协调器时，已验证「设置 → Agent 助手」与聊天框引擎选择器可见且可选。
- [ ] 协调模式不能修改文件。
- [ ] 已加入 Registry、配置和前端元数据。
- [ ] 已检查品牌图标及其本地资源，并附上桌面与窄屏展开配置的测试截图。
- [ ] 设置页连接测试通过。
- [ ] 单元测试、ACP 契约测试、三步骤场景的工作流测试和前端构建通过。

Pydantic AI 的 `_prepare_prompt_input` 在输入捕获前异步检查持久化历史，只有匹配的 WorkStep 系统消息存在时才省略新注入；不只依赖 Session ID。`harness_runtime.py::_with_session_system_prompt` 用独立来源标记保存／替换规则，系统消息位于历史前部滑动窗口通过 WorkStep 包装保留该消息，摘要压缩继续保留系统消息。渠道规则和来源同样使用恢复检查。查看记录仍显示本次传给引擎的新输入参数，不补造恢复历史；模型请求仍包含恢复的系统规则。测试见 `test_pydantic_ai_harness.py`（真实 SQLite 重启恢复、规则更新／清空、压缩、模型输入和慢读取健康检查）。


### 原生系统指令的恢复与重复设置

ACP 统一接受固定配置，各引擎按自己的恢复约定决定是否传入。

| 引擎 | 同会话固定规则的处理 |
|---|---|
| Pydantic AI | 从 Harness 的系统消息恢复；规则相同不新增，变更／清空替换自己的消息 |
| Codex SDK | 有 session ID 且支持恢复时不覆盖固定指令，不读取原生日志；首次、无恢复能力或显式每轮注入时设置。已有会话继续使用原指令，变更新会话生效 |
| Claude Agent SDK | 相同启动配置保留原生双向客户端；preset append 属于启动配置，变化时重建，不向历史重复追加。SDK 未设置 system_prompt 时可生成空 `--system-prompt`；较新 Claude 的 snapshot 是版本相关能力，尚未在本适配器接入 |
| Qoder SDK | 相同启动配置保留原生双向客户端；原生恢复或配置变化重建时仍设置 preset append，不能将聊天历史恢复视作系统配置恢复 |
| Tau | 从原生会话的应用元数据恢复上一份指令；旧会话首次设置、规则变化或显式刷新时传入独立指令，清空恢复引擎默认规则 |
| 正文兼容传输 | 支持原生恢复时，固定规则只在新会话加入正文；显式刷新或动态规则变更仍按现有正文传输策略降级。不支持恢复的引擎每次建立独立上下文 |

Tau 的 `_prepare_prompt_input` 在执行器读取原生会话，并将同一次恢复的状态交给 `spawn`，避免重复读取历史。用原生 `CustomEntry` 保存指令变更，作为会话元数据供 Harness 恢复，模型历史中不会追加指令消息。普通续聊的输入快照不再记录相同的独立指令；显式刷新仍传入本轮指令，值相同则复用元数据。新的指令全文替换上一份有效值，随后没有本轮通知或渠道来源时按当前全文更新。外部预算控制的专家团调用仍随每轮传入本轮指令。无状态供应商请求仍收到有效系统指令，实际缓存由供应商处理。回归见 `test_tau_native.py::LifecycleTests::test_system_instructions_restore_replace_clear_and_reset`。

Codex 的恢复判断在 `codex_sdk.py::_prepare_prompt_input` 中、输入捕获之前完成，无配置或原生日志 I/O。内部空字符串标记表示不重新覆盖 developer 配置，实际 SDK 的 `thread_resume` 不携带新的 `developer_instructions`，`config` 中也不携带自定义 developer 覆盖；原生会话负责恢复规则。首次和 `system_prompt_each_turn=True` 仍传递独立规则。恢复失败沿用引擎错误处理，不通过读取日志猜测或补写指令。此逻辑不另建数据库字段，不写入原生会话文件。

Claude/Qoder 的 append 是本次进程启动配置，不是向历史追加多条系统消息。实际设置时，「查看提示词」继续显示它；不得为了让查看变短而隐藏实际参数。渠道动态来源仍按每轮策略传递。回归见 `test_engine_system_prompt.py`，覆盖实际 SDK 参数、首次／恢复／重建、自定义规则合并、无日志／配置读取的恢复判断、规则修改后继续复用原会话、每轮策略。

依据：[Claude 系统提示词及 snapshot 版本语义](https://code.claude.com/docs/en/agent-sdk/modifying-system-prompts#change-the-prompt-of-an-existing-session)、[Qoder 会话恢复](https://docs.qoder.com/cli/sdk/session-control)、[Codex 原生会话与配置](https://github.com/openai/codex/blob/main/codex-rs/core/src/session/turn_context.rs)。


任务 Git 工作区的自动背景在独立系统注入模式下，固定规则与任务路径由 `assemble_step_system_prompt` 提供；正文的 `Task Git workspace` 只列已挂载仓库，避免同轮重复路径。`assemble_retry_prompt(..., separate_instructions=True)` 只比较仓库变动，兼容旧 `input_prompt` 仍带路径的快照，不把格式迁移误判为工作区变化。旧无独立系统入口的调用保持完整正文路径。查看仍记录实际输入，已有 DB 提示词不改写。

## 引擎在选择列表中的显示

设置 → 执行引擎的「在选择列表中显示」开关仅影响选择列表。Codex CLI 与 Claude Code CLI 默认关闭，其他引擎默认开启；显式设置保存在 `engine_visibility`。关闭不会删除适配器、清除配置或禁止已有任务步骤和会话继续执行。引擎目录返回 `enabled`，所有选择入口应过滤 `enabled: false`，同时保留既有选择值及其配置元数据。

## 账户额度统一接口

CodeBuddy 使用官方 `@tencent-ai/codebuddy-code` 的 stdio ACP。执行引擎设置中的「登录」启动 CLI 国内站认证，也可在终端用 `codebuddy` 完成其他站点的原生登录。「登录积分账号」使用已安装的本机浏览器组件，在独立浏览器配置中登录 WorkBuddy 国内官网。两处使用同一腾讯账号时，聊天旁的余额对应该账号的共享积分。浏览器组件可从数字中枢浏览器设置安装，积分配置独立于数字中枢浏览器会话。WorkBuddy 用量页的摘要请求属于站点内部协议，适配器隔离站点变化并返回统一的额度失败状态。

切回仍挂载的会话窗格时会再次发起普通查询，是否重新采集由服务端缓存决定。配置变更后，普通查询与手动刷新都不会复用旧代次的在途请求；旧查询不得回写缓存或返回额度，而是返回 HTTP 409，前端清除失效额度快照。

统一响应的 `collected_at` 是本批次采集完成的 Unix 秒；命中缓存仍返回原时间，供输入框显示「上次刷新」。单项 `unavailable` 可带固定 `reason`：`command_failed`（原生命令无法执行或返回失败）、`invalid_report`（报告不可解析或超长）、`timeout`（采集超时）；没有分类时省略。Antigravity 跳过原生报告中未启用的 `disabled` 窗口，保留其他有效窗口；明确返回需要认证时使用 `unauthenticated`，不透传 CLI 输出或原始报错。前端将缺少标签的 10080／300 分钟窗口显示为「每周额度」／「5 小时额度」，仍保留原始窗口长度和重置时间。

账户额度是 `BaseLLMEngine` 的可选能力，与 ACP 会话用量分开。默认 `SUPPORTS_QUOTA=False`；有可靠数据源的引擎声明 `True` 并实现 `async get_quota(cwd="") -> dict | None`。HTTP、原生 SDK/CLI、脚本调用、认证和原生数据转换均归该引擎；公共层及前端不按引擎 ID 分支，不发送模型提示词猜测额度。

`engines/core/quota.py` 定义 `EngineQuota`、窗口／分组／余额模型与 `query_quota`。快照支持 primary/secondary、多个 groups.windows、credits、individual_limit 和 collected_at（Unix 秒）。百分比保留小数，提供 used_percent 或 remaining_percent 即可补齐另一项；缺少 primary 时从分组／secondary 取最低剩余额度。credits.balance 保留原始十进制字符串，可带 unit；未知余额不补 0。原生缓存／脚本快照需携带其真实 collected_at，不能把读取时间冒充采集时间。完整字段以模型为准。

`GET /api/engine/quota`（支持 `project_id` 与 `refresh=1`）是统一多引擎额度查询入口，保留宿主／项目范围授权，按注册目录动态发现所有已启用、已安装且声明 `supports_quota` 的引擎并发采集并返回 `{ engines, cached, collected_at, expires_at }`；单个引擎失败（`unauthenticated` / `unavailable`）不影响其他引擎返回。`services/engine_quota.py::UnifiedQuotaService` 按授权范围（宿主／项目／身份／设备）维护 5 分钟内存缓存并合并并发在途查询；`refresh=1` 绕过缓存真实采集并重置有效期；引擎启停、配置、登录、二进制路径及自定义引擎变更时失效缓存并阻止旧在途结果回写。单引擎兼容路由 `GET /api/engine/{id}/quota` 保留原契约，通过 `query_quota` 返回 `supported/status/quota`：unsupported、ok、unauthenticated、unavailable。支持的引擎返回 None、超时、错误或畸形数据均为 unavailable；需登录时抛 `QuotaAuthenticationRequired`。公共查询默认限时 20 秒，传播调用方取消，不返回原始异常及未知字段。引擎使用异步 I/O，负责在取消／超时时回收自有客户端和进程。

统一接口中，仍符合查询条件的引擎返回 `unavailable` 时，只返回本次失败的 `status` 和 `reason`，`quota` 为空，不沿用此前成功的额度；前端查询失败时同样清空快照，浮层只显示失败原因。批次 `collected_at` 表示最近一次采集完成时间。

并发普通查询和手动刷新按发起顺序确定最新批次。如果刷新先失败、较早发起的普通查询随后成功，仍可补齐该引擎的回退额度，但不改变最新批次的失败状态、刷新时间或有效期。迟到的请求返回补齐后的当前快照，不会覆盖更新的成功额度，也不会恢复已移除或已失效授权的额度。

目录扫描期间如果某个适配器构造失败，仍保留该引擎的安装状态和静态 `SUPPORTS_QUOTA` 声明，继续扫描其他引擎，不缓存不完整目录。已安装、已启用且支持额度的引擎若仍无法初始化，统一接口返回该引擎的 `unavailable` 状态，不透传内部异常。前端只有收到合法结果且没有符合条件的引擎时才显示空目录；缺少 `engines` 数组的响应按失败处理并清空快照。

现有 Codex SDK 和 Antigravity 分别在其引擎内调用原生额度接口／命令，其他符合能力的内置或自定义引擎声明 `SUPPORTS_QUOTA=True` 后自动纳入统一查询范围。前端所有共用 `ChatInput` 的消息输入框（会话、任务创建、任务详情、AI 流程、原型助手、数字中枢等；公开分享路由除外）均通过 `ChatInputUsage` + `EngineQuotaPopover` 展示额度按钮与浮层：按选中引擎和供应商展示对应额度并提供「全部」切换与手动刷新；桌面与移动端浮层均可滚动且受视口边界约束。余额单独存在也可展示。

额度性能保护由 `services/engine_quota.py::QuotaRequests` 管理：授权后按项目／引擎合并并发查询，全宿主同时最多 2 项采集、最多 32 个不同查询键，排队与查询总预算 25 秒（超时后的自有资源清理仍须完成）。额度失败不阻塞聊天；前端沿用短时缓存，无固定轮询。注册扫描、SDK import／初始化及报告解析在线程运行；取消扫描时等其退出后再释放额度并发槽，避免反复刷新堆积线程。Codex 独立额度客户端等待原生启动线程后复用现有进程树／读取线程回收；Antigravity stdout 最多 256 KiB，stderr 丢弃，超限终止自有子进程。慢初始化、并发合并／上限、取消清理及超长报告回归见 `test_engine_quota_io.py`。

自定义引擎 `describe` 导出 supports_quota，代理通过独立短生命周期 worker 调用 get_quota，包含脚本采集，无需在宿主导入用户代码。旧包缺少声明保持不支持；新增声明后重新 inspect/validate/register。接口与测试要求见自定义引擎契约。

具名认证供应商通过引擎适配器的 `PROVIDER_AUTH` 声明注册。引擎自己实现登录、原生目录、模型和额度能力。新增 Key 或 PAT 复用供应商密钥存储，独立原生数据目录使用 `$WORKSTEP_CONFIG_DIR/provider-homes/<引擎家族>/<供应商ID>/`。`/api/engine/quota` 接受 `engine_id`、`provider_id` 与 `include_accounts`，分别用于输入框当前账号和「全部」。具名账号按授权范围与供应商 ID 共享 5 分钟缓存。手动刷新复用在途请求，并对同一账号应用 5 秒请求间隔。选「本机」显示默认额度。当前额度只用于显示，按额度自动切换供应商属于后续设计。

已接入的具名认证包括 Codex CLI／SDK 的 ChatGPT、Claude Code CLI 登录、Cursor SDK API Key、Qoder SDK PAT 以及通过文件凭据隔离检查的 Antigravity。Claude Agent SDK 保留其 API 供应商能力，OpenCode、Pydantic AI、DeepSeek Harness 与 Tau 保留现有协议。Hermes 支持具名的 OpenAI API Key。OpenClaw 在原生 `agent exec` 支持 `--auth-env-only` 时提供同类供应商。授权方式与额度能力分别声明。

## 用户自定义引擎（接口 v1）

设置 → 执行引擎 → 自定义接入会创建一个普通项目对话，预填接入提示词，由 `workstep-cli` 引导按需阅读规范，不加载独立技能。草稿默认在 `$WORKSTEP_CONFIG_DIR/runtime/engine-workspaces/<id>`；有容器项目根目录限制时草稿在允许的项目根目录 `workstep-engine-workspaces/<id>`。正式注册目录统一是 `$WORKSTEP_CONFIG_DIR/runtime/engines/<engine-id>`，不写应用安装目录，因此桌面应用升级与只读源码打包不影响用户引擎。

可移植包由 manifest.json、一个 Python 入口及 files 白名单声明的测试/资源组成；规范分为 [CLI 接入流程](../apps/daemon/data/skills/workstep-cli/references/custom-engine.md)、[接口契约](../apps/daemon/data/skills/workstep-cli/references/custom-engine-contract.md) 和 [测试规范](../apps/daemon/data/skills/workstep-cli/references/custom-engine-testing.md)，各自只维护对应职责。CLI 可 inspect 指定目录或 py 文件，然后 install/configure/validate/register；install/validate 可异步查询或取消。只有公开验收通过，签名及代码/依赖/配置指纹一致才允许原子注册。注册后在设置的引擎页面点击“重新扫描”即可发现并同步到引擎选择列表，无需重启；已加载代理发现文件变化会拒绝执行并要求重新验收。

每个引擎自行实现异步 install，按系统/架构判断下载依赖，获取 staged target_dir 而不修改后台 Python 环境；SDK import 必须延迟到依赖存在后。Python SDK、CLI、Node 桥接均可接入，Node 并非桌面包保证提供的运行时，需要引擎检测并安装或说明环境要求。导出 ZIP 仅携带源码/测试/资源及安全测试摘要，不含 dependencies/cache/凭据；接收方按其平台重新安装与验证。支持复用现有供应商及自定义供应商，按协议声明进行匹配；配置 schema 自动生成设置表单，敏感值脱敏。

配置加载链路为：适配器的 `config_schema()` → 隔离 worker 的 `describe` → 验收注册后的 `installation.json` 元数据 → 主进程 `CustomEngineProxy.config_schema()` → `/api/engine/list` 内嵌 `config.fields` → 通用 `EngineConfigForm`。`options` 的 `label` 是显示名称、`value` 是执行值，可直接声明中文名称。保存时代理根据 schema 校验必填项、选项、类型和确认要求，再按 `custom_engine_config.<engine-id>` 存入配置目录的 `config.json`。每次调用 worker 都传入最新配置快照，适配器通过 `CustomEngineBase.get_config_values()` 读取非敏感配置，通过 `raw_config(self.ENGINE_ID)` 读取执行所需的敏感值；前端只接收脱敏值和 secret 存在标记。整个链路无需修改内置引擎配置模块。

主进程只扫描清单和安装元数据，不执行用户模块。用户代码在独立进程运行，管理请求有超时，取消/停止会终止进程树，畸形响应和导入异常不会终止后台。`WORKSTEP_SKIP_CUSTOM_ENGINES=1` 可跳过所有自定义引擎恢复启动。进程隔离保护后台稳定性，用户代码仍有宿主机文件和网络权限。设置的“显示在引擎选择中”只控制下拉可见性；自定义引擎“停用运行”才停止并禁止调用。

公共验收包含实际文本回复与事件转译、专属 unittest、生命周期与停止、协调禁用工具、执行→下游→审核调用链，以及声明的会话/分叉与可选能力真实场景。调用链探测验证引擎公共接口，不在用户项目写入真实任务或工作流。第三方联网验收由用户接入时执行；仓库测试通过本地适配器与真实子进程覆盖隔离和 API，不依赖网络或供应商密钥。小正文分级（`commentary` / `final_answer` 相位、实时发射、`source_item_id` 分组）按 §5.1 的统一语义执行，自定义引擎的具体约束与必测场景见接口契约与测试规范的「小正文」条目。


### 步骤会话的背景变化检测

步骤的 Task（标题／描述）、Project memory、已挂载仓库三项分别比较内容摘要，正常再次启动、追问和审核重试共用 `prompt.py::_task_background_parts`；同一恢复会话未变的内容不重复注入，变化时提供该部分的新完整内容，清空时明确通知。执行要求、用户输入和当轮输入／输出契约仍按各入口原有规则提供，不以“再次启动”作为任务背景更新条件。

每条执行消息在现有 `prompt_json.context_hashes` 保存完整比较状态的 SHA-256 摘要（不是提示词全文副本），避免第二轮省略正文后第三轮误判缺少背景；ACP 捕获时保留摘要，`prompt`／`input_prompt` 继续记录本轮实际输入。恢复只采用同会话已成功执行的基线，以 JSONL 路径的会话目录核对身份；重置、交接和端点切换重新完整提供。旧完整原始输入可以恢复基线，格式不明的旧查看内容不用于推断。

任务标题／描述可含自己的 Markdown 二级标题，新摘要在合并正文前对助手拥有的完整内容计算，避免将用户章节误切分成任务边界。回归见 `test_pipeline.py` 的普通启动增量、追问／重试变更与慢摘要保存健康检查，以及 `test_task_step_start.py`。

## MCP 连接器能力与自定义引擎

`BaseLLMEngine.supports_mcp` 默认为 `False`，同时投影到 `EngineCapabilities`、引擎目录和项目范围目录。连接器选择与运行时按能力判断，不维护引擎 ID 白名单。当前内置 Claude Code、Claude Agent SDK、Codex CLI/SDK、Qoder SDK、Hermes、OpenCode 和 Pydantic AI 已接入；没有可靠原生配置入口的引擎保持不支持，界面置灰，运行时明确拒绝，不忽略已选择的连接器。

支持的引擎通过 `async configure_mcp_servers(servers, config_overrides=None) -> dict` 接收每轮 stdio 桥接描述（`name/command/args/env`）。默认实现深复制并合并 `mcp_servers`、保留原配置且拒绝名称冲突；适配器可转换为 SDK 私有字段，但必须让真实 `spawn`／恢复流程消费返回配置。此接口不处理上游密钥，不改写用户全局 MCP 文件，不改变审批、沙箱或只读协调流程。没有选择连接器时，不调用该接口并保持原 kwargs。

自定义包声明支持时必须显式实现上述异步方法；`custom_worker.describe` 核对属性／能力一致、方法覆盖与签名，`CustomEngineProxy` 通过既有工作进程协议调用，避免在 daemon 导入用户源码。没有声明的旧包按不支持兼容。创建和导入聊天的提示词，以及内置 `workstep-cli` 技能的创建指南／接口规范均要求这一约定。

公共 `engine validate` 使用 `engines/core/mcp_validation.py` 的 `mcp_connector_roundtrip`：启动隔离测试服务，验证服务端收到了随机 nonce，声明恢复能力时在原生会话恢复后重复验证。只允许专用探测工具的单次审批；失败则不能注册。不依赖适配器自己声称成功，也不调用用户连接器。专属映射测试仍需覆盖空配置、模型／审批／原生 MCP 保留、冲突、实际原生参数消费、拒绝和清理。

回归入口：`test_engine_mcp_contract.py`、`test_mcp_validation.py`、`test_custom_engines.py`、`test_custom_engine_onboarding.py`；本地无账户的端到端测试服务见 [connector-demo.md](connector-demo.md)。

## 多引擎支持

`BaseLLMEngine` 负责安装、版本、二进制解析、配置表单与能力声明等 WorkStep 扩展；`AcpEngineBase` 提供统一的 spawn / session / interaction / approval 协议接口，所有引擎均继承它。引擎由 `engines/core/registry.py` 自动发现：在 `engines/` 一级模块或包中新增 `AcpEngineBase` 子类并声明唯一 `ENGINE_ID`，无需维护静态注册表。

当前实现包含 Claude Code、Codex CLI、Hermes ACP、OpenClaw、Claude Agent SDK、Codex SDK、Qoder SDK、DeepSeek Harness 与内置 Pydantic AI。完整能力矩阵以 `docs/architecture.md`、`docs/llm-engine-development-guide.md`、引擎类的 capability 声明及测试为准，AGENTS.md 不维护易漂移的传输与版本状态表。

ACP 原生引擎（如 Hermes）声明 `COMMAND` 即可复用基类协议实现；非 ACP 引擎用自己的传输实现 `spawn`，并完整实现等价会话与审批方法（`create_session` / `resume_session` / `close_session` / `cancel_session` / `approve_tool` / `approve_tool_option` 等）。没有原生入口的能力必须如实声明并安全降级，上层调用只依赖 `AcpEngineBase`。

各引擎声明 `acp_events` capability 元数据（**声明 = 实际**：有原生等价就映射，无来源不发、不合成默认值；
`tests/test_engine_base_hierarchy.py` 保证 `acp_events ⊆ ACP_EVENTS` 且映射路径产出的事件都被声明）；
非 ACP 引擎的 `request_permission` 在 `request_interaction` 中登记到基类 pending 审批注册表，
`approve_tool` / `approve_tool_option` 统一把决定写回挂起交互；Hermes 由 `AcpEngineBase` 直接产出并补全缺失 update 类型。

会话分叉能力通过 `supports_session_fork` / `fork_session` 独立声明，不能用 resume 模拟。当前 Codex SDK 使用官方 `thread_fork`；其它没有真实原生入口的引擎声明为不支持，并由会话聊天层使用显式的跨引擎上下文交接。

**子进程 stdout 必须分块读取**：CLI 引擎（Codex / Claude Code / Hermes）与通道桥接的单条 JSONL
事件（大段 tool 输出、长 assistant 消息、二维码 base64）可轻易超过 asyncio `StreamReader`
默认 64KiB limit，`readline()` / `async for line in stdout` 会抛
`Separator is not found, and chunk exceed the limit` 并**清空已缓冲数据**，导致整轮执行中断且日志丢失。
统一使用 `engines/core/stream_lines.py`：`iter_stream_lines(stdout)` 按行迭代，
需要超时轮询（如 Codex 轮询 live 消息队列）时复用同一个 `ChunkedLineReader` 实例
（`readline(timeout=...)` 超时保留不完整行，跨进程重建读取器需比较 `reader.stream`）；
单行超过 `max_line_bytes`（默认 256MiB）时切块并告警而不是中断。
`tests/test_stream_lines.py` 覆盖超长单行、超时保缓冲、真实子进程与 Claude/Codex 引擎级回归，
并守护「不得再用原生 readline 读子进程 stdout」。

Pydantic AI 的关键不变量：固定挂载 harness `Coder` 与项目 Skills 白名单镜像；项目记忆仅使用 `.workstep/MEMORY.md`；思考强度通过 `Thinking(effort=...)` 传递；上下文压缩、会话恢复与同会话检索统一使用 `TieredCompaction`、`StepPersistence`、`ConversationSearch`，持久化到 `.workstep/harness_runs.db`。单次 run 的 `request_limit` 固定为 1000，工具参数重试为 3；Coder shell 只能从项目根执行白名单命令，不允许用 `cd/bash/sh` 绕过。Planning 工具写入固定 `InMemoryPlanStore`，引擎发布去重后的标准 ACP `plan` 快照，并通过 `engines/core/plans.py` 归一状态。更具体的 Harness 行为以 `engines/pydantic_ai/` 及 `tests/test_pydantic_ai_harness.py` 为准。

事件边界的权威来源为 `apps/daemon/engines/core/events.py`、`engines/core/agui.py` 和前端 `src/utils/agui.ts`：引擎内部使用 ACP 对齐内容事件并保留必要的编排事件；未知 ACP update 通过 `acp_raw` 透传，旧 `events_json` 经 `map_legacy_event` 兼容。WebSocket 实时推送与历史回放必须共用 AG-UI 翻译层；前端所有 store 只消费 AG-UI，A2UI 使用 `CUSTOM{name:"a2ui.surface"}`，Markdown fence 仅作为旧消息回退。

### Antigravity 本机认证与模型目录

交互登录使用通用可选契约：引擎声明 `SUPPORTS_LOGIN`，实现 `create_login_session()` 并返回 `engines/core/login.py::EngineLoginSession`；快照只包含操作 ID、阶段、授权链接、供用户在网页输入的设备验证码和稳定错误码，不能包含用户粘贴的授权码或原生凭据。`services/engine_login.py` 负责按引擎保留会话、重复启动合并、旧操作 ID 拒绝与退出清理；`api/engine_login.py` 的 `GET/POST /api/engine/{id}/login`、`POST .../login/code`、`POST .../login/cancel` 先核对宿主范围授权，不依赖已退役 capability。`EngineSettingsPanel` 仅在已安装且支持登录、供应商草稿为空（沿用本机配置）时显示登录区，`EngineLoginControl` 按通用状态展示链接、授权码输入或设备验证码。

Codex CLI 与 SDK 共用 `engines/codex_login.py::CodexLogin`，分别使用各自 `resolve_binary()` 的官方运行时。通过 stdio app-server 初始化后发送 `account/login/start`，类型为 `chatgptDeviceCode`；显示官方网页与设备验证码，等待相同 `loginId` 的 `account/login/completed`，不接受手工粘贴 Token。子进程继承 daemon 的 HOME／CODEX_HOME，凭据由官方运行时写入当前沙箱持久目录或系统凭据库，不复制宿主凭据、不依赖 localhost 回调。设备码登录需账号／工作区允许该方式。登录状态 API 在无进行中的授权时，经线程执行器调用会话契约 `is_authenticated()`；Codex 使用所选运行时的 `login status`，同时覆盖文件和钥匙串，不向前端返回命令输出。无认证显示“登录”，已有认证显示“重新登录”，只有用户主动授权成功才由官方运行时更新凭据，不预先删除或重命名认证文件；检测读取失败显示重试，不当作未登录。成功后清空 CLI／SDK 模型缓存及验证标记，递增登录修订号；SDK worker 指纹包含该值，系统钥匙串认证更新也不会继续命中旧 worker。超时、取消、失败均回收自有进程并清除设备验证码。回归见 `test_codex_login.py`；受控运行时和模拟界面验证不能替代真实账号与沙箱重启验收。

Claude CLI／Agent SDK 的本机登录由 `engines/_claude_login.py` 驱动各自官方二进制 `claude auth login`。这是原版运行时的原生授权流程，不自建 OAuth 客户端，不提取或代存 Token；进程输出有界分块读取，允许官方 HTTPS 授权地址，识别无换行的 `Paste code here` 提示，完整授权码 `code#state` 只通过同一进程 stdin 回填。认证查询 `claude auth status` 放在线程执行器，继承当前 HOME／CLAUDE_CONFIG_DIR／系统凭据库，不导出宿主凭据。成功后清理两种适配器的模型缓存和验证标记，并将认证修订号写入启动环境，使下轮替换旧认证会话。只有供应商选择为空时使用通用登录区；原生 CLI 自行遵守账号与组织认证策略。SDK 产品集成的认证选择须同时参考 [官方 SDK 认证说明](https://code.claude.com/docs/en/agent-sdk/quickstart)；本入口只调用未修改的原生运行时，不实现独立的订阅 Token 通道。受控测试见 `test_claude_login.py`，不能替代真实账号授权和容器重启验收。

Antigravity 的具体命令、Google URL 校验、交互输出解析、授权码写回和进程生命周期全部归 `engines/antigravity/engine.py`。它启动官方 [`agy acp --login`](https://antigravity.google/docs/ide/extensions/acp)，沿用 daemon 所在环境与 HOME；从有界分块输出识别链接及等待输入提示，不要求结尾换行。授权码或完整回调 URL 通过同一子进程 stdin 传递，不持久化、不记录原始输出，300 秒超时后回收自有进程。无进行中的授权会话时，默认本机配置经官方 `agy usage --json` 只读检查账号状态；明确要求认证显示“登录”，成功读取显示“重新登录”，超时、命令或解析失败保留错误与重试，不当作未登录。隔离供应商账号继续用各自目录中的令牌文件判断。成功后清理模型缓存与连接验证标记，递增认证指纹，使下一轮不复用旧认证的 ACP 进程；前端重读模型。桌面容器已有 HOME 持久化挂载，无需导出宿主钥匙串。行为入口：`test_engine_login.py`、`engineLoginControl.test.tsx`、`engineSettingsPanel.test.tsx`；实际渲染：`scripts/check-engine-login.mjs`（320／390／1024／1440px）。本机官方 CLI 已验证取得链接、等待授权码与取消回收；受控真实子进程覆盖成功／失败／持久化，未替代真实账号与容器重启验收。

官方 [`agy acp`](https://antigravity.google/docs/cli/acp) 复用 CLI 缓存的认证与用户设置；按[认证文档](https://antigravity.google/docs/install/)由 CLI 自行访问系统钥匙串，WorkStep 不读取 IDE 数据库或复制 token。`AntigravityEngine` 继承公共 ACP 事件、连接池、模型选项读取与审批。版本探测有超时，`RuntimePackage("antigravity-cli", "native")` 接入统一 runtime 任务，按官方平台清单下载、SHA-512 校验与暂存验证后原子安装到 WorkStep 的 `runtime/native/antigravity/`；不运行全局安装器或改 PATH，不预装 CLI、不声明原生分叉。账号未登录时通过连接测试或模型刷新呈现原生认证错误，可从设置中的账号登录入口完成授权。继承公共池的同会话复用、停止和过期恢复通过受控 ACP 子进程验证；未冒充真实 CLI 登录验收。

Antigravity 权限由适配器的原生 `permission_mode` 控制：`default` 沿用 CLI 规则，`auto` 由原生引擎判断安全编辑和命令，`accept-edits` 自动批准工作区编辑；三者仍把需要审批的操作交给用户。`plan` 接入既有聊天计划开关，不在权限菜单或设置页重复提供；打开时覆盖本轮权限并移除免审批标志，关闭后恢复选定权限（显式旧 plan 配置回到 default）。计划模式是先规划再执行的原生行为，不承诺强制只读。每轮新建、复用、恢复会话后，`_configure_session_mode` 通过 `session/set_config_option(mode)` 设置真实模式，失败时不发送提示词；CLI 全局 `--mode` 在实测 ACP 会话中不会生效。`bypassPermissions` 传递官方 `--dangerously-skip-permissions`，设置页保存需确认，并自动通过对应 ACP 工具请求。步骤覆盖优先于会话覆盖和引擎默认，运行后清理临时覆盖；仅全权限自动批准审批桥请求。公共 ACP 模型／命令发现和短连接在执行器内读取本机配置。官方 CLI 1.5.16 已验证同一会话内 auto→accept-edits→plan→default→accept-edits 的配置回执，无模型请求；受控子进程验证续轮、恢复和模式拒绝时停止。


Antigravity 账户额度通过独立的 `agy usage --json` 原生命令查询，保留各模型分组的周／5 小时额度、精确百分比和可选重置时间。默认账号继承本机官方登录，仅在 CLI 明确拒绝 `usage` 子命令或 `--json` 参数时回退到旧版 `agy -p /usage` 制表符报告。具名供应商始终使用自己的凭据目录与 JSON 查询，可用版本由 `engines/antigravity_account.py` 的凭据隔离检查限定。认证失败映射为 `unauthenticated`，命令失败、报告无效和超时各返回固定原因，CLI 诊断不进入 API 响应。查询不发起模型轮次，超时或取消时回收自有进程。

恢复 ACP 会话时 `session/load` 可能重放完整历史。声明 `DROP_REPLAYED_HISTORY_ON_RESUME` 的引擎由公共池在恢复开始至新 prompt 发出前屏蔽历史内容型通知，状态通知照常保留；RPC 分发的异步通知任务在新 prompt 前完成一次就绪回调调度，避免恢复响应先返回造成旧正文漏出。真正新轮中的相同文本必须保留；既存消息不自动改写。
