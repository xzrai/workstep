# 数字中枢长小正文与播报修复记录

## 后台数据流与限制

- LLM 内部 `agent_message_chunk` 的 `phase=commentary` 由 `agent_assistants/base.py` 直接写入 `TurnEventJournal` 并发布；`engines/core/agui.py` 翻译到 AG-UI。普通正文单独累计，思考使用 `agent_thought_chunk`，不混入可播报正文。
- JSONL 保存完整 commentary。原 `event_journal.py::snapshot` 的历史查询投影最多保留 **12 条、每条 256 个 Python 字符**，与前端 48 字筛选是独立限制。现保留答案开始前所有 commentary 原文（经过既有敏感信息脱敏），不将思考/工具正文装入摘要。
- `commentary_preview` 沿用原协议字段，新增 `commentary_full=true` 表示无长度截断。`chat_session.py::get_session` 发现旧 commentary 投影时，在项目数据库工作线程内从原 JSONL 重建一次并保存 SQLite；之后分页读取直接使用投影，避免每次列表请求扫描完整事件日志。不存在原日志的旧消息仍依赖既有事件回放；无法凭截断摘要恢复丢失字符。
- `api/speech_output.py::Synthesis.text` 和 `services/speech_output.py::SpeechOutputService.start` 的单次服务上限为 **1200 个 Python 字符**；超限/空白会明确拒绝，不静默截断。
- `services/tts_remote.py` 的腾讯适配器对全部输入按 **120 字符**分段并串行提交；Qwen、火山、Voicebox、OpenAI 兼容接口完整传入 text，无前缀截断。这里的数值是仓库适配策略，不能当作所有供应商与所有模型的统一平台承诺。
- 本地 `tts_local_worker.py` 的 OmniVoice 按 **80 字符**顺序生成；`tts_qwen_worker.py` 的生成预算为 `max(2048,min(8192,len(text)*8))`。平台/模型生成失败仍可能发生，应通过既有错误与重试呈现。
- 后台最多 **4 个合成会话**；远程合成总超时 **120 秒**、本地 **360–600 秒**；单次返回音频最多 **24 MiB**。这些限制抛出明确错误并经 `error_code` 返回，未发现按 48 字截断的 TTS provider 代码。

## 后台验证

- `test_event_journal.py::test_commentary_projection_preserves_all_items_and_characters`：14 条各超过 256 字的合成正文、增量拼接、条目次序、完整文本、思考隔离。
- `test_chat_session.py::test_long_commentary_history_repairs_old_projection_once`：真实聊天执行及持久化、人工构造旧截断投影、GET 历史一次升级、再次读取不扫描日志；慢日志读取期间 `/api/health` 仍响应。
- 所有正文与音频测试使用合成数据，未读取或上传用户真实语音与隐私正文。

后台全量聚焦验证：`pytest tests/test_event_journal.py tests/test_chat_session.py -q`，201 项通过。

## 显示与播报根因（分别核对）

- 显示：`digitalPersonCommentary.ts::shortSentence` 只投影第一句，且 `first.length <= 48` 才显示；历史预览还受后台12条/256字投影限制。普通答案 `message.content` 未走48字过滤。修复为实时/历史完整显示 commentary，包括尚未结束的尾句。
- 播报：`DigitalPersonSpeech` 调用相同 `newCommentarySentences`，所以小正文第一句49字起确实在TTS调用前被丢弃，而非推断provider有限制。旧实现给整个source item打已处理标记，遗漏后续句；答案到达又清空pendingCommentary，甚至取消仍在合成的片段。现按source item消费偏移去重，所有已显示小正文按顺序进入既有队列，再播答案，不在答案出现时丢弃待播正文。
- 自动条件沿用：当前会话可播报、开启auto_speak、未静音/拦截的新运行消息；恢复的完成历史不自动重播，主动通知仍归其独立播放器。停止、切换会话和手动朗读沿用独占/取消边界。
- `speechText` 只清理Markdown标记、代码围栏、URL等既有不读内容，无全长截断；`REASONING_MESSAGE_CHUNK` 从不进入小正文投影/播报，不能仅凭“长”字判定为思考。

## 阈值与队列来源

`utils/speechOutput.ts` 的 `takeSpeechSentences` 按句和安全边界切分，不跨UTF-16代理对；commentary先按120单位切分，再由player遵守具体配置预算。`streamingSpeechLimit` 对Moss Nano为60、OmniVoice为80、腾讯为120，其余（含系统语音）为160个JS UTF-16单位；这些是仓库安全预算，不是供应商官方硬上限。普通答案的首段48是提前开播切点，不是过滤上限；完整手动朗读原有1200单位分批保留。后台API按Python字符计算1200上限，前端预算更保守。

播放器使用一个可取消队列，系统语音等完成回执后续播；远程音频保留既有预取和排程（排队声音最多约5秒）、350ms合批和失败恢复。瞬态网络错误至多自动重试一次；认证、设备等错误显示现有错误及可重试剩余段。用户停止时丢弃队列并抑制同轮重新触发。恢复不会重播已经提交的音频；若底层在半段已播放后报错，仍沿用既有“不重播已提交段”策略，不能从供应商无字级回执推断实际读到了哪个字。

## 前端与Chromium验证

- 先写失败回归：48/49/120/160/1200/2401字正文、后续句/未完成尾巴，证实49字小正文被静默过滤；随后修复。普通长答案2405字单独验证真实player的TTS请求边界，全部请求≤160，无遗漏/重复。
- Web四个聚焦文件共46项通过，包含先提交字幕DOM再调用TTS、小正文排队期间答案到达、顺序播完、重复事件、静音/停止、历史不重播、分析/空白不播、失败重试与取消、Unicode分段及预取清理。`check-dom-assertions` 0违规；生产构建通过；lint通过（存量告警未顺手修改）。
- 隔离生产组件使用合成2407字小正文，Chromium 151.0.7922.10 在1440/320/390/1023/1024px均显示完整DOM，20段顺序确认完成，重组与显示全文完全一致，无页面横向溢出/脚本错误；桌面/移动截图已检查，长正文在原字幕容器自然换行并滚动。证据：任务工作树 `tmp/long-caption-speech/browser-results.json` 和同目录PNG。
- 浏览器连接插件不可用，因此用项目已有Playwright启动独立无头Chromium；系统语音采用合成完成回执，远程请求采用模拟API。没有实际听测、调用真实供应商、安卓真机验收或使用用户音频/隐私文本；这不阻塞所要求的Chromium开发验收。
- 后台新增缺失日志保护后，另跑5项commentary回归通过；之前两文件201项通过。缺失原始JSONL的旧截断摘要只能保留已有片段，不能重建不存在的原文。

## 改动文件

后台：`agent_assistants/event_journal.py`、`agent_assistants/chat_session.py`及对应两份测试。
Web：`components/digital-person/digitalPersonCommentary.ts`、`DigitalPersonSpeech.tsx`、`api/conversations.ts`、`stores/assistantStore.ts`、`tests/digitalPersonCommentary.test.ts`、`digitalPersonCaptions.test.tsx`、`digitalPersonSpeech.test.tsx`。
文档：本记录及`docs/code-map/chat.md`。未修改TTS供应商实现或样式。

## 合入dev时的差异

功能分支按任务从main创建。当前dev已含消息历史日期任务的独立改动：显示层已取消48字过滤，而自动播报仍调用旧的首句/48字筛选器，因此dev上可出现“页面已完整显示、TTS从未调用”的症状。上文显示过滤根因指main基线；dev的剩余实际根因是播报筛选与待播清空，以及后台历史投影截断。合入时保留dev日期展示及相应测试，统一完整显示投影和增量播报消费逻辑。

合并后聚焦前端回归增加dev已有日期与历史显示用例，共50项通过。

## 正文完全不播报的后续排查

本轮基于包含上轮修复的DEV `8641488dcd1e82db23fa2f7d677864fef27c9101` 创建 `fix/digital-speech-playback-regression`；未从旧main重做，未重启或刷新用户进程。本轮按更新后的工作流只提交开发分支，交下游审核和publish合并DEV，不直接合并。上轮功能提交为 `9979c436748cb36ba2e1ac54c67d87ed00c75ed2`；本轮DEV合并尚未执行，没有可交付的新DEV合并哈希。

### 源码、运行进程与加载资源分别核对

核查时间2026-11-30 09:15（本地时区）。以下均为只读程序/静态资源检查；未访问用户正文、语音、供应商设置或项目数据库。

| 层级 | 证据 | 能够证明的范围 |
|---|---|---|
| 源码DEV | `git rev-parse dev`=`8641488d...`，包含`9979c436...` | 源码已合入上轮修复 |
| 源码运行服务 | Vite PID13323、daemon PID13259均11月30日07:57启动；8765健康接口1.0.27/ok | 本机有源码服务在运行，后台无reload，不以其磁盘源码代替已加载后台模块 |
| Vite实时交付模块 | 禁用环境代理直连localhost:5173，index、Speech和commentary模块均200；Speech含Map消费游标、`sentences.unshift`，无旧`pendingCommentary` | 当前服务器交付包含上轮前端修复；不能证明用户已打开页面内存中的代码已更新 |
| 已安装/运行桌面包 | plist/ASAR/backend版本均1.0.26；主进程PID71432于11月27日10:52启动，Renderer PID71542指向该app.asar；8766健康1.0.26/ok | 这个桌面实例没有因DEV合入自动升级 |
| 包内前端/后台实现 | `backend/web_dist/assets/web-CUE8Z_vm.js`含`short:n&&n.length<=48`/旧Set；后台event_journal仍12条/256字且无commentary_full | 已安装包不含上轮9979实现，不能声称用户运行包已经修复 |

Vite Speech模块响应SHA256：`b668997f62c77e2b8f72f875d4c6a7f992d78a88dc57e21428d954bb9aaa97e5`；commentary响应：`209341472552e7b1080bc674bfce0cbc3cb0018f69d6a4035991ce5d56435379`。包内前端SHA256：`90171ddc4d23834c62d60482cbb1551c78e9ee1451d33a1c9c7e986c6755d9f7`；包内event_journal：`e30ee7e31c6ee30ec71c2168b7d213a9e49a9be2f06d184054f2bdf3feb672e9`。原始结构化证据在任务工作树 `tmp/long-caption-regression/runtime-report.json`。

**运行版本局限**：没有证据确认用户这次具体使用的是上述桌面包、源码页面、缓存中的旧页面还是其他设备。不能将包未升级断言为此次反馈的唯一原因；也不能把本轮隔离环境通过声称为用户设备已恢复。没有擅自更新包、重启用户进程、刷新用户标签页或调用真实供应商。

### 分层复现与根因

显示：包含上轮修复的DEV里，合成短正文6字、刚超原边界49字、长正文2406字，无论普通答案`message.content`还是`phase=commentary`小正文，都能经过真实 `createAssistantStore` 完整显示。没有发现本次源码把它们改成思考类型或按长度丢弃；包内旧48字筛选是单独的旧版本问题。

播报：在同一个React批次中通过真实store投递 `TEXT_MESSAGE_START → TEXT_MESSAGE_CHUNK → TEXT_MESSAGE_END`，页面首次提交看到的就是 `status=succeeded`。`DigitalPersonSpeech` 的新ID分支原来无条件执行 `speechTracking(reply.id, reply.status !== 'running')`，使 `suppressed=true`；随后 `if (!settings || tracked.current.suppressed) return`，TTS初始化即使成功也不会进 `enqueue`，没有请求、没有音频、没有错误。该判断没有字符阈值，6字和长正文均可完全不播报。`tmp/long-caption-regression/batching.test.tsx` 与新增正式测试在修复前分别证实0入队/断言失败。

该门控在9979之前已经存在，**没有证据证明是9979新引入**。此前用例每一阶段单独`act`强制渲染running；Chromium也只注入running消息并模拟原生回执，因此漏测“事件完成快于一次渲染”的真实路径。这次按用户反馈修复已证明的遗漏，保留对具体用户运行版本的上述限制。

最小修复：store只在本客户端实时START或正文chunk建立内存 `live_started` 标记，普通历史hydrate不产生该标记；播放器进入会话时记住已有消息ID。已挂载期间新收到的实时回复，即使首见已完成，也可进入既有串行队列；初始历史、分页历史、同会话重新挂载均不借标记重播。未改变LLM事件字段、正文/思考筛选、TTS provider、长度预算、AudioContext初始化、队列调度或静音/取消策略。

### 阈值与失败行为

本次错误门控对**任意长度**生效，不是49字或TTS单次上限。上轮已移除的小正文首句48字过滤与历史12条/256字投影仍保留修复。既有自动播报安全预算：MOSS60、OmniVoice80、腾讯120、其他160个JS UTF-16单位，后台单请求1200个Python字符；来源分别为 `utils/speechOutput.ts::streamingSpeechLimit/takeSpeechSentences`、`api/speech_output.py::Synthesis` 和 `services/speech_output.py::start`。这些是仓库预算/校验，不能宣称是所有供应商统一硬限制。既有失败回调继续呈现错误和可重试剩余段，停止仍取消本轮；本轮未上传合成数据给真实供应商。

### 本轮改动与验证

改动文件：`apps/web/src/stores/assistantStore.ts`、`apps/web/src/components/digital-person/DigitalPersonSpeech.tsx`、新增 `apps/web/tests/digitalPersonSpeechLive.test.tsx`、`docs/code-map/chat.md`及本记录。

先补失败回归，再最小修复：真实store + StrictMode下6/49/2406字普通答案和小正文，同批完成时完整显示在TTS前、分段≤160、串行完成不漏字/不乱序/不重复；长分析和空白无播放。另测设置异步初始化晚于回复完成、历史hydrate、带实时标记的旧缓存重挂载、静音、面板拦截、用户停止；现有测试继续覆盖TTS失败重试和预取/取消。

聚焦7文件108项通过：`digitalPersonSpeechLive.test.tsx`、`digitalPersonSpeech.test.tsx`、`digitalPersonCommentary.test.ts`、`digitalPersonCaptions.test.tsx`、`speechOutput.test.ts`、`assistantStoreTimeline.test.ts`、`chatSessionStore.test.ts`。Node24.18.0，`--test-concurrency=2`；DOM断言检查0违规，变更文件lint通过，生产构建通过（仅存量大包/动态导入告警）。日志保存在任务工作树 `tmp/long-caption-regression/`。本轮未改后台，沿用上轮后台验证，不伪称重新运行。

补充Home/语音保护/主动播报3文件39项通过，本轮合计147项聚焦测试通过。没有并发启动全量测试。

Chromium 151.0.7922.10隔离渲染真实`createAssistantStore`、字幕组件、播放器，使用同批同步START/CHUNK/END，首次可见状态均为succeeded（没有人为插入running渲染）。桌面1440px、移动320/390/1023px及断点1024px共30场景通过。模拟TTS API返回本地生成的120ms PCM，真实AudioContext解码、串行排程、播放回调和所有AudioBufferSource结束后busy归零；不是只返回done且无音频，也不是伪造原生语音完成。

| 合成输入 | 普通正文TTS批次 | 小正文TTS批次 | 各宽度结果 |
|---|---:|---:|---|
| 6字 | 1 | 1 | 完整显示在首个TTS调用前；audioStarted=true；最终idle |
| 49字 | 2 | 1 | 每段≤160，输入重组逐字一致，无重复/漏字/乱序 |
| 2406字 | 16 | 20 | 每段≤160，输入重组逐字一致，无重复/漏字/乱序，全部排程播放至结束 |

实际查看1440/320/390/1023/1024px截图，字幕自然换行、原容器滚动，长正文尾巴可达，无页面横向溢出和页面脚本错误。仅测试页面顶部带合成控制按钮，未写入产品界面。结构化结果与截图：任务树 `tmp/long-caption-regression/browser-results.json`、`<宽度>-answer.png`和`<宽度>-commentary.png`；脚本及全部临时材料也只在该tmp目录。

验证范围局限：合成PCM只能证明文本到TTS调用、音频排程及结束链路；不代表真实供应商发音、时延、音色或真实设备声学听测已通过。未使用真实隐私正文或语音、未接入实际供应商、未检查已开用户页面内存缓存、未进行安卓真机验收。已安装1.0.26仍不含修复，需要后续正式更新含修复构建；本轮未替换该包。本轮开发分支待下游审核合并DEV，未合main、未推送。

追加不可变基线复核：从`git show 8641488d:.../DigitalPersonSpeech.tsx`提取原播放器到tmp，不还原或覆盖源码；真实store+字幕在6/49/2406字两种正文的6个场景均完整显示，但TTS入队0。证据`tmp/long-caption-regression/baseline-matrix.log`；修复后对应正式回归及Chromium场景均进入队列并结束。
