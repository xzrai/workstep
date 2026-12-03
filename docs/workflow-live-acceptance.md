# 工作流真实引擎验收

入口：`apps/daemon/scripts/check_workflow_live.py`。`workflow_live_scenarios.py` 组织执行，`workflow_live_matrix.py` 维护 28 类、175 项稳定编号，严格断言位于 `workflow_live_contracts.py`。完整场景和用例见[验收用例目录](workflow-live-cases.md)。这些是正式维护的开发测试，不进入应用运行时，也不由普通 `pytest` 自动调用真实供应商。

## 验证范围

测试启动一个隔离的生产 FastAPI 应用实例，使用随机本机端口、真实 HTTP 与 WebSocket、生产流程运行时、SQLite、产物文件和已安装的真实引擎。系统凭据由原引擎读取，现有供应商记录仅在测试进程内使用；项目、配置变更和报告位于仓库 `tmp/workflow-live/`。不修改正在使用的 daemon、宿主配置或已有任务。

模型必须返回随机生成的任务、阶段、项目记忆、上游文件及会话历史标记。测试逐项检查实际回复，不把收到流式事件、HTTP 200、`completed` 状态或模型自称完成当成通过。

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

支持用 `--exclude-case 26.02` 显式排除渠道机器人。不同窗口切换使用原生引擎实际 usage 事件中的窗口值，且验证历史独有信息保留。无状态引擎和不兼容模型用例核对实际可用前提；缺少已安装／已认证目标或可核验模型能力时记录 `blocked`，不能算通过。持续负载用例是三波共六项真实任务的短时回归，不代表数日稳定性或所有引擎／协议组合均已验证。

工具不兼容用例通过 `--incompatible-model` 指定真实不支持工具的模型，可选 `--incompatible-provider`；同时选择已配置的 `pydantic_ai` 作为正常恢复端点。必须观察到供应商明确拒绝工具能力，随后切回正常模型并真正读取文件，才判通过；模型不存在、普通鉴权失败或随意指定名称不算能力不兼容证据。图片专有参数目前不在步骤续办接口中，该路径不能用纯文本工具测试冒充视觉输入验收。

## 运行方式

在 `apps/daemon` 执行。先打印计划，不产生模型调用：

```bash
uv run --no-sync python scripts/check_workflow_live.py \
  --engine codex_sdk --engine pydantic_ai
```

实际运行必须显式加 `--live`，将消耗对应账户的模型额度。默认使用各引擎现有模型和供应商；通过 `--model engine=model`、`--provider engine=provider_id` 只覆盖本轮测试。供应商切换另需 `--switch-provider` 和 `--switch-model`。

```bash
# 先为下列变量指定现有、可用的供应商 ID 与兼容模型；不要放入密钥。
uv run --no-sync python scripts/check_workflow_live.py --live \
  --engine codex_sdk --engine pydantic_ai \
  --model "codex_sdk=$WORKFLOW_TEST_MODEL" \
  --model "pydantic_ai=$WORKFLOW_TEST_MODEL" \
  --provider "pydantic_ai=$WORKFLOW_TEST_PROVIDER_ID" \
  --switch-provider "$WORKFLOW_TEST_PROVIDER_ID" \
  --switch-model "$WORKFLOW_TEST_MODEL"
```

第一个引擎为主引擎，第二个用于引擎切换。供应商切换目标必须与主引擎初始实际供应商不同；本机原生账户对应空供应商 ID。测试不会修改宿主的默认模型和供应商。需要指定已声明的协议时可加 `--protocol provider_id=openai_chat_completions`，该偏好也仅存在于测试进程，并记录在报告中；不能用它把一个并不支持的协议伪装为可用。

用 `--scenario` 选择子集，按给定顺序执行；上下文系列依赖 `context_bootstrap`。例如只复核基础流程与续办：

```bash
uv run --no-sync python scripts/check_workflow_live.py --live \
  --engine codex_sdk \
  --scenario context_bootstrap --scenario native_followup
```

`--output` 只接受仓库 `tmp/` 下的新目录或空目录，避免混合两轮证据。每项操作有 `--timeout` 截止时间，场景总时限为其三倍。测试串行执行各场景；只有并行汇合场景会并行启动分支。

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

汇总保留全部尝试及原始报告链接，逐项按输入顺序采用最后一份对应结果，并标明是分批执行与补跑。各报告必须使用相同的显式排除范围。沿用每条记录当时保存的用例编号，不用新映射给旧证据追加覆盖；不将分批结果描述为一次完整运行通过。

离线检查验收断言和慢报告 I/O：

```bash
uv run --no-sync pytest tests/test_workflow_live_contracts.py -q
```

工作流会话、引擎／供应商切换、审核、消息持久化或路由发生改动时，应先运行对应的离线回归，再运行受影响的真实场景；发布验收保留确切提交、引擎运行时版本及实际报告。默认 CI 不使用个人凭据自动联网，真实验收需由已配置账户的环境显式执行。
