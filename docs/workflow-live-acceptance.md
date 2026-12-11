# 工作流真实引擎验收

入口：`apps/daemon/scripts/check_workflow_live.py`。`workflow_live_scenarios.py` 组织执行，`workflow_live_matrix.py` 维护 28 类、175 项稳定编号，严格断言位于 `workflow_live_contracts.py`。完整场景和用例见[验收用例目录](workflow-live-cases.md)。这些是正式维护的开发测试，不进入应用运行时，也不由普通 `pytest` 自动调用真实供应商。

## 验证范围

测试启动一个隔离的生产 FastAPI 应用实例，使用随机本机端口、真实 HTTP 与 WebSocket、生产流程运行时、SQLite、产物文件和已安装的真实引擎。系统凭据由原引擎读取，现有供应商记录仅在测试进程内使用；项目、配置变更和报告位于仓库 `tmp/workflow-live/`。不修改正在使用的 daemon、宿主配置或已有任务。

上下文场景要求模型在独占行的 `<json>` 和 `</json>` 标签内返回五项随机标记，分别来自任务、阶段、项目记忆、上游文件及会话历史。自动审核检查回执格式，验收脚本还逐项比对实际标记。不把收到流式事件、HTTP 200、`completed` 状态或模型自称完成当成通过。

| 场景 | 实际操作与证据 |
|---|---|
| `context_bootstrap` | 真实工具写上游文件，手动启动下游；核对系统规则、阶段／任务／记忆／文件／历史标记，执行独立的真实自动审核 |
| `native_followup` | 已完成步骤追加要求；执行和审核会话分别复用，模型返回之前保存的标记 |
| `provider_switch` | 通过步骤配置 API 智能交接；执行与审核建立新会话，重新注入上下文，并消费历史交接 |
| `engine_switch` | 切换另一已安装引擎；检查完整上下文、原历史与审核端点绑定 |
| `reset_session` | 显式重建执行会话；保留任务要求及上游，旧会话秘密值必须返回 `UNSET` |
| `context_changes` | 修改任务描述、阶段提示词及项目记忆；同一会话必须使用新值 |
| `idempotent_resume` | 同一请求键在执行期间及完成后重复提交；仅创建一条用户消息与一次续办 |
| `reconnect_history` | 真正断开 WebSocket，执行期间缺失实时消息；重连后从历史恢复原文与顺序 |
| `runtime_restart` | 关闭流程运行时及原生引擎进程池；重建运行时后按持久化会话续办 |
| `live_message` | 真实工具运行期间追加消息；模型须采用新要求，原文同时存在于事件流和历史 |
| `stop_resume` | 工具运行时拒绝修改引擎配置、检查健康接口、停止并续办；检查旧工具进程已退出 |
| `manual_review` | 人工驳回→真实引擎返工→新审核记录→人工通过；最后任务正常收尾 |
| `parallel_join` | 两个真实分支生成不同文件；汇合节点读取正确产物，且等待两条前序完成 |
| `frontend_replay` | 将本次真实事件与历史送入生产 Web store／时间线，检查实时和恢复后的用户原文均只显示一条 |

上述为基础操作。扩展模块分别覆盖配置与触发入口（`workflow_live_edges.py`）、文件与条件返回线（`routing`）、真实 HTTP 故障与恢复（`faults`）、独立 Gateway 与实际 WebRTC（`gateway`）、真实工具审批（`permissions`）、上下文变化（`context_edges`）、完整 daemon 冷启动与 SIGKILL（`restart` / `daemon_child`）、并发与 SQLite 锁（`concurrency`）、审核失败返工（`reviews`）、工具故障与资源释放（`operations`）、剩余边界与浏览器恢复（`remaining`）。所有模块均以 `workflow_live_` 为文件名前缀。

故障用例明确区分实际模型调用与受控故障：401／429／5xx、断网、截断响应来自隔离的本机故障端点，恢复阶段使用真实供应商；模型本身不以假实现替代。崩溃用例对隔离的完整 daemon 子进程发送 SIGKILL。Gateway 使用独立空数据库、随机端口及合成账号，实际验证签名通道、项目授权和过期票据；WebRTC 由真实 Chromium 建立数据通道，拒绝其他路径回退。

浏览器检查运行生产 Web 构建，保存桌面与窄屏截图，并检查刷新、双客户端和历史请求失败后的实际恢复。历史故障由浏览器首次请求返回受控 503，后续请求访问真实接口。回放用例将真实用户事件重复、倒序投递到生产 store，以验证持久消息去重；不改变模型 token 的流内顺序。

渠道机器人（26.02）由 `channel_review_trigger` 验证。生产机器人向绑定群组生成审核卡，回环适配器回传点击，真实流程写入审核身份并启动下游模型。渠道网络传输使用进程内回环，验收不连接外部聊天平台。可用 `--exclude-case 26.02` 显式排除。不同窗口切换使用原生引擎实际 usage 事件中的窗口值，且验证历史独有信息保留。可用 `--engine openclaw --model openclaw=<型号>` 为无状态用例明确选择已安装并认证的 OpenClaw。无状态引擎和不兼容模型用例核对实际可用前提；缺少已安装／已认证目标或可核验模型能力时记录 `blocked`，不能算通过。持续负载用例是三波共六项真实任务的短时回归，不代表数日稳定性或所有引擎／协议组合均已验证。

工具不兼容用例通过 `--incompatible-model` 指定真实不支持工具的模型，可选 `--incompatible-provider`；同时选择已配置的 `pydantic_ai` 作为正常恢复端点。必须观察到供应商明确拒绝工具能力，随后切回正常模型并真正读取文件，才判通过；模型不存在、普通鉴权失败或随意指定名称不算能力不兼容证据。图片专有参数目前不在步骤续办接口中，该路径不能用纯文本工具测试冒充视觉输入验收。

工作流图片附件走上传与 Markdown 引用。可用 `POST /api/fs/upload/image` 上传随机生成的 PNG，把返回路径作为图片引用提交到步骤续办，让真实模型按顺序返回只在像素中出现的内容，再核对回执和历史原文。该检查验证一条实际图片附件路径。不同引擎的原生图片传输和不支持图片时的拒绝行为须另有结果。

企业微信实网验收需要测试机器人、测试群、真实卡片投递及群内实际点击。核对审批记录中的渠道身份、下游启动时序和最终任务结果。缺少机器人或测试群时，实网结果标为阻塞；回环结果仍按 26.02 的既有范围记录。验收结论须注明本轮真实运行的场景，历史汇总另行引用。

## 运行方式

### 环境准备与执行顺序

1. 在待验收的工作树执行，记录 Git HEAD，并保存待验收的工作树 diff。按[开发指南](development.md)准备依赖、Node 24 和生产 Web 构建 `apps/web/dist`。网关子进程使用 `apps/gateway` 的环境，可从仓库根目录运行 `uv sync --directory apps/gateway`。准备可无头启动的 Chrome 或 Chromium。非默认位置通过 `CHROME_BINARY` 指定。
2. 准备已认证的原生 Codex SDK、支持工具调用的 Pydantic AI 模型、Codex SDK 可用的另一个供应商及模型、独立的无状态 OpenClaw，以及一个能被供应商明确拒绝工具调用的模型。Codex 模型切换场景以当前脚本指定的 `gpt-6.2-astra` 和 `gpt-6.2-sol` 为目标，账户须能使用这两个模型。使用现有供应商记录 ID 和模型 ID，凭据沿用各引擎的现有认证。
3. 先跑离线回归，再预览计划中的场景。真实测试从仓库内的 `apps/daemon` 执行。每批使用独立输出目录。计划预览不产生模型调用。

```bash
cd apps/daemon
uv run --no-sync pytest -q tests/test_workflow_live_contracts.py \
  tests/test_acp_session_reuse.py tests/test_acp_protocol_compatibility.py \
  tests/test_opencode_engine.py tests/test_hermes_engine.py tests/test_antigravity_acp.py

uv run --no-sync python scripts/check_workflow_live.py \
  --engine codex_sdk --engine pydantic_ai
```

### 执行完整矩阵

为命令中的变量填入现有记录。主引擎沿用宿主为 Codex SDK 解析出的默认端点，复现原生账户往返时应确认报告中 Codex SDK 的初始 `provider` 为空。 `WORKFLOW_SWITCH_PROVIDER_ID` 指向不同供应商，其模型须能通过 Codex SDK 完成执行和自动审核。 `WORKFLOW_PYDANTIC_PROVIDER_ID` 须有可处理工具调用的模型。 `WORKFLOW_INCOMPATIBLE_PROVIDER_ID` 可与 Pydantic AI 的供应商相同，前提是有可验证的非工具模型。全量执行省略 `--scenario` 与 `--exclude-case`。 `--live` 会调用实际账户并消耗额度。

```bash
uv run --no-sync python scripts/check_workflow_live.py --live \
  --engine codex_sdk --engine pydantic_ai --engine openclaw \
  --model "pydantic_ai=${WORKFLOW_PYDANTIC_MODEL:?}" \
  --provider "pydantic_ai=${WORKFLOW_PYDANTIC_PROVIDER_ID:?}" \
  --model "openclaw=${WORKFLOW_OPENCLAW_MODEL:?}" \
  --switch-provider "${WORKFLOW_SWITCH_PROVIDER_ID:?}" \
  --switch-model "${WORKFLOW_SWITCH_MODEL:?}" \
  --incompatible-provider "${WORKFLOW_INCOMPATIBLE_PROVIDER_ID:?}" \
  --incompatible-model "${WORKFLOW_INCOMPATIBLE_MODEL:?}" \
  --output "../../tmp/workflow-live/full-$(date +%Y%m%d-%H%M%S)"
```

第一个引擎为主引擎，第二个用于引擎切换。供应商切换目标必须与主引擎初始实际供应商不同；本机原生账户对应空供应商 ID。测试不会修改宿主的默认模型和供应商。需要指定已声明的协议时可加 `--protocol provider_id=openai_chat_completions`，该偏好也仅存在于测试进程，并记录在报告中；不能用它把一个并不支持的协议伪装为可用。

用 `--scenario` 按给定顺序执行子集。资源清理场景 `resource_cleanup` 会关闭本批运行时，固定在最后执行一次。上下文系列依赖 `context_bootstrap`。例如只复核基础流程与续办：

```bash
uv run --no-sync python scripts/check_workflow_live.py --live \
  --engine codex_sdk \
  --scenario context_bootstrap --scenario native_followup
```

`--output` 只接受仓库 `tmp/` 下的新目录或空目录，避免混合两轮证据。每项操作有 `--timeout` 截止时间，场景总时限为其三倍。测试串行执行各场景；只有并行汇合场景会并行启动分支。

### 逐步复现关键用例

每行的场景名均可追加为 `--scenario <场景名>`。单独复跑依赖上下文的用例时，把 `--scenario context_bootstrap` 放在最前。完整的 28 类、175 项编号、场景映射及覆盖范围见[用例目录](workflow-live-cases.md)。表中预期结果以对应场景源码中的断言为准。

| 场景与编号 | 操作步骤 | 预期结果与核对位置 |
|---|---|---|
| `context_bootstrap`，01.02、02.01–02.06 | 创建含上游和下游的测试流程 → 启动上游并用真实工具写文件 → 手动启动下游 → 等待自动审核 | 历史中的下游回执匹配任务、阶段、记忆、文件和会话历史五项随机标记；自动审核通过；HTTP、WebSocket 和历史中的用户原文一致 |
| `native_followup`，04.01–04.03 | 在通过的同一步追加消息 → 要求模型返回此前会话的标记 | 执行与审核各自复用原会话 ID，模型仍能返回历史独有标记 |
| `provider_switch` → `provider_switch_back`，05.01、05.02、05.06 | 用步骤配置 API 设置指定供应商与 `context_mode=smart` → 续办并等待审核 → 切回默认供应商 → 再次续办 | 每次变化均为执行和审核建立新会话，两者绑定到目标供应商；模型回执保留五项标记，交接已消费 |
| `provider_record_changes`，05.03–05.05 | 从已配置端点创建两份隔离记录 → 用同一模型从记录 A 切到 B → 移除当前旧记录后回到原端点继续 | 同一真实上游下，执行与审核的记录绑定随配置变化；删除测试记录后仍能通过交接继续 |
| `stateless_switch`，06.03 | 在有历史的步骤上独立配置审核引擎 → 将执行切到 OpenClaw → 续办并等待审核 | 实际执行来自 OpenClaw，使用新会话并消费交接上下文；独立的真实审核通过 |
| `model_capability_prerequisites`，07.03 | 用支持工具的模型读取含随机标记的文件 → 切到不支持工具的模型 → 续办并记录拒绝 → 切回并重试 | 供应商明确拒绝工具调用，原始请求仍保留；切回后模型读取真实文件并返回标记 |
| `reconnect_history` 与 `browser_recovery`，连接中断及浏览器恢复 | 主动断开 WebSocket → 执行并重连 → 从历史拉取遗漏消息；浏览器场景另注入一次历史请求 503 后重试 | 原文、顺序与会话历史一致；浏览器恢复后消息只显示一次 |
| `channel_review_trigger`，26.02 | 绑定测试群组 → 启动上游并等待人工审核 → 通过回环适配器点击审核卡 → 等待下游 | 审核前下游未运行；回调保留审核身份并启动下游真实模型；任务完成 |
| `stop_generation` → `stopped_step_completion` → `resource_cleanup`，13.01、13.07、28.06 | 运行真实模型及工具 → 停止执行；另建测试任务验证停止后使用上轮产物手动完成 → 最后关闭运行时 | 停止终止活动执行；手动完成保留上轮产物且没有新模型调用；没有遗留运行器、待审批请求或本批追踪的存活子进程 |

## 引擎接入变更与核验

| 实现 | 代码证据 | 可执行回归 |
|---|---|---|
| 公共握手、输入能力校验与会话创建和恢复 | [`AcpEngineBase._open_acp_turn_session`](../apps/daemon/engines/core/acp_base.py) 统一握手、工作目录和 MCP 入参校验，供基类、[OpenCode](../apps/daemon/engines/opencode/engine.py) 与 [Antigravity](../apps/daemon/engines/antigravity/engine.py) 的运行入口调用 | `test_acp_protocol_compatibility.py`、`test_acp_session_reuse.py` |
| 恢复策略、元数据与失败语义 | [`ACPSessionProtocol`](../apps/daemon/engines/core/acp_sessions.py) 集中发送会话请求和转发元数据。OpenCode 声明 `resume`，[Hermes](../apps/daemon/engines/hermes.py) 声明 `load`。公共入口恢复失败时保留原 ID 并终止本轮 | `test_restore_policies_use_one_wire_method_and_forward_metadata`、`test_failed_restore_keeps_original_session_and_does_not_start_a_turn` |
| 模型与推理档位配置 | [`AcpEngineBase`](../apps/daemon/engines/core/acp_base.py) 共用模型选项键与推理档位配置入口 | `test_acp_session_options_use_adapter_model_and_effort_keys` |

在仓库根目录可从 Git 基线核对适配器删改、公共调用点以及新增回归。代码已提交时将 `HEAD` 替换为改动前的基线。

```bash
git diff HEAD -- apps/daemon/engines/core/acp_base.py \
  apps/daemon/engines/core/acp_sessions.py apps/daemon/engines/opencode/engine.py \
  apps/daemon/engines/hermes.py apps/daemon/engines/antigravity/engine.py \
  apps/daemon/tests/test_acp_session_reuse.py
```

## 结果与判定

- `report.html`：可直接打开的中文验收报告，包含逐项状态、断言证据、任务历史及运行截图链接。
- `report.json`：选择的场景、未运行场景、实际引擎／模型／供应商、每项状态与证据；每个操作保存本轮实际绑定的用例编号。
- `screenshots/`：实际产品运行截图（1440px／390px）；报告页面截图另行命名，不冒充产品截图。
- `http.json`：真实请求状态与测试数据；不保存鉴权请求头。
- `events.json`：真实 WebSocket AG-UI 事件。
- `history-*.json`：从真实历史接口读取的最后快照。
- `project/.workstep/`：测试 SQLite、产物、manifest 与过程事件日志。

`passed` 只表示本次选中的操作全部通过。`full_suite_passed=true` 表示当前注册的操作全部运行并通过；`all_cases_passed` 要求完整目录全部通过，`in_scope_cases_passed` 允许显式排除项，但仍不允许阻塞、失败或未运行。子集不能冒充完整验收。`blocked` 表示能力／环境或前置场景不足，不能当作成功。模型调用或 HTTP 操作失败必须保留结果，不能通过改成假引擎、跳过断言或删掉失败项得到绿色报告。

新增回归 `13.07 / stopped_step_completion` 由 `workflow_live_manual_completion.py` 持有：真实模型先产出成功轮次，再续办并运行阻塞工具；手动停止后使用上一轮文件完成该阶段，检查最后必需步骤收尾为 completed、存在未启动下游时进入 waiting，并核对看板、详情一致及没有新模型调用。历史报告保留生成时的目录数量，不补写不存在的旧覆盖证据。

退出码：0 为选中场景通过，1 为存在失败／阻塞，2 为环境初始化或参数错误。报告和日志留在 `tmp/`，不纳入 Git 或发布包。原生引擎使用其正常的会话持久化机制，可能在该引擎自己的运行目录保留合成测试会话；这与业务数据库和真实用户任务隔离。

需要补跑时使用新输出目录。按实际先后顺序汇总多份报告：

```bash
uv run --no-sync python -m scripts.workflow_live_report --merge \
  ../../tmp/workflow-live/combined \
  ../../tmp/workflow-live/first/report.json \
  ../../tmp/workflow-live/retry/report.json
```

汇总保留全部尝试及原始报告链接，逐项按输入顺序采用最后一份对应结果，并标明是分批执行与补跑。批次环境异常保留在运行环境明细并阻止汇总判为通过。宿主配置完整性检查记录测试前后的文件元数据和字节比较结果，报告不保存配置正文或摘要值。各报告必须使用相同的显式排除范围。沿用每条记录当时保存的用例编号，不用新映射给旧证据追加覆盖；不将分批结果描述为一次完整运行通过。

离线检查验收断言和慢报告 I/O：

```bash
uv run --no-sync pytest tests/test_workflow_live_contracts.py -q
```

工作流会话、引擎／供应商切换、审核、消息持久化或路由发生改动时，应先运行对应的离线回归，再运行受影响的真实场景；发布验收保留确切提交、引擎运行时版本及实际报告。默认 CI 不使用个人凭据自动联网，真实验收需由已配置账户的环境显式执行。
