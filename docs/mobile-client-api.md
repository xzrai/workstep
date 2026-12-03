# 移动客户端接口与断线联调

普通任务以服务端返回的 `Task.id` 定位。收到创建响应后立即持久化网关或宿主地址、账号、设备、宿主项目 ID 和任务 ID。普通任务创建没有客户端幂等键；若提交回执丢失，现有接口只支持查询候选任务并由用户核对。

## 建立会话

| 入口 | 请求顺序 |
| --- | --- |
| 网关账号 | 向网关源站 `POST /api/auth/login`，JSON 为 `{"username":"…","password":"…"}`。保存响应 Cookie，响应体含 `user`、`csrf_token`。已有登录用 `GET /api/auth/session` 核验；退出用 `POST /api/auth/logout` 并带 `X-CSRF-Token`。 |
| 选择授权范围 | 在网关源站 `GET /api/devices` 或 `GET /api/projects`，按所选授权调用 `GET /api/devices/{device_id}/access` 或 `GET /api/projects/{平台项目ID}/access`。响应含 `url`、`ticket`、`expires_in`。 |
| 进入工作区 | 校验返回地址与网关同源、路径匹配所选设备。在返回的工作区根地址下 `POST api/remote/redeem`，以 `application/x-www-form-urlencoded` 发送 `ticket`。接收 303 上的全部 Set-Cookie。原生 HTTP 和 WebSocket 共用按域和路径匹配的 Cookie 容器，路径式网关分别为 HTTP 和 WS 签发 Cookie。 |
| 获取项目 | 工作区 `GET api/remote/session` 返回最终的 `workspace_scope`。设备范围调用 `GET api/project/list`；项目范围从 `projects[]` 或顶层取 `host_project_id`，逐项 `GET api/project/{host_project_id}/summary`。业务查询和订阅中的 `project_id` 都用这个宿主 ID。 |
| 宿主地址直连 | 访问宿主 `GET /api/remote-project/access/status`。需要访问密钥时 `POST /api/remote-project/access/unlock`，JSON 为 `{"password":"…"}`，保存 Cookie。可用的网关账号登录入口为宿主 `/gateway/login`。直连业务前缀为 `/api`，WS 为 `/ws`；按当前宿主源发送 Origin。WebRTC 配对入口 `/p2p/{device_id}/` 使用独立引导页及 DataChannel。 |

项目范围写操作先检查所选项目的 `access_level=edit`。有 `permissions` 数组时按具体操作查键，例如 `session.create`、`session.chat`、`task.create`、`task.run`、`task.chat`；任务创建还要求 `task_create`，创建并立即启动还要检查 `task.start_on_create`。服务端 403 时重新读取授权。工作区 401 时使用平台 Cookie 按原范围重新取票、兑换一次；平台登录失效则重新登录，核对账号后再恢复待处理记录。

## 聊天、任务与订阅

下表路径相对业务前缀。路径式网关的前缀为 `/workspace/{device_id}/api`。每个请求都带 `?project_id=P`，其中 P 是宿主项目 ID。S、T、M 分别代表会话、任务、消息 ID。请求体默认 JSON。

| 操作 | 方法和路径 | 输入或结果 |
| --- | --- | --- |
| 选工作流 | GET `/workflow/list` | 从 `workflows[].id` 选择 W |
| 查找、创建项目聊天 | GET 或 POST `/chat-sessions` | 列表取 `sessions[]`；创建传 `{"project_id":"P","title":"联调"}`，保存返回的 `id` 为 S |
| 发送聊天 | POST `/chat-sessions/S/chat` | `{"project_id":"P","content":"检查进度"}`，带 `Idempotency-Key`。发送前持久化 S、正文和键，同一条发言重试时复用三者。回执含 `turn_id`、`assistant_message_id` |
| 读取聊天 | GET `/chat-sessions/S` | 可追加 `&limit=50&offset=0`。单条事件用 GET `/chat-sessions/S/messages/M/events`，追加 `&cursor=0`，按响应 `next_cursor` 翻页 |
| 创建任务 | POST `/task/create` | `{"workflow_id":"W","title":"移动联调","description":"检查进度","auto_start":false}`。返回 Task，保存 `id` 为 T。希望立即执行且有授权时设 `auto_start:true` |
| 启动已有任务 | POST `/task/run` | `{"task_id":"T","prompt":"开始执行"}`。回执不明时先查 T 当前状态 |
| 列表、详情、进度 | GET `/task/list`、GET `/task/T` | 列表取 `tasks[]`，可按 `workflow_id` 筛选；详情取 `status`、`steps[].step_key/status`、`active_workflow_run_id`。已归档列表追加 `&archived=true` |
| 任务内聊天及历史 | POST `/task/T/chat`、GET `/task/T/history` | 发言带 `Idempotency-Key` 和 `{"content":"汇报进度"}`；历史取 `messages[]`，按 limit/offset 翻页。GET `/task/T/messages/M/events` 支持消息级 cursor |

路径式网关连接 `wss://网关/ws/workspace/{device_id}?project_id=P`。连接打开及重连后均发送完整订阅，示例中 T 为当前详情任务，S 为打开的聊天。只看列表时可把任务 ID 放入 `status_only_task_ids`。实时消息使用 AG-UI，按项目和任务或会话 ID 分派。

```json
{"type":"subscribe","project_id":"P","task_ids":["T"],"status_only_task_ids":[],"session_ids":["S"],"channels":["task_board"]}
```

## 断线验收

1. **拿到 T 后切网或杀进程。** 在专用测试项目启动任务，记下 T。恢复时重新核验登录和 P，连接 WS、订阅 T，并 GET 同一个 T 的详情和历史。加载快照期间若收到进度事件，合并完成后再刷新详情，避免较早响应覆盖新状态。验收时对照 Web 的任务 ID、运行轮次和各步骤状态，抓取请求确认恢复期间没有 create/run。消息级 cursor 只用于对应消息的历史分页。
2. **服务端已建任务，客户端未收到回执。** 在测试客户端丢弃一次成功的创建响应，保留提交前写入的本地待核对记录。应用重开后只查任务列表，以流程、标题、创建者和时间缩小候选，由用户选定 T 后读取详情。候选缺失或重名时保留待核对状态。验收应看到一次 create；整个恢复过程不应产生第二个任务。当前协议无法根据本地请求 ID 唯一反查 T。新建聊天会话丢失回执时同样先查会话列表。
3. **聊天回执丢失。** 在已有 S 中丢弃一次发送响应，以同一 S、正文和键重发。核对同一 turn_id 及 assistant_message_id，重载历史应只有一轮。
4. **权限或身份变化。** 分别用只读和可编辑项目账号联调；只读账号能读取获准内容，写请求应被拒绝。让工作区会话过期后重新兑换，再读取原 T。账号或项目已变更时停止恢复该记录。

实现入口为 Web 的 `api/{task,conversations,project}.ts`、`stores/gatewaySessionStore.ts` 和 `hooks/useWebSocket.ts`。后端对应 `apps/daemon/api/{task,chat_session,remote_project}.py`、`apps/gateway/src/gateway/api/{identity_api,remote_access_api}.py`。可复跑的测试位于 daemon 的 `test_api_contracts.py`、`test_gateway_project_task_actions_scope.py`、`test_chat_session.py`、`test_main.py`、`test_remote_project.py` 以及 gateway 的 `test_remote_session_renewal.py`。
