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
