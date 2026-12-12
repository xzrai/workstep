# 模型编排（链式降级）实施计划

> 本文保留初版设计。已落地版本支持多条链和工作流步骤独立选链，当前行为与测试入口见[模型编排与额度降级](../docs/code-map/engines.md#模型编排与额度降级)。
> 范围：设置-模型设置新增"编排"能力；普通对话、任务步骤、助手三个入口均可选用链；固定引擎模式行为零变化。

## 1. 目标与产品语义

用户把多个引擎按优先级排成一条"链"，每个引擎内再排供应商/账号。发送消息时按链序选择端点；额度耗尽或额度类错误时自动降级到下一个账号/供应商/引擎，用户无感继续。

核心语义（已与用户逐条确认）：

- **链只有一份全局配置**，会话/任务/助手只记录"模型来源 = 编排"，不存链快照；链编辑后下一轮自动生效。
- **单链引擎树**：引擎为第一级（可排序、可整体开关），供应商/账号为第二级（组内排序、单独开关）。
- **选择算法**：按链序遍历，额度低于阈值的条目跳过（阈值默认 0，即只跳"彻底耗尽"），额度查询失败/未知放行。
- **选了链就不弹交接窗**：链驱动的引擎/供应商切换 = 自动交接（复用现有 smart handoff 语义，系统替用户点"智能交接"），footer 留痕。
- **手动操作照旧弹窗**；固定引擎模式、定时任务现有行为一字不动。
- **提示只放消息底部 token 行**：身份段"引擎 * 模型 * 供应商"三段式，切换时整段变警告色 + 切换标签，点开看降级路径；单行不折行，超长行尾省略；流式中断不加任何标记，直接呈现最终完整回复。

## 2. 现状基线（已核实的代码行为）

实施前必须理解的既有机制，编排不得破坏：

| 机制 | 位置 | 现状行为 |
|---|---|---|
| 会话端点快照 | `apps/daemon/agent_assistants/chat_session.py`（`engine = engine or row.engine`，约 L1037） | 前端每条消息带会话记录的 engine；首条消息固化默认 |
| engine_switched | 同上（约 L1041-1071） | 引擎变了 → 模型/fast_model/vision_model 重置为新引擎默认；不兼容供应商绑定静默清除；无确认 |
| 供应商守卫 | `apps/daemon/agent_assistants/base.py`（约 L1493-1506） | 本轮解析供应商 ≠ `session.session_provider` 且会话有上下文 → 抛 `PROVIDER_HANDOFF_REQUIRED` → 前端弹 `ChatEngineHandoffDialog` |
| 同引擎换供应商拦截 | `chat_session.py`（约 L1077-1097） | 有上下文时同样抛 `PROVIDER_HANDOFF_REQUIRED` |
| 显式交接 | `apps/daemon/agent_assistants/chat_session_transitions.py`（`handoff_session`） | 写交接日志、清引擎会话态、记 return_state；smart/full/none 三种上下文模式 |
| 任务侧 default_handoff | `apps/daemon/agent_assistants/coordinator.py`（约 L1279-1354） | 跟随默认且引擎/供应商变化 → 自动交接不弹窗；显式改且非定时 → `provider_changed` 需确认；`execution_scope == "scheduled"` 跳过全部守卫 |
| 定时任务会话 | 同上（约 L1280-1284） | 每次执行构造全新空会话（session_id/engine_state/session_provider 均为 None），准备阶段实时解析默认 |
| 任务重试 | `services/task_runner.py` | `task_auto_retry` 处理普通错误；`pending_handoff` 创建/消费（`mark_handoff_consumed`） |
| 消息 footer | `apps/web/src/components/MessageResponseFooter.tsx` | 身份段 `引擎 * 模型`（`summaryParts`，L281-296）；移动端 marquee ↔ identityText 点击切换（L298-319）；summary span 现为 `overflowWrap: 'anywhere'`（L324） |
| 会话配置 | `apps/web/src/hooks/useChatSessionEngineSelection.ts` + `chat_execution_config` | 版本化共享配置，防旧响应回写 |

## 3. 数据模型

### 3.1 编排配置（全局，唯一来源）

存储沿用引擎配置的既有持久化机制（config.json 整键原子覆盖 + 版本防互相覆盖，参照 `model_pricing` / `chat_execution_config` 的既有模式）。结构：

```jsonc
{
  "version": 3,                    // 并发写冲突检测
  "enabled_default": true,         // 新会话默认启用编排
  "entries": [
    {
      "engine_id": "codex",
      "enabled": true,
      "providers": [
        { "provider_id": "codex-local", "enabled": true, "quota_threshold": 0 },
        { "provider_id": "codex-openai", "enabled": true, "quota_threshold": 0 }
      ]
    },
    { "engine_id": "claude", "enabled": true, "providers": [ ... ] }
  ]
}
```

- `quota_threshold`：0-100 整数，默认 0；前端即时校验 + 后端 schema 强制（仓库命名规范）。
- 只存 id 引用，不含任何凭据；引用的引擎/供应商失效时运行时跳过、编辑器标红，不阻塞保存。
- 默认链种子：首次进入时按当前默认引擎优先 + 引擎既有顺序生成，用户可改。

### 3.2 会话/步骤来源标记

- `chat_execution_config` 增加 `model_source: 'fixed' | 'orchestration'`，缺省 = `fixed`（向后兼容，旧配置/旧客户端不受影响）。纳入现有版本机制。
- 编排模式下**不回写** engine/provider 绑定到会话记录，端点每轮解析、不落会话（避免与 `engine_switched` 继承逻辑冲突）。
- 任务：沿用 `follows_defaults`（`coordinator.py` L1279 语义）——任务未显式指定协调引擎/供应商且开启编排来源时，准备阶段走链解析。

## 4. 选择算法（纯函数，先实现先测试）

输入：链配置、各条目额度快照（来自统一额度服务，5 分钟缓存 + 失败隔离）、期望模型（可为空=自动）。输出：`(engine, provider, model) | null` + 降级路径明细。

规则（等价于原型 `simulatePick`，需以真实数据重写并单测）：

1. 按 entries 顺序遍历引擎，跳过 `enabled=false`、卸载/禁用/未验证的引擎。
2. 引擎内按 providers 顺序遍历，跳过禁用条目与失效引用。
3. 额度判定按类型分型：
   - 窗口额度（window）：`剩余百分比 ≥ 阈值` 可用；
   - 积分/余额（credits/balance）：`余额 > 0` 且换算比例后 ≥ 阈值可用；
   - 无限额度（unlimited）：恒可用；
   - 查询失败/无数据：**放行**，标"额度未知"，不阻塞。
4. 模型：条目勾选模型含期望模型 → 用之；否则回退该引擎默认模型（降级路径中记录"模型回退"）。
5. 全链无可用 → 返回 null，按现有失败流程报错（不新造错误）。
6. 额度懒查询：只查**第一个可用引擎组**的条目额度，不全链查。

额度错误分类器（运行时触发降级的依据）：

- **触发降级**：额度不足（insufficient_quota）、限流（rate_limit）、鉴权失败（401/credential）。
- **不触发**：上下文超长（换引擎无济于事）、网络/超时（走现有重试）、用户主动停止。
- 鉴权失败不重试同条目，视该条目不可用直接下一条目。

## 5. 运行时降级（核心链路，重点测试区）

挂点：回合执行内部，**轮次级重试**——同一 turn 内换端点重跑，用户消息只落一条，绝不重发消息。

流程：

```
消息发送 → model_source=orchestration?
  ├─ 否 → 现有路径，一字不改
  └─ 是 → 链解析（§4）得端点
       → 执行；命中额度类错误（分类器判定）
       → 从失败条目继续 simulatePick（单趟遍历，天然无环）
       → 命中新端点：自动交接（§6）→ 重跑本轮 → footer 记录降级路径
       → 链耗尽：按现有失败流程报错
```

关键边界（前文异常清单中的高危项）：

- **流式中断**：半截输出直接丢弃，消息最终只呈现完整回复，不加"已中断"标记。
- **与 task_auto_retry 的关系**：分类器先判，额度/限流/鉴权类走链降级、不占普通重试名额；普通错误照旧 task_auto_retry，互不挤占。
- **pending_handoff 冲突**：链启用时清除手动 `pending_handoff`，以链解析为准；固定模式不受影响。
- **步骤运行中链被编辑**：步骤用开始时的解析结果（快照语义），下一步用新链。
- 并发步骤同账号的额度竞态接受不处理（额度本为近似值）。

## 6. 自动交接（链授权）

链驱动切换不弹窗，系统替用户执行现有 smart handoff：

1. 守卫（`base.py` 供应商检查、`PROVIDER_HANDOFF_REQUIRED` 各抛点）对**链授权轮次**放行：轮次携带链授权标记（消息来源为编排解析时置位）。
2. 放行后按 `handoff_session` 的 smart 模式执行：写交接日志（`append_handoff_log`）、清引擎会话态、记录切换事实——数据上与用户手动确认交接完全一致，事后可追溯。
3. 助手（`BaseAssistant` 子类）共用守卫，链授权标记同样穿透。
4. 不变项：手动改供应商仍弹窗；固定模式全部照旧；定时任务照旧跳过守卫；固定模式会话收到自动化消息遇默认供应商变化，**保持现状报错等人工确认**（已确认选 A，不扩大改动）。

任务侧红利：链解析 = "跟随默认时端点变化"，天然命中现成 `default_handoff` 自动交接分支（`coordinator.py` L1298-1354），任务侧不需要新机制；定时任务在准备阶段解析链，天然零成本。

## 7. 提示（消息 footer）

`MessageResponseFooter` 改造，只动底部 token 行：

- 身份段从 `引擎 * 模型` 扩为 **`引擎 * 模型 * 供应商`**（供应商在最后一位）。
- 供应商 label 单行不折行：身份段 `white-space: nowrap` + 行尾省略号（现 `overflowWrap: 'anywhere'` 改 nowrap），空间不足时供应商段最先截断，title 显示全称。
- 数据：后端降级时把 `switched_from`（引擎或供应商）、`switch_reason`、降级路径明细写进本轮消息 meta，随消息持久化，经现有消息通道下发；无切换的消息 footer 完全不变。
- 展示：
  - 有切换 → 身份段整段警告色（`--warn`，复用现有状态标签色系）+ 小标签"从 {X} 切换 ▸"（跨引擎）或"已切换账号 ▸"（组内）；
  - 点标签展开降级路径浮层（哪些条目因什么被跳过），再点收起；
  - 标签按钮复用 `chat-message-action` 规格（24px 高、11px 字号），不新造尺寸。
- 移动端：marquee ↔ identityText 点击切换逻辑不变，identityText 同样用三段式（供应商缩写）；chip 作为独立元素放摘要与操作区之间，≤1023px 降级按 DESIGN.md 窄屏规则。
- 实现注意：`summaryParts` 需支持 `string | ReactNode`（现纯字符串拼接），是唯一结构性改动点。
- 文案全部进 `zh-CN` i18n（仓库规范）。

## 8. 设置界面（设置 → 模型设置）

新增"编排"分区（与现有"基本设置"并列，形态按原型）：

- 顶部开关"新会话默认启用编排" + 说明文案。
- 引擎卡片列表：拖拽排序（两级）、引擎级开关、组内 `N/M 供应商 · 最优 X%` 摘要。
- 供应商条目：账号/API 类型徽标、label、开关、额度条（百分比 + 重置时间 / 余额）、模型勾选、阈值输入（默认 0，0-100 校验）。
- 额度展示复用统一额度服务数据；失效引擎/供应商标红提示但不阻塞保存。
- 三个入口的编排开关：会话执行配置（`model_source`）、任务步骤配置、助手模型设置各加一个"使用编排链"选项，默认跟随"新会话默认启用编排"。
- 界面文案遵守 DESIGN.md：只保留操作必需的短标签，不写解释性长文。

## 9. 实施阶段

| 阶段 | 内容 | 交付/验收 |
|---|---|---|
| P1 数据与算法 | 编排配置 schema + API（读写、版本冲突）；选择算法纯函数 + 错误分类器；额度分型判定 | 单测覆盖 §4 全部规则与阈值边界（0/100/非法值/未知额度） |
| P2 运行时 | 轮次级降级重试、链授权守卫放行、自动交接、pending_handoff 清理、task_auto_retry 分流 | 集成测试：降级重试消息不重复、自动交接数据与手动一致、固定模式回归不变 |
| P3 设置界面 | 编排设置分区、链编辑器（两级拖拽/开关/阈值/额度条）、失效标注 | PC + 移动端实际渲染检查（截图验收，构建通过≠视觉验收） |
| P4 入口接入 | 会话 `model_source`、输入栏显示当前生效端点、任务步骤/助手接入 | 三入口行为测试；任务 default_handoff 链路径测试；定时任务回归 |
| P5 提示 | footer 三段式 + 变色 + 切换标签 + 路径浮层（PC/移动） | 视觉验收；无切换消息零变化回归 |
| P6 收尾 | 文档同步、全量受影响测试、发布内容检查 | code-map 与引擎指南更新（§10） |

阶段间依赖：P2 依赖 P1；P4 依赖 P2；P3/P5 可并行。

## 10. 文档与规范同步

- `docs/code-map/` 对应领域文件：编排配置归属、链解析挂点、footer 展示、相关 API 与测试入口。
- 引擎开发指南（`docs/llm-engine-development-guide.md`）：降级重试与链授权轮次的协议说明。
- 提示词分段规范如涉新注入段落，按其 XML 成对标签规则执行。
- 命名/校验/i18n/测试并发（`--test-concurrency=2`）等按根 AGENTS.md 全局规则。

## 11. 测试清单（行为测试为准，构建通过不算数）

**单元**：选择算法（链序、阈值 0/100、未知额度放行、模型回退、单引擎单供应商、全链失效）；错误分类器（六类错误的触发/不触发）。

**集成（daemon）**：
- 编排会话：额度错误 → 降级 → 消息单条、自动交接日志写入、footer meta 正确；
- 守卫放行：链授权轮次不抛 `PROVIDER_HANDOFF_REQUIRED`；非链轮次照旧抛；
- pending_handoff：链启用清除手动 pending；固定模式保留；
- 任务：链步骤走 default_handoff；定时任务全新会话 + 准备时解析链；task_auto_retry 不被额度错误占用；
- 固定模式全量回归：engine_switched、供应商守卫、交接弹窗、定时任务跳过守卫，行为与改造前一致。

**前端**：编排设置编辑/保存/并发冲突提示；三入口开关；footer 三段式与切换标签（有/无切换、跨引擎/组内、长 label 截断）；移动端 marquee 切换与 chip 布局；≤1023px 降级。

**视觉验收**：PC + 移动端实际渲染截图，对照 `tmp/model-orchestration/prototype.html` 定稿形态。

## 12. 明确不做（本轮范围外）

- 不引入多条"编排链"或按会话/任务绑定不同链（全局单链）。
- 不做额度预测/自动充值类智能。
- 不改固定引擎模式的任何现有交互（含自动化消息遇供应商变化的报错行为）。
- 不做并发额度锁/精确计费。