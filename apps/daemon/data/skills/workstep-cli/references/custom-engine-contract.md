# 自定义引擎接口 v1

操作步骤见[接入流程](custom-engine.md)，验收场景见[测试规范](custom-engine-testing.md)。本页只定义实现契约；签名与事件字段以 `$WORKSTEP_DAEMON_DIR/engines/core/{base,acp_base,permissions,events,schema,agui}.py` 为准。

## 包与运行边界

```json
{
  "api_version": 1,
  "id": "my_engine",
  "name": "我的引擎",
  "mode": "cli",
  "entry": "engine.py",
  "class_name": "MyEngine",
  "files": ["engine.py", "tests/test_adapter.py"]
}
```

- `mode` 支持 cli/acp/sdk/agent，入口均为 Python；类继承 `CustomEngineBase` 或 `AcpEngineBase`，调用 `super().__init__()`，`ENGINE_ID` 与清单一致。
- ID 为小写字母开头、最多 64 位的小写字母／数字／下划线。`files` 列出全部源码、测试、场景及运行资源，只允许包内相对路径，不得越界或使用符号链接；ZIP 不超过 32 MiB，不打包运行依赖。
- 安装写入 `self.install_context.target_dir`，按 system/architecture/python_version/python_executable 选择依赖；cache_dir/engine_dir 提供配套路径。不支持的平台明确失败，安装失败不覆盖可用版本。
- 所有同步文件、配置、SDK 初始化／退出及管道操作隔离到线程；优先使用原生异步接口。CLI stdout 使用 `iter_stream_lines`／`ChunkedLineReader` 分块读取，不能使用 `readline()` 或逐行迭代处理超长 JSONL。

## 方法与能力

| 接口 | 契约 |
| --- | --- |
| is_installed/get_version/resolve_binary | 真实、快速，不初始化网络客户端；第三方 SDK 延迟 import |
| async install | 返回 `EngineInstallResult(success, message, already_installed=False)`；使用安装上下文和 SDK 安装助手 |
| config_schema | 返回 `list[EngineConfigField]`，key 唯一；支持 text/password/select/textarea/json/number/checkbox/model_map；敏感项设 sensitive，不放默认密钥 |
| async spawn | 接收 prompt/cwd/model/session_id/images/config_overrides 及已声明能力的参数，产出 `InternalEvent` 异步流 |
| async stop | 空闲、重复调用安全；及时终止本会话执行、挂起交互和子孙进程 |
| 会话方法 | create_session/load_session/list_sessions/resume_session/close_session/cancel_session/fork_session；无原生支持时保留基类降级，不用恢复模拟独立分叉 |
| 审批与运行控制 | 复用 request_interaction 注册表和 respond_interaction/approve_tool/approve_tool_option/inject_response；set_config_option/set_session_mode/reset_options/set_permission_mode 对接原生入口 |
| 协调调用 | spawn_coordinator 必须禁用工具；实时消息通过 send_live_step_message 对接 |
| 供应商 | supported_provider_protocols/provider_required 声明范围；resolve_provider_runtime 解析已保存供应商及本次 provider_id/model，不硬编码供应商 ID |

`CustomEngineBase` 提供配置读取、脱敏和安装助手。声明的 schema/thinking_effort/system_prompt/live_message_queue 等参数必须实际进入原生执行，不支持的能力不声明；不修改中央引擎 ID 列表来接入能力。支持 `live_message_queue`（`supports_live_step_message=True`）时，必须在**新回复产生任何事件之前**发射 `live_message(message_id, status="delivered")`（会话层据此先封口旧回复、切出新气泡），且不得在消费插入消息后提前静默返回 `status="stopped"`。

接入原生 ACP 时，优先复用 `AcpEngineBase.spawn`。恢复方式、会话扩展字段与模型配置键可分别通过 `ACP_RESTORE_METHODS`、`acp_session_metadata`、`ACP_MODEL_CONFIG_ID` 和 `ACP_EFFORT_CONFIG_ID` 适配。运行中插入消息在基类默认采用“等当前轮自然结束后追加”（`LIVE_INTERRUPT_ON_MESSAGE=False`）；已验证 `session/cancel` 后可同会话重发的 ACP 引擎可声明 `LIVE_INTERRUPT_ON_MESSAGE=True`，若 CLI 在 `session/cancel` 后存在取消屏障（cancel barrier），须通过 `LIVE_CANCEL_COOLDOWN_SECONDS` 声明冷却时长，避免重发被短路。验证时核对实际 ACP 请求和续聊结果。

## 权限与输入策略

在引擎自己的 schema 声明原生权限字段，宿主不强制统一五档：

```python
from engines.core.schema import EngineConfigField, EngineConfigOption

@classmethod
def config_schema(cls):
    return [EngineConfigField(
        key="approval", label="原生审批", category="mode", type="select",
        default="review", required=True,
        options=(EngineConfigOption("review", "需要审核"),
                 EngineConfigOption("trust", "信任执行")),
    )]
```

只支持非敏感 select/checkbox，可声明多个字段。worker describe 自动导出 ACP configOptions 形状的 `permission_config_options`；宿主绑定引擎并校验字段和值。空选择跟随保存的引擎配置，原生 default 是明确枚举，两者不能混用。没有权限声明就只显示引擎默认；无需硬映射其他引擎的模式。

`spawn` 合并本次 config_overrides 并实际传给原生 SDK/CLI，以最终配置调用 configure_interaction_policy。`PERMISSION_POLICY` 继续声明计划上限和配置对应的审批决定；overrides 只用于旧权限值兼容。原生 auto 应保留引擎上报的审批，不等于宿主无条件批准。用户问题不能代答。用户开到引擎最大权限（如 bypassPermissions、danger-full-access）时，残余的权限申请必须由宿主自动批准：用 `consent_values` 把最大权限值映射为 `True`，最大权限由其他字段表达时用 `full_access={字段: 值}`；明确拒绝与计划模式优先于全权限，表单字段提问与 URL 验证类交互仍交给用户。计划配置最后合并，声明不等于宿主沙箱。

set_permission_mode 原样跨 worker；继承空值时也必须重新读取已保存设置。支持热切换才更新正在运行的原生客户端，否则下一轮应用；不能仅改变菜单而保留旧策略。旧元数据仍可运行，声明更新后重新 inspect/validate/register。

技能通过 `SKILL_POLICY: EngineSkillPolicy` 或 `skill_policy` 声明，默认 unsupported；实际落实白名单后才能启用。`SUPPORTS_MANUAL_COMPACTION=False` 同时禁用 `/compact` 菜单和入口，默认沿用 ACP 命令入口。服务档位声明 `SUPPORTS_SERVICE_TIER=True`，才会接收助手的本轮 `service_tier` 并显示档位选择。需要宿主在执行前分配恢复会话 ID 时声明 `SUPPORTS_HOST_SESSION_IDS=True`；仅可用于真实接受该 ID 并按它恢复的引擎。两者默认关闭，worker 自动导出。

没有原生权限控制或审批桥时，显式声明 `EnginePermissionPolicy(overrides={})`，只保留引擎默认；不能继承 auto/ask 后静默忽略。声明变更后重新 inspect/validate/register，旧安装元数据不自动补全新能力。

## 图片输入与路径保留

`images` 是结构化附件，正文中的图片路径是另一条输入途径。适配器不能仅因 `images` 非空就拒绝整轮，也不能删除或改写正文已有的图片路径。官方 SDK／CLI 支持原生图片时，应接入真实图片内容并声明 `supports_vision=True`，不能仅因为模型支持图片就宣称适配完成。按 `EngineImage.path/url` 的实际类型转换为原生图片块／附件，文件读取放入执行器；支持恢复时，图片应随原生会话历史保留。

原生接口不接收结构化图片时，可在适配器内部忽略无法传递的 `images` 字段，保留完整正文及路径，交给原生代理按现有工具权限读取；此时不因此声明原生视觉能力。不伪造图片识别结果，不绕过审批读取文件；路径不可读或模型不支持视觉时，如实说明具体限制，不能把“忽略结构化附件”说成已经看过图片。

## 超时与取消

区分网络连续无数据超时、单次模型请求总时限与工具执行时限，并在引擎配置中提供可调整值，保存配置及本次覆盖都必须实际传入 SDK／CLI。长思考模型不能机械沿用 SDK 的短超时；无其他原生约束时，可采用网络无数据 300 秒、单次请求总计 900 秒作为初始值，不把 60 秒写成所有引擎的固定上限。总时限需明确是否包含网络重试，不把等待用户审批计入模型网络超时；持续有数据不应触发无数据超时。

超时、取消或轮数耗尽必须结束为明确的失败／取消状态，保留已产生的内容，并回收本轮客户端、挂起审批及自有子进程；不能捕获后静默报成功。不能为了补齐回复而自动重放已执行的有副作用工具。

## 事件

只产出已声明的 ACP 对齐 `InternalEvent`，由公共层翻译为 AG-UI。文本使用 `agent_message_chunk(text)`；工具保留稳定 tool_call_id、参数、状态和输出；审批保留 interaction_id 与原生 options。会话 ID、用量和成功状态均来自真实执行，不补造。`goal_update` 属于 WorkStep 扩展，单独放入 `workstep_events`，不加入 `acp_events`；不向事件输出凭据。

完成必须依据原生终态，不能把 HTTP 200、工具执行结束或流 EOF 当成整轮成功。普通问答的空最终回复、缺少协议完成标记、响应体内错误及输出长度／过滤截断必须明确报告，不用思考或工具记录冒充最终正文。最终消息含有流式事件遗漏的正文时，可按原生内容块补齐未发送的部分，避免重复输出；已有内容不一致时明确报错，不拼接猜测。

### 小正文（commentary）约束

助手正文分 `commentary`（过程叙述）与 `final_answer`（最终答案）两级，统一语义见仓库 `docs/llm-engine-development-guide.md` 的「5.1 引擎内容事件 → 小正文（commentary）分级」。自定义引擎同样遵守：

- 用 `agent_message_chunk(text, phase=..., source_item_id=...)` 构建；`phase` 只取 `commentary` / `final_answer`，无证据时省略，不伪造。没有原生标记时按「一轮里最后一条助手消息是答案，其余是过程叙述」分级；原生已标记 phase 的以原生为准。
- 同一条原生消息的多个 delta 使用稳定且唯一的 `source_item_id`（原生 messageId），下游据此分组去重与续播。无原生 ID 时可省略，原样透传。
- **相位在发射前确定**：前端按 chunk 读取 `phase`、不做回溯重分类，禁止先发整段正文再补发相位修正事件。新 `messageId` / `tool_call` / `tool_call_update` 到达时把上一条收口为 `commentary`，`status(done/stopped)`、`error`、`live_message(delivered)` 之前把最后一条收口为 `final_answer`。
- **实时优先**：原生带增量时按句读边界把完整句子立即作为 `final_answer` 发出，让 TTS 边生成边播，不等终态；未收尾的尾巴留到下一边界收口。只有最终完整消息的协议可降级为单条 `agent_message_chunk`，但必须在说明与测试中写明该降级，不得用思考或工具记录冒充正文。
- commentary 不拼接入正文；正文一旦开始，播放侧会丢弃待播 commentary，因此过程叙述必须出现在答案之前，不能交错。

### Token 与缓存用量口径

`usage_update` 使用规范字段 `input_tokens`、`output_tokens`、`total_tokens`、`cache_read_input_tokens`、`cache_creation_input_tokens`。已提供的计数字段必须是有限、非负数，不能是布尔值、字符串或 null；未知字段省略，不把未知用量补成零。只有上下文占用时沿用 `used`／`size`／`usage_kind=context_window`，不伪造输入输出或缓存账单。

只要缓存读取或写入大于零，就必须提供 `input_tokens` 和布尔值 `cache_input_included`，按原生协议显式映射，不能依赖公共归一化函数的默认值：

- `true`：输入已经包含缓存；缓存读取＋缓存写入不得超过输入，缓存率分母为输入。
- `false`：输入仅指普通输入；缓存率分母为输入＋缓存读取＋缓存写入。

同时提供输入、输出和总量时，总量不得低于上述输入分母＋输出；允许原生协议另计的其他 Token，因此不强制等式。不得重复加入已包含在输出内的思考 Token。公共验收检查字段与数值关系，不能从数值自动证明原生统计语义；包内测试仍须用原生事件样本证明映射，尤其覆盖缓存小于普通输入的情况。真实探测未出现缓存不代表缓存适配已验收。

## MCP 连接器

不支持时保持 `supports_mcp=False`；支持时必须显式实现：

```python
supports_mcp = True

async def configure_mcp_servers(self, servers, config_overrides=None):
    return await super().configure_mcp_servers(servers, config_overrides)
```

该示例仅完成标准合并，`spawn` 和恢复路径还必须将返回配置交给原生 MCP 入口；原生字段不同时在此转换。`servers` 为 stdio 描述列表，每项含 name/command/args/env，上游 HTTP/SSE 认证由宿主桥接。保留既有服务器与其他配置，不修改入参，同名冲突报错；不将配置／凭据写入提示词或用户全局原生配置。无连接器时保持原行为，只读协调调用不自动注入；执行结束或停止时回收本引擎客户端。自定义 capabilities 中的 supports_mcp 必须与属性一致。

## 连接生命周期

| 运行方式 | 声明与实现 |
| --- | --- |
| 一次性 CLI | 每轮启动；能 resume 不代表进程可以复用 |
| 同会话持续连接 | supports_process_reuse=True 且 supports_resume=True；返回真实原生 session ID，保留内层客户端而非只保留外层 worker |
| 跨会话并发共享 | 当前自定义宿主不提供；原生支持也须先扩展宿主路由与所有权，不能靠一个 capability 开关启用 |

宿主按引擎、cwd、原生 session ID 独占 worker，同会话不重叠执行。成功完整收流后进入共享池，默认空闲 600 秒、最多 8 个空闲客户端；运行及审批等待不计空闲。配置／凭据／权限／技能／身份变化时重建，停止、异常、取消或提前收流不得归还可复用缓存。

数字中枢当前主会话可由宿主设置常驻保护：声明复用的 worker 及其已保留的内层上下文不因空闲 TTL／普通 LRU 退出。该策略由宿主公共池执行，不是新 capability，也不新增必须传给自定义 `spawn` 的参数。重置、`/new`、切换引擎或主会话替换后旧保护释放，原生上下文仍须按各自 session ID 隔离；停止、异常、配置变化和宿主退出照常清理。一次性引擎保持其原有执行方式。

可复用 `session_pool.ManagedConnection/get_session_pool/startup_fingerprint`，使原生上下文在同一所有者协程中创建和关闭。每轮绑定新的消费者、回调和队列，不保留旧审批授权；停止只影响对应会话。更深入的[复用与共享验证](custom-engine-testing.md#复用与共享验证)按实现能力执行。

## 账户额度（可选）

默认 `SUPPORTS_QUOTA=False`，无额度接口时保持默认，前端隐藏。支持时声明 `SUPPORTS_QUOTA=True` 并实现 `async get_quota(cwd="") -> dict | None`；worker 校验异步方法与签名，describe 导出能力，宿主代理自动转发。声明改变须重新 inspect/validate/register，旧元数据不自动开启能力。

结果字段遵循 `engines/core/quota.py::EngineQuota`，例如：

```python
SUPPORTS_QUOTA = True

async def get_quota(self, cwd=""):
    # 在引擎内调用真实接口或采集脚本，并转换原生结果。
    usage = await self.read_native_usage(cwd)
    return {"primary": {"used_percent": usage.percent,
                        "resets_at": usage.reset_epoch_seconds}}
```

`primary/secondary`、`groups: [{name, windows}]` 可返回多窗口；百分比允许小数，used_percent／remaining_percent 提供其一即可。仅余额可返回 `credits: {balance: "12.50", unit: "USD"}`；未知值不补 0。可返回 EngineQuota 模型或字典。缓存快照必须保留真实 collected_at（Unix 秒）。接口、鉴权、脚本命令及解析均放在引擎代码或包内资源中，不交给前端或宿主按 ID 特判。

查询不可用返回 None；未登录抛 `engines.core.quota.QuotaAuthenticationRequired`，其他错误统一脱敏为 unavailable。不得发模型请求查询额度。使用异步网络／子进程，隔离同步 I/O；超时、取消必须回收自有进程树。查询使用独立 worker，不借用正在聊天的实例。采集脚本资源加入 manifest.files，凭据与采集快照不打包。


## Authentication per provider

Declare optional account methods on the adapter. Existing HTTP supplier protocols are still declared through `supported_provider_protocols()`.

```python
from engines.core.provider_accounts import ProviderAuth, account_directory

PROVIDER_AUTH = (
    ProviderAuth("example-key", "Example · API Key", "key", quota=True),
    ProviderAuth("example-login", "Example · Account", "login"),
)
```

Set `PROVIDER_AUTH` on the engine class. Each kind starts with the manifest engine ID followed by a hyphen. The label appears in the provider editor. `key` uses the provider's stored `api_key` as a key or PAT. `login` uses `create_login_session(provider)` and returns an `EngineLoginSession`. Use `account_directory(self.ENGINE_ID, provider["id"])` when the native runtime needs its own durable configuration directory. Scope process environment changes to the child. Use the supplied provider ID for directory identity and the login lifecycle.

For execution, read `config_overrides["provider_id"]` or use `resolve_provider_runtime()`. For managed accounts, implement `async list_models(cwd, provider=None)` and use the supplied provider for discovery. If a named account is unavailable, report its failure so the caller can fix that account. Keep the engine's native execution behavior for an empty selection.

Set `quota=True` for a method only if the native runtime exposes account limits. Implement `async get_provider_quota(cwd, provider)` with the selected provider credentials and the common quota response shape. Forward explicit authentication requirements as `QuotaAuthenticationRequired`. Keep `get_quota(cwd)` for the engine's default account. The worker registry validates these signatures during inspect and uses the registered declarations to route model lookup, login and quota.
