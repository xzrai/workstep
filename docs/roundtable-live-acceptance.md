# 圆桌真实 Codex 验收

日常回归先运行离线用例。改动圆桌调度、实时插入、停止恢复、会话界面或 Codex 适配器时，再按受影响场景运行真实验收，保留报告和截图。

## 一次完整验收

从仓库根目录运行，Web 构建使用 Node 24。浏览器驱动复用桌面应用的 Playwright 依赖，macOS 默认用已安装的 Chrome，其他环境可以用 `WORKSTEP_TEST_CHROMIUM` 指定 Chromium 的可执行文件。

```bash
yarn --cwd apps/web build
cd apps/daemon
uv run --no-sync python scripts/check_roundtable_live.py --live --engine codex
```

命令默认使用本机配置的模型和账号。需要固定供应商时加 `--provider <供应商ID>`，固定模型加 `--model <模型ID>`，两者仅对此轮生效。去掉 `--live` 可查看计划。真实测试会使用模型额度，并按正常引擎机制留下合成原生会话。

用 `--scenario` 选择一个或多个场景。默认输出为仓库 `tmp/roundtable-live/<时间>/`；`--output` 可指定仓库 `tmp/` 下的新目录。每次从随机本机端口启动隔离的生产 API，使用独立项目和数据库。账号凭据留在正常引擎环境或临时进程内，产品截图使用合成任务。

## 场景与通过标准

| 场景 | 操作和证据 | 截图 |
| --- | --- | --- |
| `start_and_answer` | 新建圆桌，在真实网页中发送第一条消息。检查浏览器发出的实际接口参数、协调回复中的随机回执、成员列表及历史。 | 01 空白引导、02 直接答复 |
| `clarification` | 缺少目标端时，协调先追问。补充 Android 后，回复必须沿用第一条消息里的随机回执编号。 | 08 澄清问题、09 补充后的答复 |
| `four_members` | 先用真实引擎确认该项目的成员组合。协调创建四位执行成员，其中两位同时运行隔离脚本。通过真实网页给忙碌成员投递，重试同一键，检查历史只保存一条且成员实际写出新要求的标记。空闲成员须在两人仍运行时交付。在网页发消息给协调，要求乙停止旧任务、同一成员完成新任务、甲继续。检查乙的旧回复标为停止、新回复有新回执、甲仍在运行。重载后进入看板，检查乙的分工显示新正文。依赖成员使用上游回执后明确 `@协调` 请求汇总。 | 03 并行分工、04 实时补充、05 空闲成员接单、06 定向停止、06b 改派后的看板、07 共享看板 |
| `member_mentions` | 复核在一条发言中同时 `@实现` 和 `@协调`。实现执行中收到消息并写出文件，协调处理提问。实现的最终回复保留原分工和新点名两条引用。无点名的结论保存后直接结束，协调只答复实际收到的点名。 | 10 同条消息内点名、11 两条引用 |
| `pause_resume` | 用兼容 API 暂停整桌，确认无活动轮次且未产出成功回执。放行后从移动网页点「继续」，验证接口收到原轮次 ID，成员完成原分工。成员显式 `@协调` 时检查汇总已生成，直接给出结论时检查协调未自动发言。报告记录实际走到的分支。 | 12 已暂停、13 继续完成 |
| `stop_selected_member` | 两个成员实际并行执行脚本。在移动浏览器中选中乙并点击输入框的停止按钮。接口只能收到乙的执行消息 ID，乙停止后甲仍在运行并完成，乙被选中时停止按钮消失。 | 14 选中正在执行的乙、15 仅乙停止、16 甲完成 |
| `send_after_stop` | 暂停整桌后在真实网页发一条独立的新消息。发送自动启动新轮，协调返回指定回执，原轮保留停止状态。 | 17 发送前暂停、18 新消息直接收到答复 |
| `add_architect_while_running` | 在真实网页启动客户端开发。开发运行时给协调发消息，要求新增客户端架构师先出技术方案。验证新成员写出文件、回执和看板正文，原成员继续工作。 | 19 新增架构师前、20 架构师交付 |
| `five_member_discussion` | 建立五位成员，从协调只分派首位开始。五人围绕同一议题回应前一位并依次点名，最后一位显式请求协调总结。比对保存的发言顺序及引用 ID，并在浏览器检查完整消息列表、每条点名和引用跳转。 | 21 讨论及逐条截图、22 最终看板 |

`four_members` 还检查实际模型输入。架构成员的上游回执应在 `dependencies` 里，注入的看板只含分工状态，空证据和近期条目中的重复交付摘要应省略。协调汇总必须收到同一成员的新任务回执，撤销的旧任务不算未完成，最终共享看板要保留新回执。替代任务完成且原轮没有其他失败时，页面底部不再报未完成。

脚本以随机回执、产物文件、消息关系和真实调度状态作为通过条件。用脚本等待点验证实时动作发生在旧任务完成前。浏览器通过同源 HTTP 从隔离的 daemon 读取同一会话，并对 390px 和 1440px 页面截图。点名、引用、选中成员的停止按钮和改派后的看板额外检查 320px、1023px 和 1024px。执行失败时尽量保留现场截图与最后一份快照。

## 已有会话与真机

复测用户现场时，记录 App 版本、后台版本、连接方式、模型与供应商、当前活动成员，以及原始发送时间。使用测试项目和有历史的圆桌会话。按现场的直连、Gateway 或 WebRTC 通道登录，先从手机重复出现问题的操作，再与 Web 上同一会话的消息和看板对照。每个检查点保留操作后的截图和对应的消息 ID。

| 检查点 | 真机操作和期望 |
| --- | --- |
| 改派、加人 | 保留甲在运行，给协调发消息，让乙改做另一项工作，或新增架构成员先出方案。检查协调的分工正文、收件人、实际回复和看板。 |
| 停止后发消息 | 只停选中的成员，确认其他成员仍在运行。再次发给协调或空闲成员，确认直接启动。 |
| 切后台或重连 | 在命令运行中切后台再返回，或断开后重连。检查运行状态、插入的消息、引用和最终交付是否与 Web 一致。 |
| 审批 | 让成员执行需要审批的操作，在手机完成授权或拒绝，核对回复状态和落盘结果。 |

报告按客户端和连接方式分别标记通过、失败或未验证。

## 其余回归入口

| 范围 | 用例 |
| --- | --- |
| 成员新增、改名、禁用、删除，模型切换和配置延后生效 | `apps/daemon/tests/test_roundtable_integration.py`、`apps/web/tests/roundtableMembers.test.tsx` |
| 忙碌成员的手动插入、编辑与撤销，重复提交、未确认投递和重启恢复 | `apps/daemon/tests/test_roundtable_integration.py` |
| 历史分页、旧圆桌兼容、消息引用、提示词、重置上下文和方案交接 | `apps/daemon/tests/test_roundtable_history.py`、`test_roundtable_integration.py`、`apps/web/tests/roundtableChat.test.tsx`、`roundtableMessageOrder.test.ts`、`roundtablePrompts.test.tsx` |
| 工具审批、权限隔离、Gateway 只读与编辑授权、已配对 WebRTC 的圆桌访问 | `apps/daemon/tests/test_roundtable_integration.py`、`test_workspace_access.py`、`test_webrtc_p2p_bridge.py`、`apps/web/tests/roundtableChat.test.tsx` |
| Chromium 信令与数据通道，Web 断线、恢复和补订阅 | `apps/daemon/tests/test_webrtc_browser_e2e.py`、`apps/web/tests/websocketRecovery.test.tsx`、`webrtcTransport.test.ts`、`webrtcTransferRetry.test.ts` |
| iOS 模拟器和 Android 原生恢复逻辑 | `apps/ios/WorkStepUITests/WorkStepUITests.swift` 和 `apps/android/app/src/test/java/com/workstep/android/`。原生容器验收需记录实际使用的设备、连接与引擎。 |

## 复核结果

打开 `index.html` 查看场景状态与截图，`report.json` 记录实际引擎、模型、供应商、版本及断言证据。`frames/` 为各节点的脱敏快照，`screenshots/` 为原尺寸浏览器截图。运行日志可重定向到同级文件，失败和阻塞均返回非零退出码。

- 调度行为、文件和回执均达标，且对应截图可读，才认定场景通过。
- 仅运行子集时，在记录中注明选中的场景。未通过的旧报告应保留，复测用独立目录。
- 以下离线用例覆盖并发发送、暂停恢复、引擎未确认投递、重启后保留补充消息、消息引用顺序、工具审批和网关／直连权限。复测调度时，检查真实验收报告和离线断言。
- 真实验收使用 Chromium 的移动视口，远程网关、WebRTC、原生 Android／iOS、其它模型供应商继续使用相应的独立验收。

```bash
cd apps/daemon
uv run --no-sync pytest -q tests/test_roundtable_integration.py tests/test_roundtable_history.py \
  tests/test_roundtable_model_options.py tests/test_delegation_capabilities.py tests/test_codex_runtime_model.py
cd ../web
node --no-experimental-global-navigator --loader ./scripts/test-loader.mjs --test --test-concurrency=2 \
  tests/roundtableChat.test.tsx tests/roundtableMessageOrder.test.ts tests/roundtablePrompts.test.tsx tests/mobileChatHeader.test.tsx
```
