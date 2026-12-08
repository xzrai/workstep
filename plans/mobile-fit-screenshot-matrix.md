# Web 和 Gateway 移动端问题页截图验收

配套方案见 [Web 工作台与 Gateway 移动端改造计划](mobile-fit-web-gateway.md)。交付范围为 Web 工作台、Gateway 门户与管理后台中确认有移动端适配问题的网页。排查时覆盖功能页和关键交互状态，只有复现问题的页面进入前后截图交付。Gateway 已优先改造，Web 工作台保留首轮基线。

## 交付标准

- 每个问题页独立交付改造前和改造后原图。一个页面有多个问题时，按触发状态逐一配对。普通回归页只保留排查记录。
- 网页以 320px、390px 为逐页截图宽度。每项实际改动追加 375、768、1023、1024、1440px，其中 1440px 对照桌面基线。全部操作在移动网页入口执行。
- 每对截图使用相同路由、演示数据、账号角色、语言、主题、操作步骤和滚动位置。改造前保存问题发生时的状态，改造后走相同步骤并截图证明结果。例如批量操作要拍同一选中状态，日期要拍同一已填时间范围，软键盘要拍同一字段聚焦。
- 使用真实工作台和 Gateway 服务加载各自生产构建。记录构建版本或提交、浏览器、视口、测试步骤和结果。
- 以同一案例编号保存前后图，例如 `before/gateway-users/320/selected.png` 与 `after/gateway-users/320/selected.png`，使用运行截图原图。新增截图统一放在 `tmp/mobile-fit-audit/`。权限、网络或测试数据不足时记录对应步骤与缺口。

## Gateway 紧凑版实跑对照

### 起止时间同行

用量统计、审计记录和供应商对账的起止值在同一行。320px 下日期输入为 13px，两端完整显示，控件触控高度至少 44px。报告正文嵌入原版、分行版和最新版截图。 [带图报告](<../tmp/mobile-fit-audit/gateway-latest-report/Gateway 移动端改造对照报告.html>) · [Chrome 检查记录](../tmp/mobile-fit-audit/inline-dates/gateway/checks.json)

### 门户菜单与登出避让

移动门户顶栏只露出菜单入口，登出移入菜单底部的独立分区。桌面保留独立登出入口。Chrome 实跑逐页检查 7 个共享顶栏页面，确认登出在菜单关闭时不可见，展开后触控高度至少 44px 且与末条链接至少间隔 8px。测试账户通过菜单登出后，Gateway 会话接口返回 401。

| 关键状态 | 实拍 |
| --- | --- |
| 用户中心，菜单关闭 | [320px](../tmp/mobile-fit-audit/separated/gateway/account-320.png) |
| 用户中心，菜单展开和登出分区 | [320px](../tmp/mobile-fit-audit/separated/gateway/account-menu-open-320.png) |
| 设备门户，菜单展开 | [320px](../tmp/mobile-fit-audit/separated/gateway/devices-menu-open-320.png) |
| 后台用户批量操作及取消选择 | [320px](../tmp/mobile-fit-audit/separated/gateway/users-selected-320.png) |
| 用量查询及清除筛选 | [320px](../tmp/mobile-fit-audit/separated/gateway/usage-320.png) |

后台另检查了菜单与用户中心入口、批量操作与取消选择，以及用量与审计的查询与清除筛选间距。 [检查结果](../tmp/mobile-fit-audit/separated/gateway/checks.json)

### 首版与紧凑版的空间差异

紧凑版在 320px 下将门户顶栏从首版的 167px 降到 65px，用户批量栏未选中时从 122px 降到 0px，选中后从 162px 降到 68px。1024px 和 1440px 的上述高度与首版相同。数据来自同一演示账户的实际页面。 [尺寸记录](../tmp/mobile-fit-audit/compact/gateway/spacing.json)

| 页面 | 首版常态 | 紧凑版常态 | 紧凑版交互状态 |
| --- | --- | --- | --- |
| 用户中心 | [首版](../tmp/mobile-fit-audit/after/gateway/account-320.png) | [菜单关闭](../tmp/mobile-fit-audit/compact/gateway/account-320.png) | [菜单展开](../tmp/mobile-fit-audit/compact/gateway/account-menu-open-320.png) |
| 设备门户 | [首版](../tmp/mobile-fit-audit/after/gateway/devices-320.png) | [菜单关闭](../tmp/mobile-fit-audit/compact/gateway/devices-320.png) | [菜单展开](../tmp/mobile-fit-audit/compact/gateway/devices-menu-open-320.png) |
| 用户管理 | [首版选中](../tmp/mobile-fit-audit/after/gateway/users-selected-320.png) | [未选中](../tmp/mobile-fit-audit/compact/gateway/users-unselected-320.png) · [选中后](../tmp/mobile-fit-audit/compact/gateway/users-selected-320.png) | [批量操作](../tmp/mobile-fit-audit/compact/gateway/users-menu-open-320.png) · [批量停用确认](../tmp/mobile-fit-audit/compact/gateway/users-confirm-320.png) |

Gateway 紧凑版生产构建、81 项专项回归和七档视口实跑通过。 [改造后全部原图](../tmp/mobile-fit-audit/compact/gateway/) · [实跑检查结果](../tmp/mobile-fit-audit/compact/gateway/checks.json)

## Gateway 改造前后实跑对照

同一隔离 Gateway 服务、同一账户、固定浏览器时间，依次加载改造前和首版改造后的生产构建。下面逐项列出 320px 原图，其余宽度和交互状态见 [改造前目录](../tmp/mobile-fit-audit/before/gateway/) 和 [首版改造后目录](../tmp/mobile-fit-audit/after/gateway/)。

320、375、390、768、1023、1024、1440px 共 112 对。Gateway 生产构建与 81 项相关回归通过，Chrome 实跑通过。设备门户使用无设备状态，企业登录和项目邀请使用失效链接状态。有效第三方授权与在线设备链路继续保留在排查台账中。

| 页面与状态 | 改造前 | 改造后 |
| --- | --- | --- |
| 设备门户导航 | [原图](../tmp/mobile-fit-audit/before/gateway/devices-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/devices-320.png) |
| 用户中心导航 | [原图](../tmp/mobile-fit-audit/before/gateway/account-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/account-320.png) |
| 项目分享与添加导航 | [原图](../tmp/mobile-fit-audit/before/gateway/invitations-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/invitations-320.png) |
| 失效项目邀请导航 | [原图](../tmp/mobile-fit-audit/before/gateway/invite-invalid-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/invite-invalid-320.png) |
| 创建平台分享导航 | [原图](../tmp/mobile-fit-audit/before/gateway/share-create-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/share-create-320.png) |
| 用户组 Skill 分配导航 | [原图](../tmp/mobile-fit-audit/before/gateway/groups-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/groups-320.png) |
| 第三方登录错误页导航 | [原图](../tmp/mobile-fit-audit/before/gateway/third-party-error-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/third-party-error-320.png) |
| 客户端下载登录入口 | [原图](../tmp/mobile-fit-audit/before/gateway/download-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/download-320.png) |
| 用户管理 · 选中 | [原图](../tmp/mobile-fit-audit/before/gateway/users-selected-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/users-selected-320.png) |
| 用户管理 · 批量停用确认 | [原图](../tmp/mobile-fit-audit/before/gateway/users-confirm-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/users-confirm-320.png) |
| 用量统计 · 起止值 | [原图](../tmp/mobile-fit-audit/before/gateway/usage-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/usage-320.png) |
| 用量统计 · 日期弹层 | [原图](../tmp/mobile-fit-audit/before/gateway/usage-date-open-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/usage-date-open-320.png) |
| 审计查询 · 起止值 | [原图](../tmp/mobile-fit-audit/before/gateway/audit-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/audit-320.png) |
| 审计查询 · 日期弹层 | [原图](../tmp/mobile-fit-audit/before/gateway/audit-date-open-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/audit-date-open-320.png) |
| 用量供应商对账 · 起止值 | [原图](../tmp/mobile-fit-audit/before/gateway/reconciliation-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/reconciliation-320.png) |
| 用量供应商对账 · 日期弹层 | [原图](../tmp/mobile-fit-audit/before/gateway/reconciliation-date-open-320.png) | [原图](../tmp/mobile-fit-audit/after/gateway/reconciliation-date-open-320.png) |

## 已确认问题页

| 问题页 | 问题发生时的原图 | 改造后必须复拍 |
| --- | --- | --- |
| Web 会话工作台 | [320 长标题](../tmp/mobile-fit-audit/screenshots/web-chat-320.png) · [390 长标题](../tmp/mobile-fit-audit/screenshots/web-chat-390.png) | 同一长标题、同一组动作，验证完整标题入口和主要操作均可点 |
| Web 任务详情 | [320 执行分析标签截断](../tmp/mobile-fit-audit/screenshots/web-task-detail-320.png) · [390 同一任务](../tmp/mobile-fit-audit/screenshots/web-task-detail-390.png) | 同一任务、标题、状态、时间与 ID 数据，验证页签可辨识与可点击 |
| Gateway 用户管理 | [320 选中用户](../tmp/mobile-fit-audit/screenshots/gateway-users-selected-320.png) · [390 选中用户](../tmp/mobile-fit-audit/screenshots/gateway-users-selected-390.png) · [320 横滑后](../tmp/mobile-fit-audit/screenshots/gateway-users-scroll-320.png) | 选中同一用户后可直接取消选择或打开批量操作，另拍确认窗口 |
| Gateway 用量与统计 | [320 已填时间范围](../tmp/mobile-fit-audit/screenshots/gateway-admin-usage-320.png) · [390 已填时间范围](../tmp/mobile-fit-audit/screenshots/gateway-admin-usage-390.png) · [320 日期弹层](../tmp/mobile-fit-audit/screenshots/gateway-usage-date-picker-320.png) | 两端日期与分钟均读得全，另拍日期弹层及确认后的值 |
| Gateway 客户端下载 | [320 登录入口](../tmp/mobile-fit-audit/screenshots/gateway-download-320.png) · [390 登录入口](../tmp/mobile-fit-audit/screenshots/gateway-download-390.png) · [尺寸测量](../tmp/mobile-fit-audit/final-mobile-check/empty/report.md) | 同一首屏验证登录入口的有效触控范围，保持下载筛选可用 |
| Web 文件预览 | [320 工具栏裁切](../tmp/mobile-fit-audit/screenshots/web-file-preview-320.png) · [390 同一文件](../tmp/mobile-fit-audit/screenshots/web-file-preview-390.png) | 同一 Markdown 文件展示完整的主要操作，另拍切换原文状态 |
| Gateway 设备门户 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-devices-320.png) | 验证同一角色可发现用户中心与管理入口 |
| Gateway 用户中心 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-account-320.png) | 验证完整当前入口和其余可用入口 |
| Gateway 项目分享与添加 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-project-invitations-320.png) | 验证当前项和导航入口均能通过触控访问 |
| Gateway 项目邀请接受 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-project-invite-invalid-320.png) | 同一失效邀请状态验证头部导航，另复验有效邀请 |
| Gateway 创建平台分享 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-share-create-320.png) | 同一角色和表单首屏验证头部导航可达 |
| Gateway 用户组 Skill 分配 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-groups-320.png) | 同一页面和角色验证头部导航可达 |
| Gateway 第三方登录错误页 | [320 门户导航截断](../tmp/mobile-fit-audit/screenshots/gateway-third-party-invalid-320.png) | 同一错误状态验证可发现导航入口 |

## 排查台账 · Web 工作台

下表记录功能入口与已保存的走查截图。已有截图仅代表对应状态已采集，「待补」代表仍缺可判断该状态的实跑证据。

| 功能页 | 已有改造前原图 | 逐页配对的操作或状态 |
| --- | --- | --- |
| 首页 | [320](../tmp/mobile-fit-audit/screenshots/web-home-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-home-390.png) | 默认工作区、首次快速入门、关闭引导后的首屏 |
| 项目与导航 | [320](../tmp/mobile-fit-audit/screenshots/web-drawer-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-drawer-390.png) | 打开抽屉、切换项目、从当前页面返回 |
| 会话工作台 | [320](../tmp/mobile-fit-audit/screenshots/web-chat-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-chat-390.png) | 空态、长标题、会话菜单、输入与附件 |
| 任务列表 | [320](../tmp/mobile-fit-audit/screenshots/web-tasks-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-tasks-390.png) | 有任务的列表、新建表单及任务进入点 |
| 任务详情 | [320](../tmp/mobile-fit-audit/screenshots/web-task-detail-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-task-detail-390.png) | 长标题、身份与任务 ID、执行分析、步骤与产物、返回列表 |
| 流程画布 | [320](../tmp/mobile-fit-audit/screenshots/web-canvas-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-canvas-390.png) | 有节点与连线、画布工具栏、节点详情、助手、保存或关闭草稿 |
| 定时任务 | [320](../tmp/mobile-fit-audit/screenshots/web-schedules-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-schedules-390.png) | 列表、创建与详情表单 |
| 数据统计 | [320](../tmp/mobile-fit-audit/screenshots/web-statistics-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-statistics-390.png) | 业务统计、系统统计与筛选 |
| Git 管理 | [320](../tmp/mobile-fit-audit/screenshots/web-git-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-git-390.png) | 仓库列表、有变更的工作区及独立差异窗口 |
| 外观设置 | [320](../tmp/mobile-fit-audit/screenshots/web-appearance-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-appearance-390.png) | 字号放大、皮肤和语言切换 |
| 全局设置与项目设置 | [320 全局设置](../tmp/mobile-fit-audit/screenshots/web-settings-320.png) · [390 全局设置](../tmp/mobile-fit-audit/screenshots/web-settings-390.png) | 每个设置分区、长表单、保存按钮和关闭确认 |
| 数字中枢 | 待补 | 进入与返回、长内容、输入 |
| 文件预览 | [320](../tmp/mobile-fit-audit/screenshots/web-file-preview-320.png) · [390](../tmp/mobile-fit-audit/screenshots/web-file-preview-390.png) | 文件内容、长文件名、关闭与返回 |
| 共享任务详情 | [320 有效只读分享](../tmp/mobile-fit-audit/screenshots/web-shared-task-320.png) · [390 有效只读分享](../tmp/mobile-fit-audit/screenshots/web-shared-task-390.png) | 有效分享、任务页签和受限状态 |

## 排查台账 · Gateway 门户与后台

| 功能页 | 已有改造前原图 | 逐页配对的操作或状态 |
| --- | --- | --- |
| 登录 | [320](../tmp/mobile-fit-audit/screenshots/gateway-login-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-login-390.png) | 空表单、错误、密码框聚焦和成功跳转 |
| 首次初始化 | [390](../tmp/mobile-fit-audit/screenshots/gateway-setup-390.png) | 管理员注册表单、校验和提交结果 |
| 注册 | [320](../tmp/mobile-fit-audit/screenshots/gateway-register-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-register-390.png) | 注册表单与字段校验 |
| 待审核 | [320](../tmp/mobile-fit-audit/screenshots/gateway-pending-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-pending-390.png) | 审核状态与返回 |
| 用户邀请 | [320 失效邀请](../tmp/mobile-fit-audit/screenshots/gateway-user-invite-invalid-320.png) · [390 失效邀请](../tmp/mobile-fit-audit/screenshots/gateway-user-invite-invalid-390.png) | 有效或失效用户邀请 |
| 企业授权 | [320 无效请求](../tmp/mobile-fit-audit/screenshots/gateway-third-party-invalid-320.png) · [390 无效请求](../tmp/mobile-fit-audit/screenshots/gateway-third-party-invalid-390.png) | 有效授权请求与第三方返回 |
| 桌面登录页 | [320 无效请求](../tmp/mobile-fit-audit/screenshots/gateway-desktop-login-invalid-320.png) · [390 无效请求](../tmp/mobile-fit-audit/screenshots/gateway-desktop-login-invalid-390.png) | 有效登录请求与无效请求状态 |
| 我的 WorkStep／设备选择 | [320](../tmp/mobile-fit-audit/screenshots/gateway-devices-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-devices-390.png) | 空态、在线设备选择、远程工作区 |
| 客户端下载 | [320](../tmp/mobile-fit-audit/screenshots/gateway-download-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-download-390.png) | 登录入口、系统与架构筛选、操作路径 |
| 用户中心 | [320](../tmp/mobile-fit-audit/screenshots/gateway-account-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-account-390.png) | 用户信息、用量与安全设置 |
| 项目分享与添加 | [320](../tmp/mobile-fit-audit/screenshots/gateway-project-invitations-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-project-invitations-390.png) | 申请、创建和有效邀请接受 |
| 项目邀请接受 | [320 无效邀请](../tmp/mobile-fit-audit/screenshots/gateway-project-invite-invalid-320.png) · [390 无效邀请](../tmp/mobile-fit-audit/screenshots/gateway-project-invite-invalid-390.png) | 有效与失效邀请 |
| 创建平台分享 | [320 表单](../tmp/mobile-fit-audit/screenshots/gateway-share-create-320.png) · [390 表单](../tmp/mobile-fit-audit/screenshots/gateway-share-create-390.png) | 创建表单、权限和创建结果 |
| 平台公开分享 | 待补 | 匿名分享、访问验证与查看 |
| 用户组 Skill 分配 | [320](../tmp/mobile-fit-audit/screenshots/gateway-groups-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-groups-390.png) | 列表、选择和确认 |
| 管理概览 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-390.png) | 首屏、打开导航抽屉 |
| 用户管理 | [320 选中用户](../tmp/mobile-fit-audit/screenshots/gateway-users-selected-320.png) · [390 选中用户](../tmp/mobile-fit-audit/screenshots/gateway-users-selected-390.png) | 有数据、选中、批量操作、回收站、宽表末列 |
| 管理员权限 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-admins-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-admins-390.png) | 搜索和角色授权窗口 |
| 设备管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-devices-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-devices-390.png) | 设备列表、筛选与单条操作 |
| 设备组与部门归属 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-device-groups-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-device-groups-390.png) | 分组列表和选择窗口 |
| 设备批量作业 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-device-operations-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-device-operations-390.png) | 作业创建、记录与详情 |
| 项目管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-projects-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-projects-390.png) | 有数据、筛选和操作 |
| 用户与用户组权限 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-permissions-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-permissions-390.png) | 授权选择和确认 |
| 网关平台权限 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-platform-permissions-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-platform-permissions-390.png) | 权限列表、授权窗口与批量状态 |
| 平台分享管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-shares-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-shares-390.png) | 有数据、状态筛选和分享详情 |
| 供应商管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-providers-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-providers-390.png) | 搜索、状态筛选、编辑窗口 |
| 平台 Skill 管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-skills-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-skills-390.png) | 列表、创建和版本审核 |
| 用户组管理 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-groups-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-groups-390.png) | 分组、多选及更多菜单 |
| 用量与统计 | [320 已填范围](../tmp/mobile-fit-audit/screenshots/gateway-admin-usage-320.png) · [320 日期弹层](../tmp/mobile-fit-audit/screenshots/gateway-usage-date-picker-320.png) | 日期时间完整值、预设、应用与统计结果 |
| 审计记录 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-audit-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-audit-390.png) | 日期筛选、记录与详情 |
| 平台设置 | [320](../tmp/mobile-fit-audit/screenshots/gateway-admin-settings-320.png) · [390](../tmp/mobile-fit-audit/screenshots/gateway-admin-settings-390.png) | 各设置页签、保存及确认 |
