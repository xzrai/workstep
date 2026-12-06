# 流程引擎验收用例目录

28 类、175 项。每项通过条件是其对应真实操作中的断言全部成立；具体运行状态以本轮 HTML 报告为准。渠道机器人可按本轮范围显式排除，环境前提缺失必须标为阻塞。

## 01 创建与启动

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 01.01 | 单步骤启动 | creation_guards |
| 01.02 | 多步骤顺序执行 | context_bootstrap |
| 01.03 | 空流程拒绝启动 | creation_guards |
| 01.04 | 必填配置缺失 | creation_guards |
| 01.05 | 重复启动 | creation_guards |
| 01.06 | 两个任务同时启动 | concurrent_tasks |

## 02 首次上下文注入

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 02.01 | 系统规则 | context_bootstrap |
| 02.02 | 阶段提示词 | context_bootstrap |
| 02.03 | 任务描述 | context_bootstrap |
| 02.04 | 项目记忆 | context_bootstrap |
| 02.05 | 上游产物 | context_bootstrap |
| 02.06 | 模型实际使用所有来源 | context_bootstrap |

## 03 同阶段追加消息

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 03.01 | 完成后追加 | native_followup |
| 03.02 | 运行中追加 | live_message |
| 03.03 | 连续追加多条 | multiline_followups |
| 03.04 | 长文本换行附件 | attachment_followup |
| 03.05 | 原文完整持久化 | live_message |
| 03.06 | 回复顺序正确 | live_message |

## 04 原生会话复用

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 04.01 | 执行会话复用 | native_followup |
| 04.02 | 审核会话复用 | native_followup |
| 04.03 | 历史独有信息保留 | native_followup |
| 04.04 | 旧消息不重复注入 | native_followup |
| 04.05 | 原生会话失效恢复 | missing_native_session |

## 05 切换供应商

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 05.01 | 默认到指定 | provider_switch |
| 05.02 | 指定到默认 | provider_switch_back |
| 05.03 | 指定A到B | provider_record_changes |
| 05.04 | 同名模型跨供应商 | provider_record_changes |
| 05.05 | 旧供应商删除 | provider_record_changes |
| 05.06 | 执行审核新会话和完整上下文 | provider_switch |

## 06 切换引擎

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 06.01 | 引擎A到B | engine_switch |
| 06.02 | 引擎B到A | engine_switch_back |
| 06.03 | 切到不支持续办引擎 | stateless_switch |
| 06.04 | 引擎未安装 | configuration_guards |
| 06.05 | 运行中拒绝修改 | stop_resume |
| 06.06 | 新引擎阶段与历史交接 | engine_switch |

## 07 切换模型

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 07.01 | 同供应商换模型 | model_change |
| 07.02 | 不同上下文窗口 | model_window_switch |
| 07.03 | 模型能力不兼容 | model_capability_prerequisites（真实工具调用拒绝与恢复；未覆盖图片输入） |
| 07.04 | 模型不存在 | invalid_model |
| 07.05 | 会话保留或重建策略 | model_change |

## 08 显式重建会话

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 08.01 | 默认供应商重建 | reset_default |
| 08.02 | 非默认供应商重建 | reset_session |
| 08.03 | 清除旧会话秘密 | reset_session |
| 08.04 | 完整重新注入 | reset_session |
| 08.05 | 不误触发交接拦截 | reset_session |

## 09 上下文变化

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 09.01 | 任务描述更新 | context_changes |
| 09.02 | 阶段提示词更新 | context_changes |
| 09.03 | 记忆更新 | context_changes |
| 09.04 | 上游文件更新 | upstream_update |
| 09.05 | 删除上下文 | remove_memory |
| 09.06 | 新值替代旧值 | context_changes |

## 10 产物交接

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 10.01 | 单文件 | context_bootstrap |
| 10.02 | 多文件 | parallel_join |
| 10.03 | 缺失文件 | artifact_missing |
| 10.04 | 空文件 | artifact_empty |
| 10.05 | 大文件 | artifact_large |
| 10.06 | 同名文件分支隔离 | parallel_same_name |
| 10.07 | 下游使用更新版本 | upstream_update |

## 11 自动审核

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 11.01 | 首次通过 | context_bootstrap |
| 11.02 | 驳回返工通过 | auto_review_rework |
| 11.03 | 驳回达到上限 | auto_review_limit |
| 11.04 | 审核模型报错 | review_provider_error |
| 11.05 | 审核输出无法解析 | review_invalid_json |
| 11.06 | 切换后审核上下文正确 | engine_switch |

## 12 人工审核

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 12.01 | 人工通过 | manual_review |
| 12.02 | 附意见驳回 | manual_review |
| 12.03 | 返工再次审核 | manual_review |
| 12.04 | 重复审核点击 | review_races |
| 12.05 | 旧审核不能影响新轮次 | review_races |
| 12.06 | 审核权限限制 | gateway_workflow |

## 13 停止与续办

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 13.01 | 生成中停止 | stop_generation |
| 13.02 | 工具中停止 | stop_resume |
| 13.03 | 等待审核时停止 | review_stop |
| 13.04 | 停止后续办 | stop_resume |
| 13.05 | 重复停止 | review_stop |
| 13.06 | 子进程退出无迟到输出 | stop_resume |
| 13.07 | 停止后人工完成阶段与主任务收尾 | stopped_step_completion |

## 14 重试与恢复

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 14.01 | 失败重试 | retry_failed_message |
| 14.02 | 只重试失败步骤 | retry_failed_message |
| 14.03 | 成功步骤不重复 | retry_failed_message |
| 14.04 | 用户要求保留 | retry_failed_message |
| 14.05 | 重试上限 | retry_failed_message |
| 14.06 | 外部副作用不重复 | retry_failed_message |

## 15 并行与汇合

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 15.01 | 分支实际重叠 | parallel_join |
| 15.02 | 等待全部前序 | parallel_join |
| 15.03 | 一支失败 | parallel_failure |
| 15.04 | 一支停止 | parallel_stop |
| 15.05 | 不同完成顺序 | parallel_completion_orders |
| 15.06 | 分支产物隔离 | parallel_join |
| 15.07 | 汇合只启动一次 | parallel_join |

## 16 条件与返回线

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 16.01 | 各分支命中 | branch_right |
| 16.02 | 无匹配条件 | artifact_missing |
| 16.03 | 多条件同时命中 | branch_both |
| 16.04 | 返回上游返工 | feedback_rounds |
| 16.05 | 多轮循环 | feedback_rounds |
| 16.06 | 循环上限 | feedback_rounds |
| 16.07 | 每轮产物审核归属 | auto_review_rework |

## 17 手动与自动推进

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 17.01 | 自动连续推进 | parallel_join |
| 17.02 | 手动阶段等待 | context_bootstrap |
| 17.03 | 手动启动下游 | context_bootstrap |
| 17.04 | 重复启动下游 | duplicate_manual_start |
| 17.05 | 混合推进 | context_bootstrap |
| 17.06 | 结束节点收尾 | manual_review |

## 18 幂等与竞争

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 18.01 | 重复请求键 | idempotent_resume |
| 18.02 | 不同请求键同时续办 | simultaneous_followups |
| 18.03 | 停止完成竞争 | stop_generation |
| 18.04 | 审核取消竞争 | review_stop |
| 18.05 | 修改配置启动竞争 | config_start_race |
| 18.06 | 运行消息产物不重复 | idempotent_resume |

## 19 消息显示与历史

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 19.01 | 实时用户原文 | frontend_replay |
| 19.02 | 加载历史不消失 | frontend_replay |
| 19.03 | 实时历史合并去重 | frontend_replay |
| 19.04 | 消息顺序 | frontend_replay |
| 19.05 | 分页 | history_pagination |
| 19.06 | 刷新页面 | browser_recovery |
| 19.07 | 多客户端 | browser_recovery |

## 20 连接中断

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 20.01 | WebSocket断开 | reconnect_history |
| 20.02 | 断开期间继续运行 | reconnect_history |
| 20.03 | 重连补历史 | reconnect_history |
| 20.04 | 多次断连 | repeat_reconnect |
| 20.05 | 乱序重复事件 | frontend_replay |
| 20.06 | 历史接口失败重试 | browser_recovery |

## 21 重启与崩溃

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 21.01 | 运行时重建 | runtime_restart |
| 21.02 | 完整daemon重启 | cold_daemon_restart |
| 21.03 | 模型中强杀 | crash_recovery_generation |
| 21.04 | 工具中强杀 | crash_recovery_tool |
| 21.05 | 审核等待重启 | fresh_runtime_review |
| 21.06 | 恢复不重复执行 | fresh_runtime_review |

## 22 供应商与网络故障

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 22.01 | 超时 | network_fault_timeout |
| 22.02 | 断网 | network_fault_offline |
| 22.03 | 401和403 | network_fault_401 |
| 22.04 | 429与额度不足 | network_fault_429 |
| 22.05 | 5xx | network_fault_500 |
| 22.06 | 流式中断 | network_fault_stream_disconnect |
| 22.07 | 不完整响应 | network_fault_truncated |
| 22.08 | 恢复后续办与原文 | network_fault_truncated |

## 23 工具与授权

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 23.01 | 工具成功 | live_message |
| 23.02 | 工具失败 | tool_failure |
| 23.03 | 工具超时 | tool_timeout |
| 23.04 | 等待授权 | permission_allow |
| 23.05 | 同意与拒绝 | permission_deny |
| 23.06 | 授权中停止 | permission_cancel |
| 23.07 | 多工具调用 | multi_tool |
| 23.08 | 未授权操作拒绝 | permission_deny |

## 24 多任务多项目隔离

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 24.01 | 同流程多任务 | same_flow_isolation |
| 24.02 | 不同流程并行 | concurrent_tasks |
| 24.03 | 不同项目并行 | different_projects |
| 24.04 | 相同阶段名 | concurrent_tasks |
| 24.05 | 相同产物名 | different_projects |
| 24.06 | 提示词记忆会话消息隔离 | different_projects |

## 25 远程与权限

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 25.01 | 本机访问 | context_bootstrap |
| 25.02 | 远程网关 | gateway_workflow |
| 25.03 | WebRTC直连 | webrtc_workflow |
| 25.04 | 连接路径切换 | webrtc_workflow |
| 25.05 | 只读禁止执行 | gateway_workflow |
| 25.06 | 项目不能越界 | gateway_workflow |
| 25.07 | 过期身份拒绝 | gateway_workflow |

## 26 触发入口

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 26.01 | 定时触发 | scheduled_trigger |
| 26.02 | 渠道机器人 | channel_review_trigger（回环传输） |
| 26.03 | API和CLI | cli_trigger |
| 26.04 | 快捷按钮 | quick_action |
| 26.05 | 重复投递 | scheduled_trigger |
| 26.06 | 身份原文上下文 | context_bootstrap |

## 27 配置变化

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 27.01 | 运行中修改流程 | active_workflow_edit |
| 27.02 | 删除重命名阶段 | active_workflow_edit |
| 27.03 | 连接变化 | connection_edit |
| 27.04 | 审核配置变化 | active_workflow_edit |
| 27.05 | 新旧任务版本边界 | workflow_revisions |
| 27.06 | 无效图拒绝 | creation_guards |

## 28 负载与释放

| 编号 | 用例 | 可执行操作 |
|---|---|---|
| 28.01 | 多任务持续执行 | sustained_tasks |
| 28.02 | 高频消息 | high_frequency_messages |
| 28.03 | 长历史 | high_frequency_messages |
| 28.04 | 大量产物 | many_artifacts |
| 28.05 | 数据库繁忙时响应 | sqlite_contention |
| 28.06 | 结束失败停止后释放资源 | resource_cleanup |
