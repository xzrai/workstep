# Gateway 开发与部署

## 整机访问权限

“访问整台设备”授予该设备工作区的全部操作权限，包括项目初始化、文件管理、任务、分享、引擎、本地供应商和本机设置；无需再分配设备业务权限，也不要求访问者是设备所有者。网关在建立和持续使用整机数据通道时核对用户状态、设备状态及个人／用户组授权，撤权或移出授权组后拒绝继续访问。daemon 仅对已认证网关通道产生的整机身份使用此语义，浏览器自报身份、项目及分享会话不能获得整机权限。

此授权不包含网关平台管理、设备授权分配或平台模型供应商资源；这些继续单独核权。协议中的 `device_owner` 字段为兼容既有通道格式保留，整机数据代理用它传递宿主操作能力，不修改数据库的设备所有者。实现入口为 Gateway `services/remote_access_api.py::proxy_remote_request`、daemon `services/authorization.py::current_access` 和 `api/gateway_platform.py::_settings_service`；回归覆盖 `test_remote_provider_scope.py`、`test_user_devices.py`、`test_gateway_policy.py`、`test_gateway_platform_settings.py` 和 `test_desktop_security.py`。

## 供应商模型获取与下发

超级管理员在「供应商管理 → 编辑供应商」的「允许模型」旁打开「获取模型」。网关使用已保存的地址与凭据获取列表；更改连接配置时需先保存。支持搜索、勾选和全选，点击「应用到表单」只修改编辑草稿，点击「保存供应商」才写入并下发。已有手工填写的模型仍可选择，部分协议获取失败不会清空已有选择。工作台仅展示已下发模型和网关管理入口提示。

`POST /api/admin/providers/{provider_id}/models/preview` 只预览，返回当前 `revision`、去重模型与脱敏的协议错误；`PUT /api/admin/providers/{provider_id}/models` 接收 `revision` 与 `models`，冲突返回 409，保留凭据和所选模型价格。接口继续要求超管、CSRF 和二次认证；预览通过异步 HTTP 获取并限制响应大小、模型数和分页。保存提升供应商和有效设备版本，由既有控制心跳签名加密下发，离线 PC 在重连后应用。

职责与测试入口见 [Code Map](code-map.md) 的“网关供应商模型选择”；上游使用模拟响应验证，不以此替代实际部署环境的供应商连通性验收。

## 飞书与 Lark 企业身份

管理后台「平台设置 → 组织同步与扫码登录」支持添加飞书／Lark 企业自建应用。填写企业 `Tenant Key`（开放平台返回的 `tenant_key`）、`App ID` 和 `App Secret`，分别控制应用、扫码登录和组织同步的启用状态。密钥沿用网关加密存储，列表不回显。`provider` 分别为 `feishu`、`lark`；登录、同步及管理 API 沿用现有 `/api/admin/identity-sources` 和 `/api/auth/external/{source_id}/…` 路径。

在对应开放平台配置页面展示的完整登录回调地址 `/api/auth/external/{source_id}/callback`。登录采用授权码和 PKCE S256、一次性 state，回调兑换使用相同地址；服务端读取真实 `tenant_key` 校验所属企业。登录与通讯录均以应用内 `open_id` 作为稳定 subject，沿用现有账号关联、禁用和设备授权策略；已同步成员登录不会重复创建账号。由于 `open_id` 随应用变化，已保存的飞书／Lark App ID 不可修改，更换应用须新建身份源。飞书使用 `accounts.feishu.cn`／`open.feishu.cn`，Lark 使用 `accounts.larksuite.com`／`open.larksuite.com`，不自动切换区域。

组织同步需授权读取部门、用户基础信息和通讯录授权范围，并设置应用的数据可见范围。复用「读取预览 → 选择组织／用户 → 检查变更 → 确认同步」、用户组映射、每天／每周计划、进度恢复与失败记录；当前不配置飞书通讯录实时回调。连接器分页读取部门、成员和授权范围，部门标识采用 `open_department_id`，多部门成员按 `open_id` 合并。已离职、离开企业或冻结的成员标记为不可用；只有明确证明读取范围完整时，才允许依据缺失数据推断移除，读取受限或分页失败不会当作空目录应用。

连接器职责为 `services/feishu_identity.py`，HTTP 使用异步 `httpx`，不在同步流程中引入官方 SDK 的同步 I/O。自动化覆盖 `tests/test_feishu_identity.py`（双区域、真实 API 回调、同一成员同步／登录、重放、应用 ID 固定、分页、受限权限与健康检查）及既有身份／组织同步测试。配置字段和入口见 Gateway Web `OrganizationSyncSettings`、`EnterpriseLoginChoices`，平台名称与后台链接集中在 `enterpriseProviders.ts`。

官方接口：[授权码](https://open.feishu.cn/document/authentication-management/access-token/obtain-oauth-code)、[用户信息](https://open.feishu.cn/document/server-docs/authentication-management/login-state-management/get)、[通讯录授权范围](https://open.feishu.cn/document/server-docs/contact-v3/scope/list)。真实租户的扫码、通讯录授权范围和同步结果仍需联调；本机渠道机器人需另行配置，见[渠道机器人](channel-bots.md#飞书与国际版-lark)。

第三方系统登录授权：超级管理员在「平台设置 → 第三方登录授权」维护完整 HTTP/HTTPS 回调 URL；第三方从 `/auth/authorize` 发起登录，以 `code + request_id` 调用 `/api/auth/exchange` 一次兑换用户 ID、账号、显示名。详见 [第三方接入指南](gateway-third-party-login-integration.md) 和 [实现说明与流程图](../plans/gateway-third-party-login.md)。

Docker 部署使用根目录 `Dockerfile` 构建的 `workstep:latest` 共用镜像。
先取消 `docker-compose.yaml` 中 `gateway` 配置块的注释，再执行
`docker-compose -f docker-compose.yaml up -d --build gateway` 单独启动平台，默认宿主端口为 8700；
`workstep` 和 `gateway` 两个 service 可以同时运行，共用镜像并使用独立 Home。完整配置、共享依赖及持久化说明见 [容器运行时](container-runtime.md#同一镜像启动-workstep-或-gateway)。

生产部署、DNS/TLS、备份恢复、密钥与客户端回滚步骤见 [Gateway 运维手册](gateway-operations.md)。

Gateway 是独立 FastAPI 服务，`apps/gateway-web` 是独立门户。阶段 0、1 已完成，后续阶段仍在开发与验收。部署验收以 `plans/platform-gateway-development.md` 为准。

空平台使用 `POST /api/platform/setup` 一次性创建超级管理员及独立恢复管理员，并设置注册模式。`POST /api/auth/register` 遵循 `open`、`open_with_approval` 或 `closed` 策略；`POST /api/auth/login` 返回 CSRF token 并写入安全、HttpOnly Cookie。修改类请求在 `X-CSRF-Token` 传入该 token。登录后的 `POST /api/auth/password`、`POST /api/auth/logout` 管理自身会话；管理员可建号、审核与禁用用户。禁用管理员和重置密码需要先调用 `POST /api/auth/step-up` 以密码确认，确认有效五分钟。重置或禁用会撤销目标用户已有会话。生产访问须用 HTTPS；门户 `/auth` 和 `/account` 已接入初始化、注册、登录、改密与注销。

超级管理员可在短时二次认证后调用 `POST /api/admin/users/{user_id}/roles` 授予平台或部门范围的 `identity_admin`，也可授予平台范围的 `super_admin`。平台范围的身份管理员可建号和管理用户；部门范围只可管理当前目录中属于指定部门的用户。管理员建号及密码重置后不强制改密；历史 `must_change_password` 标记不再参与访问校验，兼容响应固定返回 `false`。用户仍可在个人账户主动修改密码，账号状态、内容授权及管理员二次认证照常校验。恢复管理员的创建和登录写入 Gateway 审计表。 新增 `org_admin`（身份源或全组织）、`department_admin`（部门可递归）、`device_admin`（显式设备组或全设备）和范围只读的 `audit_admin`；原身份、Skills 管理员继续有效。设备部门与设备组在 `/admin/device-groups` 由超管设置，未归属设备不推断所属部门。组织管理员只能委派本组织部门范围的身份、部门与审计角色；部门管理员按用户、设备与项目范围管理内容授权和供应商分配。普通管理角色不自动产生内容访问权；超级管理员可访问全部有效设备和已发布项目，并使用全部已启用平台供应商。供应商全局配置仍为超管专属，分级管理员使用 `/api/admin/providers/assignment-catalog` 安全目录。

超级管理员通过 `POST /api/admin/identity-sources` 登记钉钉或企业微信身份源，凭据只引用服务进程的环境变量名 `secret_env`。钉钉的 `tenant_id` 填企业 CorpId，`client_id` 填应用 AppKey；企业微信的 `tenant_id` 填 CorpID，`agent_id` 填应用 AgentId。`POST /api/auth/external/{source_id}/start` 返回扫码授权 URL；已有 Gateway 会话可调用 `POST /api/auth/external/{source_id}/bind/start` 显式绑定。回调使用一次性 state，并按身份源、企业、稳定 subject 匹配。启用的企业身份源在首次授权成功后，无需预同步组织，不受账号密码自主注册策略影响；获取到真实显示名时，唯一同名的活跃平台账号会自动关联，没有匹配时新建活跃账号，多个同名候选时拒绝自动关联并提示管理员处理。同一身份源的不同成员不会因同名合并；成员 ID 回退值不参与显示名匹配。目录导入和人员事件复用相同匹配规则。已有外部身份始终按稳定绑定登录，不随改名切换账号。已有账号仍可通过已登录会话显式绑定。企业微信登录按成员 ID 查询姓名用于展示，姓名读取失败时回退显示成员 ID；目录停用及平台账号禁用仍阻止登录。`POST /api/admin/identity-sources/{source_id}/events` 幂等应用管理员导入的人员变更，`POST /api/admin/identity-sources/{source_id}/disable` 关闭扫码入口。当前目录导入及事件入口仅供管理员调用。
管理员可调用 `POST /api/admin/identity-sources/{source_id}/reconcile` 从身份源主动拉取部门和人员快照；服务每六小时自动对账，可通过 `WORKSTEP_GATEWAY_DIRECTORY_RECONCILE_SECONDS` 调整。对账失败保留原投影。钉钉主动拉取使用企业内部应用凭据及通讯录读取权限；企业微信应用须能读取可见范围内的部门与人员。启用厂商事件回调时，同时在创建身份源请求中填写 `callback_token_env` 和 `callback_aes_key_env`，其值为服务进程中的环境变量名；不把 Token 或 AES Key 写入数据库。将厂商回调地址设为 `/api/auth/external/{source_id}/events`。钉钉使用加密 JSON POST，企业微信使用 GET URL 验证及加密 XML POST。入口验签、解密和校验身份源后，将目录变更触发记录持久化并快速回应；后台立即对账，失败每分钟重试且重启后继续。重复事件依据解密正文去重。真实厂商联调尚未验收。

阶段 3A 的 Gateway 授权 API 已开始实现。服务首次启动会在数据目录生成仅服务进程可读的 `gateway-signing-key.pem`，`GET /api/platform/gateway-key` 提供公钥和 SHA-256 指纹；构建受管包时应把对应公钥文件用于固定指纹。设置 `WORKSTEP_GATEWAY_GATEWAY_ID`，与包内的 `gateway_id` 一致。浏览器已登录后调用 `POST /api/desktop/authorize` 获取仅含 code/state 的 `workstep://auth/callback`，Desktop 调用 `POST /api/desktop/token` 用 PKCE 兑换并登记 Ed25519 设备公钥。首次设备为待审批；超级管理员二次认证后调用 `POST /api/admin/devices/{device_id}/approve`，下次授权兑换返回 15 分钟的签名设备授权。
受管 Desktop 使用内置认证窗口打开 `/desktop/login`，钉钉登录可复用本机已登录账号；在主进程内拦截授权回调并校验固定 Gateway 公钥指纹；设备私钥使用 Electron 系统安全存储加密。审批后，Desktop 把签名设备授权及私钥证明提交给本机 daemon 的 `POST /api/managed/bootstrap`，daemon 校验 Gateway 签名和设备证明，再生成内存中的本机会话。受管模式的业务 HTTP 和 WebSocket 同时要求 Desktop 启动令牌与本机会话，仍在本机 loopback 处理；错误 Origin 被拒绝。本机会话失效时 daemon 返回专用 401 标记，Desktop 单飞重走网关登录与本机交接。超级管理员可在 `/admin/devices` 查看待审批设备，通过密码二次认证批准、停用或撤销。备份与迁移 Gateway 时须连同数据库保存 `gateway-signing-key.pem`；丢失密钥会使既有受管包公钥指纹不匹配。

受管安装包由部署者按网关固定配置构建后放入 Gateway 数据目录的 `releases/`。超级管理员密码二次认证后调用 `POST /api/admin/client-releases`，提交 `os`、`arch`、`version`、`filename`、`minimum_protocol_version`；Gateway 把文件复制为不可变发布副本，计算大小与 SHA-256，并用网关密钥签署规范化清单。`GET /api/client-releases` 和 `/devices/empty` 对所有用户提供同一网关的安装包及校验信息；下载链接不携带用户身份。发布前须核对安装包内的受管配置与本 Gateway ID、公钥 pin 及域名一致，安装包代码签名仍由 Desktop 发布流程负责。

控制 WebSocket `/ws/control`：Desktop 用设备密钥签署短期控制密钥委托，只把临时控制私钥交给本机 daemon；Gateway 发出一次性随机挑战，由 daemon 的临时密钥应答，并核对签名授权、设备/用户状态和用户设备关系。Gateway 维护单设备在线连接和历史；心跳超时、停用或撤销关闭连接。daemon 主动连接、心跳并退避重连；授权被拒后，本机控制状态通知 Desktop 重新登录。Gateway 在握手和心跳下发十分钟签名策略快照，daemon 校验固定网关公钥、用户/设备、期限和 revision 后缓存并回执；本机状态接口展示期限。策略编译覆盖用户与组的受控动作，实际业务门禁与统一权限入口见下文。
控制连接重连（2026-10-08）：首次登录仍使用 15 分钟设备授权。Gateway 在成功握手及每次心跳签发独立的 `control.reconnect` 凭据，绑定原授权摘要和临时控制公钥，有效 30 天并随心跳续期；daemon 仅在内存保存，重连仍必须应答新挑战。网关进程重启只要保留原数据库与签名密钥即可续连，无须重新登录；每次握手和心跳仍核对设备、用户与有效设备关系，撤销立即失效。默认心跳 20 秒，应答超时 10 秒，失败按 1/2/4 秒退避，最长 60 秒。旧客户端未获取续期凭据、凭据过期或 daemon 重启后仍需重新登录；更新后应重新登录一次建立新控制连接。

daemon 按当前请求的已验证来源和授权范围判断业务权限。仅持有普通网关账号会话时，创建任务需要该账号有效的签名策略授予 `task.create`。策略过期、未下发、用户不匹配或缺少能力时返回 403。
有效的超级管理员默认拥有全部受控动作权限：`task.create`、`project.publish`、`task.share`、`engine.install` 和 `provider.local`，无需另行分配能力，也不受普通用户或组的能力禁止规则限制。Gateway 在握手与心跳读取当前角色并下发签名策略；授予或撤销超管角色会提高关联设备 policy revision，撤销后恢复普通用户规则。设备、账号、会话有效性和签名校验仍然生效。

统一权限入口为 `/admin/permissions`（管理后台 → 用户与权限 → 权限管理），超级管理员可按用户或用户组分配、调整和撤销规则。目录覆盖设备访问、项目查看/编辑、模型供应商使用、创建任务、发布项目、创建分享、安装引擎、使用本地供应商，以及平台/组织/部门/设备组范围的管理员角色。全局和设备范围的五项业务动作均支持用户与组；项目范围支持 `task.create` 和 `share.create`，普通用户执行这些动作还需要相应项目访问。管理员角色的允许范围由目录限定。

`POST /api/admin/permissions` 统一接收 `subject_type`（user/group）、`subject_id`、`permission`、`scope_type`、`scope_id` 和 `effect`；全局/平台不传 scope_id。`GET` 返回旧入口与新入口的同一批有效授权，`DELETE /{assignment_id}` 复用原有撤销逻辑，保留恢复管理员、最后一名本地超管、CSRF 与二次认证保护。项目查看/编辑共用一条授权，调整访问级别不会新增重复授权。资源访问和管理员角色通过撤销控制，五项业务动作支持显式禁止。个人与当前有效组的业务规则合并，禁止优先；超级管理员拥有全部权限，不受普通业务禁止规则限制。组角色也由当前有效成员继承，移出组、停用组或账号后失效。

策略和供应商授权变更提高关联设备版本，下次控制心跳更新签名策略与加密供应商配置。超级管理员角色变更同时更新这两个版本。组供应商默认优先级为用户、用户组、设备；多个组默认按授权创建时间和 ID 稳定选择。网关授权名 `share.create` 对应 daemon 签名能力 `task.share`；任务创建与分享的项目允许/禁止列表均转换为宿主项目 ID 后签名下发，使用签名策略的请求遵守项目禁止优先。设备自行配置的供应商和模型不因网关权限或访问用户变化从目录和运行时移除；本地供应商管理仅检查宿主范围授权，不使用历史 `provider.local` 能力。网关下发供应商撤权后从该设备目录和运行时移除，已读出的旧供应商也不能继续通过模型调用入口。设备停用、撤销或账号停用关闭控制连接时，daemon 清空策略。统一列表展示直接规则，用户的组继承权限由后端实时计算。

桌面登录页支持本地密码及已启用的钉钉/企业微信身份源；扫码回调持久化一次性 state 与经过白名单约束的回跳路径，成功后返回原桌面登录页继续签发 code，失败后携带有限错误状态返回重试。待审核账号进入等待页。

阶段 4D 的 Gateway 组 API 在 `/api/groups`；外部部门映射组跟随目录同步，组项目关系仅授予 Skills 管理范围。`/api/admin/skills` 接收限额 ZIP 包并保存不可变版本，具有平台范围 `skill_admin` 或超级管理员角色且完成短时密码二次认证后才能上传、审核和授权版本；组长只能给本组已关联项目分配获授权的固定版本。设备控制心跳携带签名清单，PC 从固定网关按需下载并验签、校验包摘要和路径后落盘；`/api/admin/skills/applications` 可看项目应用状态。管理页面仍待完成。

本地开发使用 `uv run --project apps/gateway --group dev uvicorn gateway.app:app --host 0.0.0.0 --port 8766`。门户在 `apps/gateway-web` 执行 `yarn dev`，开发服务器将 `/api` 代理到 8766。构建后可设置 `WORKSTEP_GATEWAY_WEB_DIST` 为门户 `dist` 的绝对路径，让 Gateway 托管静态文件。默认 SQLite 位于 `~/.workstep-gateway/workstep_platform.db`，可用 `WORKSTEP_GATEWAY_DATA_DIR` 指定数据目录，或用 `WORKSTEP_GATEWAY_DATABASE_URL` 指定 `sqlite+aiosqlite` / `postgresql+asyncpg` 地址。启动执行 Alembic 迁移，未知版本拒绝启动，不会自动退回别的数据库。

SQLite 可在服务运行时执行 `uv run --project apps/gateway python apps/gateway/scripts/backup.py /安全位置/backup.db` 创建一致性备份；PostgreSQL 使用 `pg_dump`。数据库切换必须停机备份、迁移和校验。受管包可用 `apps/desktop` 的 `yarn bundle:managed` 生成签名配置，再用 `yarn dist:managed` 构建；前者需要 `WORKSTEP_GATEWAY_ID`、`WORKSTEP_GATEWAY_ORIGIN`、`WORKSTEP_GATEWAY_PUBLIC_KEY_FILE`、`WORKSTEP_MANAGED_SIGNING_KEY_FILE` 和 `WORKSTEP_MANAGED_BUNDLE_DIR`，后者需要最后一个变量。签名私钥只用于构建，不进入安装包。阶段 1 的受管设备实际连接仍待阶段 3B。

生产环境应为 Gateway 提供独立 HTTPS 域名。阶段 3C 的设备子域代理需要 `d-<device-id>.<gateway-domain>` 的通配符 DNS 和 TLS；数据代理已实现，生产验收仍以逐阶段计划为准。

本机验收可使用 HTTP：`http://localhost:8700`、回环 IP（如 `http://127.0.0.1:8700`、`http://[::1]:8700`）及 `.localhost` 子域。Gateway、受管包构建/验签、Desktop 登录与 daemon 连接共用这一规则；非回环地址仍要求 HTTPS。HTTP 使用 HttpOnly、SameSite Cookie，保留 CSRF 校验；HTTPS 的 Cookie 保留 Secure。设备票据绑定完整主机和端口，回环 IP 对应的设备入口生成 `d-<device-id>.localhost:8700`，控制和数据连接使用 WS，页面跳转与返回链接保留端口。

8700 本机服务使用独立数据目录 `~/.workstep-gateway-acceptance/8700`。先在 `apps/gateway-web` 执行 `yarn build`，在 `apps/web` 执行 `yarn build:gateway-share`，再从仓库根目录启动：

```bash
WORKSTEP_GATEWAY_DATA_DIR="$HOME/.workstep-gateway-acceptance/8700" \
WORKSTEP_GATEWAY_PUBLIC_ORIGIN=http://localhost:8700 \
WORKSTEP_GATEWAY_GATEWAY_ID=local-acceptance-8700 \
WORKSTEP_GATEWAY_PORT=8700 \
WORKSTEP_GATEWAY_WEB_DIST="$PWD/apps/gateway-web/dist" \
WORKSTEP_GATEWAY_WORKSPACE_WEB_DIST="$PWD/apps/web/dist-gateway-share" \
uv run --project apps/gateway --no-sync uvicorn gateway.app:app --host 0.0.0.0 --port 8700
```

打开 `http://localhost:8700/auth`；新数据目录需要先初始化管理员。相关行为测试：Gateway `test_local_gateway_origin.py` / `test_data_http.py`、daemon `test_gateway_local_origin.py`、Desktop `gateway-origin.test.cjs` / `managed-config.test.cjs`、Web `gatewayRemoteFrame.test.tsx`。

阶段 3C 已提供整机分配的基础接口：超级管理员二次认证后可用 `POST /api/admin/devices/{device_id}/users` 分配用户，或用 `POST /api/admin/devices/{device_id}/users/{user_id}/revoke` 撤销；用户在 `/devices` 查看自己的有效设备。配置 `WORKSTEP_GATEWAY_PUBLIC_ORIGIN=https://gateway.example.com` 后，在线设备的 `GET /api/devices/{device_id}/access` 返回独立子域 URL 与 60 秒 Ed25519 票据，票据绑定用户、设备和目标主机。浏览器向设备子域 `POST /api/remote/redeem` 提交表单票据，一次性兑换主机限定、HttpOnly、Secure 的设备会话；`GET /api/remote/session` 每次重新核对分配和在线状态。迁移 `0012_remote_access` 记录已用票据。设备会话通过验证后才允许进入数据代理；完整远程工作台验收仍待完成。

控制 WSS 可按需发出 `open_data` 命令，PC 随即向 `/ws/data` 回连并一次性提交短期 token；控制断开时数据连接随之关闭。

设备子域的 HTTP 和业务 WebSocket 请求现在由 Gateway 校验设备会话、当前分配和在线状态后，按流 ID 经数据 WSS 转发给 PC。PC 在进程内调用已有 FastAPI 应用，注入经过 Gateway 核验的用户身份；HTTP 正文和业务 WebSocket 消息分块传输，Gateway 不转发浏览器 Cookie 或伪造的操作者头。门户“打开电脑”会提交一次性票据，远程 Web 显示设备、用户、在线状态和返回入口。项目会话现在也经该数据通道加载宿主的完整 WorkStep Web，不再由门户复制任务列表/详情；首次只读取绑定项目摘要，进入原任务工作台，任务详情复用 `TaskDetailPage`，项目授权设置复用现有授权展示模块。PC 拒绝远程用户执行原生目录/桌面动作及无项目作用域的 FS 浏览，门户给出本机操作提示。完整流控、受管包端到端验收和更多接口边界检查仍待完成，阶段 3C 不可用于生产。

阶段 4A 的供应商控制面 API 已接入：超级管理员先用 `/api/auth/step-up` 确认密码，再用 `POST /api/admin/providers` 创建供应商，`PUT /api/admin/providers/{id}` 更新配置及轮换密钥，`POST /api/admin/providers/{id}/assign` 给用户或设备分配，`POST /api/admin/providers/{id}/assign/revoke` 撤销，`POST /api/admin/providers/{id}/disable` 停用。`GET /api/admin/providers`、`/{id}/assignments`、`/applications` 只返回非敏感目录、分配和设备应用状态。供应商 Key 在 Gateway 数据库中加密，控制连接用设备临时 X25519 公钥封装配置包；PC 校验网关签名、设备、用户、版本与期限，写入本机 `config.json` 并回执。PC 本地文件系统权限持有人仍能读取已下发 Key。配置/策略失效时受管供应商不可用；配置落盘或引擎刷新失败保留上一版本。远程请求保留签名的访问者元数据；供应商和模型选择统一读取项目所在设备已配置或已下发的目录，PC 校验该设备的有效下发策略，不按访问用户再次过滤供应商。未下发到目标设备的供应商不可选择。轻量 HTTP 调用重新校验当前凭据和模型目录，撤权或密钥轮换后的缓存配置不可继续使用。无法接入平台供应商的原生凭据引擎在受管模式下拒绝调用。

阶段 4B 的超级管理员在密码二次认证后可用 `POST /api/admin/device-operations` 提交 `install/update/rollback/refresh/test`、引擎 ID、确切版本、设备列表与并发数；`GET /api/admin/device-operations` 分页查询，`GET /api/admin/device-operations/{id}` 查看逐台状态，`POST /api/admin/device-operations/{id}/retry-failed` 仅重试失败或过期设备。命令在控制 WSS 上用 Gateway 密钥签名并绑定设备、动作、参数、幂等键和到期时间；PC 在执行前持久化收据，重复命令返回已有结果。安装/更新/回退仍走本机版本化运行时管理器的官方包目录和互斥逻辑，普通受管本地 API 的引擎管理动作由签名策略门禁拒绝。长时间安装的断线恢复与真实受管包验收仍待完成。

阶段 4C 的设备从标准化用量生成稳定 `usage_event_id`，先写本机 `usage-outbox.db`，控制 WSS 每批最多上传 100 条；Gateway 事务内写入幂等收据和账本，提交后才回复 `usage_ack`。断线或暂时失败保留原批次重发，重复 ID 不二次计量，非法事件进入本机拒收隔离。超级管理员可用 `GET /api/admin/usage` 按设备、用户、项目、供应商、模型和时间范围查询总量；响应含 `unmetered_count`，缺失用量不会显示为零。任务执行/审核、助手会话、协调器、提示词优化和提交信息生成已有用量入口；无 Token 回报的调用记为未完成计量。审计管理员可按组织、部门或设备组查询明细与汇总，作用域包含用户/原始发起人或显式设备归属；范围查询保留原始事件作为依据。账单导入/对账只向超级管理员开放；供应商自动拉账不在 V1 范围。用量和审计页可导出当前已授权的一页 CSV，空值保持未知，不额外读取全局账本。

测试：`uv run --project apps/gateway --group dev pytest apps/gateway/tests packages/gateway-protocol/tests`；协议模型变更后运行 `uv run --project apps/gateway python packages/gateway-protocol/scripts/schema.py` 并提交 `schema.json`。门户在 `apps/gateway-web` 运行 `yarn test && yarn build`。

管理请求失败审计由 Gateway 统一记录认证用户、路由模板、方法与状态，不记录正文、查询或路径参数；持久化失败保留脱敏日志收据。项目任务创建、复制、归档、恢复与删除的审计同写操作事务提交；远程请求拒绝或失败归属可信票据绑定的项目。模型调用与报表等后续批次的验收仍按剩余计划推进。

账本保留与归档：V1 默认不自动删除用量、账单、审计或幂等收据。日聚合队列处理完成后仅移除已处理队列项，原始账本仍保留，支持重建聚合和范围查询。归档使用一致性数据库备份并同时保存签名/加密密钥、配置和 Skills 文件；验明恢复可查询且可重建聚合后再按部署方明确保留期实施离线清理。不得直接以聚合完成为由删除明细或幂等收据。

### 平台分享的任务详情复用

`/share/{token}` 由 Gateway 提供原 WorkStep Web 的独立 `gateway-share` 构建；该构建以 `/workspace-assets/` 为资源基址，动态加载的 Markdown/Mermaid 资源也使用同一基址。配置 `WORKSTEP_GATEWAY_WORKSPACE_WEB_DIST` 指向 `apps/web/dist-gateway-share`，缺少构建时返回 503，不回退到重复的任务界面。门户内部导航到分享地址时重新加载这个服务端入口。

实际查看模块仍为 `SharedTaskView → TaskDetailPage`；`gatewayShareApi` 只替换传输，使用 Gateway 访客 Cookie/CSRF，不获取宿主全局 API 或 WebSocket。会话可恢复；没有公开分享 WebSocket 时每两秒串行刷新任务、最近历史和审核，已翻页历史与展开事件保留，撤权立即清除内容。读取包括执行报告、产物、任务限定 Git 历史/差异/目录；目录路径使用 `workspace:` 虚拟前缀，不返回主机绝对路径，隐藏文件、路径穿越及越界符号链接拒绝。

互动分享沿用原聊天、审核确认和交互表单；仅显示已接通的 Git 操作，工作区增删、凭据设置、合并恢复和文件编辑不在当前分享能力中。内部分享票据携带创建者当前授权的供应商范围与五分钟期限，宿主保留 `share:<id>` 访客身份；停用创建者、撤销分享权限或供应商授权会终止请求。整机与项目隧道均重新检查授权；授权等待后再次核对每台设备 32 条流的容量上限，防止并发请求越过限额。


## 常规启动与目录分层

在仓库根目录执行 `./start-gateway.sh 8700 dev`（后端自动重载），或 `./start-gateway.sh 8700 prod`。脚本构建 `gateway-web` 门户与 `web` 分享查看器，首页提供门户；按 Ctrl+C 停止。也可在 `apps/gateway` 执行 `uv run --no-sync uvicorn main:app --host 0.0.0.0 --port 8700`，已构建的前端目录默认从同仓库查找。生产部署仍需按运维文档设置数据目录、稳定 Gateway ID 和外部地址。

### 远程会话中的本机重启

“启动网关平台”项目快捷按钮调用 `./start-gateway.sh 8700 restart`，由 `scripts/gateway_restart.py` 将工作交给脱离发起会话的本机执行器；提交成功只表示已交接，断线不会取消重启。文件锁覆盖构建、停服、启动和恢复，重复点击会拒绝。

执行器在构建前登记独立进程归属，避免被发起它的 Daemon 关闭清理；登记失败时不停止旧网关。Gateway 服务和 WorkStep 新启动器均移除继承的 `WORKSTEP_PROCESS_OWNER`／`WORKSTEP_PROCESS_SCOPE`，其余环境配置保留，防止独立服务被旧 Daemon 的归属回收终止。真实隔离进程回归见 daemon `tests/test_process_recovery.py::test_gateway_worker_and_server_survive_daemon_shutdown`。

执行器先在独立目录构建门户和分享工作台，保存 Gateway、共享协议和信令源码快照，再验证导入及 SQLite 备份上的迁移。构建或预检失败时保留旧服务及旧静态资源。涉及数据库版本变化或非文件 SQLite 的部署会在停服前拒绝，需要安排维护，避免自动恢复旧代码与新表结构冲突；不修改或恢复用户数据库。

切换时根据端口、进程命令和工作目录识别旧实例，不信任历史 PID 文件，不停止无关端口占用者。新实例不启用自动重载，连续三次本机健康检查通过才记录 `ready`。失败后自动尝试恢复上一份已验证的源码与前端快照，最多三次；首次接管没有历史后端版本，只能用当前源码和原前端产物建立并预检初始恢复快照。快照共用本机已安装的 Python 依赖环境，不能恢复被手动改坏的依赖环境。

默认状态与日志位于 `~/.workstep-gateway/restart/`：`restart-status.json` 的 `ready` 表示新实例可用，`recovered` 表示恢复到备用版本，`failed` 表示需查看 `restart.log` / `server.log`。最近两份成功源码和产物保留在 `releases/`，不包含配置密钥与用户数据库。自动恢复不能覆盖断电、磁盘故障等本机不可执行的情况。

行为验证入口：`scripts/tests/test_gateway_restart.py`（构建/预检失败不停止旧服务、健康确认、失败恢复、重复提交、发起会话进程组被杀后仍恢复服务）；`apps/gateway/tests/test_startup_script.py` 保留普通启动回归。隔离验收使用独立端口及空数据，不重启当前会话依赖的网关。

`src/gateway/api/` 声明 HTTP/WS 路由；`services/` 执行业务工作单元；`models/` 按领域定义 SQLAlchemy 模型；`app.py` 装配生命周期、路由和门户。数据库表与迁移不因目录调整变化。

所有服务接受 `contracts.py` 的普通输入及异步端口，不依赖 Request、Response、HTTPException 或 ASGI 应用。`api/adapters.py` 统一构造输入，并把服务返回的数据、凭据变更、文件与异步流映射为 HTTP 响应；Cookie 与 WebSocket 框架适配仅属于接口层。业务错误使用 `GatewayError(reason, message)`，身份错误 `IdentityError` 为其子类，`api/errors.py` 保持原状态码与公开错误结构。失败审计由 `api/request_audit.py` 提取安全元数据，`services/request_audit.py` 入库；静态分享资源在 `api/share_viewer.py`。数据库继续使用 AsyncSession，密码计算及同步磁盘操作必须在工作线程执行。边界由 `tests/test_layering.py` 守护，输入、错误、Cookie 和异步流兼容由 `test_api_adapters.py`、`test_identity_errors.py` 及真实账号、分享、远程通道 API 测试验证。

新平台无用户时，门户 `/auth` 显示“设置超级管理员”，首次提交普通注册接口即可初始化平台并获得超管权限；并发注册只有一位超管，其余为普通账号。首位账号创建后默认开放注册，可由超管在平台设置中调整。旧平台保持原有管理员和恢复账号，旧初始化接口保留兼容。非空但未初始化的异常旧库不会自动提升新注册者。

## 普通 daemon 的平台设置

桌面和移动端均可打开 WorkStep 设置 → 网关平台，填写地址并选择“保存设置”。网关地址支持 HTTPS 和本机回环 HTTP；仅保存地址不会认证或开启网关模式，主动勾选“开启网关模式”并保存后才前往平台认证。关闭模式会取消待认证并断开网关连接，重启后仍保持关闭。移动浏览器通过现有远程访问密钥校验后可读取和保存配置；通过网关授权的整机会话也可修改本机网关设置，项目及分享会话不能修改主机网关。

服务读取平台公钥并固定指纹，发起 PKCE 登录；认证回到发起请求的浏览器入口下的固定 `/api/gateway-platform/callback` 路径，支持手机访问的 HTTP/LAN 和 HTTPS 地址，并校验回跳入口、状态码、验证码、安装身份和签名。首次认证的电脑可能待审批，管理员批准后重新认证；批准后连接现有控制/数据隧道。认证在平台页面完成，daemon 不收集平台账号密码。普通桌面会在返回窗口时刷新认证结果并重载工作台；待审批设备可在管理员批准后重新认证。开发时 Vite 代理保留浏览器 Host，保证回跳与 Cookie 同源检查一致。

常规安装无需特殊受管包。地址和公钥指纹存入 `~/.workstep/config.json` 的 `gateway_platform`，设备私钥在 `gateway-identities/` 的 0600 文件中；未批准时只保存配置，不启用受管授权。重启后重新认证，不持久化浏览器会话或授权票据。原签名受管包仍保持地址固定。

### 选择组织与查看同步进度

在管理后台 → 系统设置 → 平台设置 → 组织同步与扫码登录，配置钉钉或企业微信应用后点击“同步组织”。首次默认维护全公司组织与用户，也可选择部门及其全部下级，或只勾选指定用户。部门模式后续自动包含范围内的新部门和新人；指定用户模式只维护已选身份。勾选用户会补齐所属部门组和父组，未选成员保留，不视作删除；可勾选“本次只同步组织结构”仅更新组。

点击“查看用户”或“读取通讯录”读取预览；部门名称和复选框仅改变选择。切换部门、搜索与“查看全部”复用已有预览，原始目录缓存 5 分钟。“检查变更”主动重新读取并只显示变化，确认后才应用所选变更并保存后续维护规则。离职或可信全量目录中已删除的成员会停用、撤销会话并保留历史；不完整读取中的缺失成员显示待核实。本地手工停用不会被自动启用，企业造成的停用可随企业状态恢复。本地回收站及彻底删除标记只作提示，明确勾选后可恢复或重建。

弹窗支持调整尺寸，遮罩和 Esc 不会关闭；明确关闭时保护未保存的选择。关闭或刷新页面不取消已提交的后台任务，重新打开同一应用可恢复进度；重启服务会将未完成任务标记为中断。周期及回调同步使用最近一次成功保存的维护规则；尚未配置规则时不自动导入。

### 用户与成员批量管理

用户管理以显示名识别人；「登录用户名」仅显示具有密码登录能力的真实用户名，组织账号显示扫码登录，内部 ext 标识保留用于身份关联。勾选当前页用户后可批量批准待审核账号、启用已停用账号或停用账号；混合不适用状态时对应按钮禁用，切换搜索/分页/用户组会清空选择。停用前须密码验证，成功后撤销所选用户登录会话，恢复管理员受保护，不能停用最后一位活动超管。

用户组管理左侧选择用户组，右侧管理成员与项目关联。查找用户后逐项勾选或全选当前结果，选择角色再批量添加；已加入的用户不可重复勾选。现有手工成员可批量调整角色或移除，移除仅撤销组成员身份，保留账号；组织同步成员显示只读说明，须在企业通讯录调整后同步。每批最多 100 个账号，批量接口在同一数据库事务内验证所有对象后提交，有对象不存在、越权或只读冲突时整批不变。项目关联以表格显示，提供关联、取消关联与确认交互，仍只授予 Skill 策略关系。

### 仅使用企业扫码登录

在「平台设置 → 组织同步与扫码登录」配置钉钉或企业微信应用并勾选「启用扫码登录」，再在「注册与身份 → 修改登录方式」取消「启用账号密码登录」并验证管理员密码保存。关闭后，普通登录、工作台和桌面端认证均不展示账号密码表单，自主注册关闭；服务层同步拒绝密码登录和注册，现有账号、登录会话及原注册策略保留。恢复账号密码登录后沿用原注册策略。登录入口只显示平台图标与名称，公开接口不返回企业编号。关闭前至少需要一个配置好密钥并启用的扫码应用；扫码独占时不能停用最后一个入口。启用前应确保需要管理后台的用户已关联企业身份并拥有对应权限。

### 用户、用户组删除与统一工作台

用户管理支持单项、勾选批量删除；状态筛选选择“已删除”可恢复。删除立即使账号和已有会话失效，恢复后先处于停用状态，核对授权后再启用。恢复管理员、当前操作账号不能删除，最后一个有效超管也受保护。历史记录和登录用户名保留，不释放用户名。用户组管理支持当前组或勾选组删除、已删除用户组批量恢复；不删除组内用户，不连带删除下级组，历史成员和关联保留。组删除后项目授权、组能力和 Skill 下发失效，恢复会重新启用这些关联（同步组成员按最新目录重新核对）。这些操作均要求超管或对应用户管理范围、CSRF 和密码验证，并保留审计。

门户首页统一为“我的 WorkStep”：左侧设备选择，右侧项目搜索、列表与打开入口。打开设备进入实际 WorkStep 任务和工作流页面，打开项目复用原项目票据。未获分配设备进入原安装 WorkStep 引导，设备上线后自动返回。未登录仍遵循平台配置的密码／扫码登录方式。移除门户用户组 Skills 菜单，后台相关管理功能保留。

网关启动脚本的开发和生产模式均默认监听 `0.0.0.0`（所有 IPv4 网卡），默认端口 `8700`。监听地址与 `WORKSTEP_GATEWAY_PUBLIC_ORIGIN` 是不同配置：前者用于绑定网卡，后者用于生成登录回调及设备入口，不能将 `0.0.0.0` 作为公开访问地址。

## 后台保存平台地址

超管在「管理后台 → 系统设置 → 平台设置 → 修改平台地址」填写完整域名地址并验证管理员密码保存。支持 HTTPS 域名与本地/内网 HTTP 地址，不含路径和查询参数；域名解析、TLS 和反向代理需在部署层完成。地址保存到 `platform_settings.public_origin`，立即用于设备与分享链接；启动时优先恢复数据库中的值，环境变量只提供未保存时的初始默认值，无需改 `.env` 或重新打包。安装页从安装目录接口读取此地址，并提供「复制地址」给客户端远程访问设置使用。


## 直接工作台与跨设备完成通知（2026-10-09）

“我的 WorkStep”保留顶部设备 Tab，选择在线设备后在当前页面兑换票据并加载原有 WorkStep；后台设备不驻留 iframe。只获项目授权的用户仍通过项目票据进入，并可切换本人已授权项目。设备或项目切换会重新加载目标工作台，当前未提交的编辑不跨设备保留；通知记录及已读状态保存在网关中。

默认同源 `/workspace/{device_id}/` 工作台顶部装配设备 Tab 和通知中心。浏览器只保留当前设备的原工作台实时流，另使用一条 `/ws/notifications` 用户汇总连接；设备切换是页面导航，会重新建立当前页连接，旧页面连接随卸载关闭。旧设备子域入口仍兼容，但暂不装配主域汇总通知。通知列出来源设备、项目、任务或对话、完成/失败和时间，支持查看更早通知、全部已读及重新核权后定位来源任务。设备离线时通知保留，可上线后重试。网页关闭后没有常驻推送。安卓旧包的前台弹窗与后台已登记任务通知已通过网关兼容层接入；没有活跃任务监听时，不会启动后台常驻汇总。

Gateway 对每个在线设备共享一次采集，复用已有控制/数据通道及 daemon 的 `/api/completion-notifications/recent`，不按用户重复采集、不拉取 token 流或对话正文。单轮最多 8 个设备并发，每设备最多轮询 20 个项目，下一轮轮换；目录缓存 60 秒，每设备实际执行有 30 秒超时，每轮结束后间隔 15 秒。设备/项目很多或连接慢时完成通知延迟会增加，这不是固定 15 秒推送保证。最新任务名称查询受每批 20 个及缓存上限约束，未补全时显示任务标识。

通知摘要去重后保存 7 天，每用户已读游标持久化；REST 和每次 WebSocket 快照均按当前有效整机/项目授权过滤；超级管理员拥有全部资源访问，其他管理员角色不自动获得内容权限。每用户最多 5 个汇总连接，全局最多 512 个，唤醒队列只保留一个待更新信号，慢客户端发送超时关闭；客户端有心跳、退避重连和上线恢复。上游 daemon 原缓存只保留 24 小时且每设备最多 1000 个完成事件，长期离线或超出缓存的事件无法补回。本版本不汇总等待审批事件。

验证：Gateway 全量 281 项通过、1 项跳过；直接工作台/通知/设备/项目授权与分层补测 15 项通过。Gateway Web 全量 127 项通过；Web 网关相关 9 项通过、普通及网关分享构建通过。Web 全量 1251 项通过、2 项原有失败（助手聊天滚动源码断言与快捷按钮数量断言）。200 个来源只验证每个采集一次、最多 8 个并发及有界唤醒，不等同于 100 个真实在线用户/200 台设备容量验收。实际浏览器验证无 iframe、通知连接成功及移动布局；当前设备离线，真实完成事件、设备切换与网关重启完整端到端验收待设备上线。


### 旧安卓包通知接口兼容（2026-10-09）

无需重新打 APK；安卓地址填写网关根地址、在 WebView 中登录，再由最新网关/网页适配原有桥接。Gateway 根路径 `/ws` 接受旧 `subscribe` 中的 project/session/task 字段，只发送单条 `TEXT_MESSAGE_END`、`RUN_FINISHED`、`RUN_ERROR` 完成摘要；`/api/completion-notifications/recent` 保留 `{events:[...]}` 与 `recorded_at`，断线补查仍由旧 APK 执行。根路径使用门户登录 Cookie，允许旧原生客户端省略 Origin，有浏览器 Origin 时必须同源；设备子域的 `/ws` 继续走原设备代理，工作台 `/workspace/{id}/ws` 原实时流不变。汇总与兼容连接共用上限和有界唤醒队列，不重复连接宿主或读取 token 流。

网页给旧原生桥接登记 `gateway/{device_id}/{host_project_id}` 的不透明项目标识，任务/会话标识和旧桥接字段保持原形；网关发送相同标识供旧包匹配，防止复制项目/任务跨设备混淆。当前设备正常工作台内部仍使用真实宿主项目 ID，daemon 不感知这些原生桥接标识。前台汇总新事件调用旧 `notify` 桥接，使用与后台一致的去重 ID；历史初次加载不弹窗，当前正查看的目标也不重复提醒。旧包后台生成的根 `/tasks`、`/chat` 地址由门户重新核对通知记录及当前权限，签票进入来源设备，离线时可重试。

保持旧包已有后台规则：只有网页已登记的活跃回复/步骤才启动后台服务，切换项目清理旧监听，全部完成后停止；不能只靠网关将旧包改成无任务也常驻的跨设备推送客户端。通知权限、安卓省电限制和强制停止规则沿用原包。

验证：Gateway 全量 283 项通过、1 项跳过；平台前端 138 项通过；Web 通知桥接/订阅/恢复/直接工作台相关 16 项通过，前端构建通过。覆盖未登录与跨站拒绝、无 Origin 原生握手、旧事件单条格式、断线近期结果、设备隔离、旧设备代理、原桥接 ID 与原生点击目标。未更新 APK 或 daemon 后端；尚无手机真机前后台弹窗验收，不能用协议回归代替实际系统通知测试。


## 项目权限集合与 Web 入口控制

权限管理页的「分配权限」用于指定项目；「设备与平台权限」沿用资源访问、业务能力和平台管理员授权。指定项目分配支持用户或用户组，提供只读查看者、任务创建者、任务协作者和项目编辑者四个内置集合，允许展开调整。集合只是选择预设，保存的是具体允许/禁止权限；用户与有效用户组的允许合并，显式禁止优先。没有设备的用户可以获得项目授权，不因此获得整台设备访问。

任务创建者默认包含查看任务、查看流程、创建任务，创建后可查看项目内任务进度与结果。AI 创建、立即执行、预约启动、任务内对话、步骤配置等需单独选中。项目编辑者集合不默认包含分享能力；手动选中创建分享会同步原有项目分享授权。平台模型供应商访问仍在供应商权限入口单独分配。

Gateway 的 `ProjectAccessGrant.ui_permissions_json` 保存可空的 `{allow, deny}`；迁移 `0045_project_ui_permissions` 不扩展 daemon 协议。null 表示旧授权，继续按原查看/编辑解释，管理员保存新的具体权限后才应用细粒度入口配置。集合写入和现有任务创建/分享能力变更处于同一数据库事务；撤销该项目授权同时撤销这些项目能力，全局和设备授权不受影响。保存入口沿用超级管理员、CSRF、二次验证和项目可用性校验。

`GET /api/admin/permissions/catalog` 增加项目权限目录与集合，`POST /api/admin/permissions/project-set` 接收 `subject_type/subject_id/project_id/allow/deny`，`GET /api/remote/session` 增加有效 `permissions`。Web 按这些权限隐藏入口、裁剪写操作回调和限制直接页面挂载，保留原来的模型和任务/分享检查。权限使用网关框架既有的 20 秒会话刷新更新；原查看票据不能自动升级为编辑，提升后需要从平台重新打开项目。

本阶段这些新增权限是界面控制，不替代后端授权。网关代理和 daemon 继续执行已有项目边界、查看/编辑、创建任务及分享检查；允许创建任务的受限角色仍使用既有编辑授权转发。直接调用原编辑接口仍按既有授权处理，任务运行中的 AI 工具行为也仍由流程和引擎配置决定。整台设备访问和本机普通工作区暂不使用这些项目界面权限。

补齐入口：独立 Git 页面按当前项目读取仓库并应用本地/远端/工作区/身份配置权限，项目票据不会访问宿主扫描或全局凭据。项目设置入口由会话配置、快捷操作管理、Skills 查看、项目配置或分享任一授权开放，内部标签分别检查各自权限。Skills 查看不显示扫描、启停或批量管理控件；任务卡片和表格有独立复制入口。快捷操作运行与发送对话消息分开授权，分享管理可在没有创建分享入口时查看并撤销既有链接。

项目复制和分享管理沿用已有后端业务能力，不增加代理拦截规则。保存这些 UI 权限时同步对应项目级 task.create/share.create 粗粒度能力；显式禁止粗粒度创建能力仍优先，关联 UI 操作随之不可用。宿主级默认引擎、扫描深度和全局 Git 凭据属于设备设置，不在项目权限集合内开放。

本轮补齐与复测验证：Web 全量 1369 项通过，网关管理前端全量 177 项通过，Gateway 权限/用户组/项目授权相关 28 项通过，两个前端生产构建通过；仅保留既有大包体提示。Web 实际 App 组件的集成补测确认任务创建者可提交手动任务，请求不含自动执行、预约或审核覆盖；直接访问对话、Git、定时任务、统计和文件预览均不挂载业务组件或加载其数据。这些集成测试使用模拟传输，不代表线上 daemon 完整执行验收。现有开发服务中核对了演示项目设置与 Skills 列表布局。未部署线上，也未使用真实受限账号进行线上角色端到端验收；本轮不修改 daemon 或共享协议。


### 本机工作区与引擎管理权限边界

普通安装版选择「暂用本机工作区」后，后台以已验证的临时工作区 Cookie 和原有本机／局域网访问边界建立请求级本机上下文，业务操作不再因缺少网关身份而被误拦。此状态不由浏览器身份请求头建立；跨站写入、未授权远程访问和受管安装包仍不可使用该回退。已通过桌面凭据、回环工作台或原生浏览器访问验证的请求，即使同时带有网关账号，也保留原生工作台权限。账号用于署名。回环代理需核对转发来源。需要实名署名时，账号恢复期间不得使用旧浏览器身份代签。

权限目录将历史 `engine.install` 显示为「引擎管理（安装与配置）」，保留协议键与已有授权数据；它覆盖安装、更新、回滚、扫描、连接测试、显示开关、全局默认引擎／模型、二进制路径、配置保存与密钥查看。供应商导入来源扫描与导入仅要求宿主范围授权，不检查 `provider.local`。项目范围身份不能管理宿主配置；外观、语言包与角色库不复用引擎权限。

本地供应商的新增、编辑、删除、导入来源扫描、导入、模型管理及密钥查看统一沿用宿主范围授权，不检查历史 `provider.local` 能力。策略缺失、过期或该能力被禁止不影响已认证宿主的本地配置操作；项目范围身份不能管理宿主供应商，网关分发记录仍只能在网关修改。本地供应商停用后可直接删除，即使仍有引擎、助手或项目引用；启用状态删除仍检查这些引用。行为回归见 daemon `test_gateway_provider_config.py` 和 `test_gateway_settings_permissions.py`。

回归：daemon `test_gateway_settings_permissions.py`（允许、拒绝、项目票据、其他账号、策略过期及非托管模式）、`test_desktop_security.py::test_native_workspace_capabilities_require_verified_fallback`；网关 `test_permissions.py`、`test_project_ui_permissions.py`、`test_remote_provider_scope.py`、`test_data_http.py`。

## WebRTC 直连页面资源

`/p2p/<device_id>/` 只由网关提供独立的连接引导页；完整工作台的入口、样式、模块、字体和图像在本机密钥验证成功后，通过该设备的 DataChannel 获取。网关与独立信令服务共用 `workstep_webrtc_signal.bootstrap.install_bootstrap_routes`，仅暴露 `rtc-bootstrap/index.html`、`bootstrap.js`、`style.css` 和资源 worker，不在直连入口回退到网关工作台构建。普通 Gateway 代理模式仍使用既有 workspace 构建。

Web 的 `build` 和 `build:gateway-share` 自动生成独立的 `rtc-bootstrap/`；独立信令部署只需把该子目录放在配置的 Web 目录下，不需要复制完整工作台。HTTPS（或本机安全地址）与支持 Service Worker 的浏览器是该加载方式的前提。`/p2p/rtc-worker.js` 的作用域限定为 `/p2p/`，资源按当前客户端的设备映射，通过页面拥有的已认证通道读取；工作台接管现有连接，不重新配对。只缓存带内容哈希的静态资源，并按设备隔离；入口每次从设备读取，所以桌面端更新构建后刷新即可读取新版本，无需为工作台样式更新而重启网关。浏览器存储不可用时直接读取设备，通道失败不回退网关资源。

真实回归在 daemon `tests/test_webrtc_browser_e2e.py`：信令和 Gateway 测试目录都只保留引导页，移除完整工作台，验证页面、延迟模块及上传下载仍可用，同时检查单条已建立的连接被接管。路由测试为独立信令 `test_signal_app.py`、Gateway `test_webrtc_gateway_integration.py`，浏览器资源映射为 Web `webrtcBootstrap.test.ts`。


### 连接失败诊断

连接引导页与工作台重连共用 `ConnectionDiagnostics`，区分配置读取、配对、信令套接字、桌面应答、ICE 网络探测、DTLS 加密、数据通道和密钥验证。连接详情显示不含查询票据的信令地址、候选类型数量、探测请求／响应和握手状态；失败时自动展开，保留清理前的快照。浏览器不支持统计时保留事件状态，不把缺失的统计当成零响应。

信令成功和收到桌面应答不代表 UDP 路径已经可用。两端地址存在而 ICE 未连通只能定位到网络路径，不能单凭超时判定是运营商 NAT、UDP 策略还是桌面防火墙；单台 STUN 服务器报错也不等于所有地址收集失败。ICE 连通后的 DTLS 和数据通道失败单独显示，避免统称打洞失败。测试入口见 Code Map 的直连建连诊断。

## 统一宿主访问策略

连接认证和功能授权分开维护。`api/desktop_security.py` 验证可信桥接及 Electron 凭据，`api/remote_access_guard.py::remote_access_authorized` 为 HTTP、WebSocket 和访问密钥状态接口提供同一认证判定。浏览器请求头不能制造内部 bridge token 或设备所有者身份。

Daemon 业务动作通过 `services/authorization.py::require_permission` 声明，`current_access` 读取已认证身份、项目派发上下文和宿主授权。项目和分享范围优先，任务署名与授权分别解析。定时创建、流程钩子与恢复派发使用该模块提供的后台授权入口，不能依靠显示名称或手动触发者的权限。网关策略签名和缓存由 `services/gateway_client/policy.py` 维护。

| 请求来源 | 业务授权依据 |
|---|---|
| 桌面包、CLI、Docker 原生工作台、已验证的原生浏览器 | 本次请求的原生工作台凭据，不读取网关业务策略。新定时规则保存服务端确认的来源，客户端不能通过模板指定来源。 |
| WebRTC 配对直连 | 验证桥接和宿主授权后，可创建和复制任务、管理局域网任务分享及请求发布项目。网关服务仍核验发布操作。 |
| 局域网项目 | 可信派发器绑定的项目与设备，定时执行重新核验设备状态。 |
| 网关整机、设备所有者 | 网关核验整机授权，或核验当前绑定的用户及设备。工作台操作无需逐项授权。 |
| 网关项目、分享 | 项目只接受匹配的项目授权，分享受链接范围限制。二者均不能继承宿主权限。 |
| 仅有普通网关账号会话 | 匹配用户的当前有效签名策略。 |

应用部署方式和是否配置了网关地址均不能单独证明本次请求的来源。上述业务授权不替代凭据验证、同源检查、设备本地专属操作、平台资源授权和记录归属检查。

功能层的宿主授权统一由 `apps/daemon/api/workspace_access.py` 拥有：

| 公共策略 | 用途与边界 |
| --- | --- |
| `host`／`require_host_workspace` | 本机、已验证的直连宿主、网关宿主，以及通过现有访问密钥验证的原生浏览器；拒绝项目、分享和项目 RPC 身份。新增宿主专属功能使用此依赖。 |
| `local`／`require_local_device` | 物理宿主上的操作；拒绝所有桥接、分享及远程身份。用于项目存储位置、设备操作审计。 |
| `local_credentials` | 在 `local` 基础上，未使用原生桌面凭据时还要求请求目标是回环地址。用于读取和轮换直连配对密钥等本机凭据配置。 |
| `owner_session` | 本机原生桌面凭据或当前设备的网关所有者会话；用于既有本机网关分享管理，不能由桥接身份替代。 |
| `gateway_configuration` | 网关连接设置的所有者授权，复用宿主及设备所有者会话判定，保留原有非托管启动配置流程。 |
| `scope` | 已经过统一认证入口的既有设置读取／登录流程，仅核对宿主范围；不能代替连接认证。 |

业务接口不得复制“来源是远程就拒绝”或“直连额外放行”的分支。`statistics.system_report`、直连配置、项目存储、操作审计、网关配置和分享管理只声明策略。系统身份展示与 `/managed/mode` 也复用该模块对宿主身份的投影。项目级可见范围与 read/edit 权限仍归 `services/project_scope.py`，记录所有权仍由领域服务检查；本次收敛不退役这些边界，也不恢复历史 capability 门槛。

`require_same_origin` 统一维护变更请求的 Origin 约束。已认证桥接不依赖浏览器环境 Cookie，因此没有 Origin 时使用桥接授权；明确提供错误 Origin 仍拒绝。配置和密码的同步读取进入 I/O 执行器。

`tests/test_workspace_access.py` 用一组新注册的示例功能证明新增接口可直接复用公共策略，并覆盖身份矩阵、伪造桥、同源限制、慢密码读取 canary 和 HTTP／WebSocket 一致性。其 AST 检查禁止功能 API 再次读取底层传输授权标记或直接比较远程／本机来源，防止后续开发重新散落权限特例。真实端到端验证由 `test_webrtc_functional_e2e.py` 与 `test_webrtc_browser_e2e.py` 覆盖。

### 原生 TCP 直连诊断

配对页的「直连测试」提供自动、IPv4、IPv6 和 TCP 四种独立测试。TCP 需要包含 `WorkStepTcpProbe` 桥的新版 Android APK、更新后的 daemon 及信令服务。浏览器和旧 APK 明确报告不支持，不把普通 HTTPS 可达判为打洞成功。普通工作台仍使用原有 WebRTC 通道，不自动切换为 TCP。

内置 STUN 在同一端口提供 UDP 与 TCP Binding（默认 `3478/udp` 和 `3478/tcp`），TCP 端口须直接可达；只反代 HTTPS／WSS 或只发布 UDP 端口不足以执行 TCP 探测。TCP 绑定失败不影响原 UDP 服务，配置返回空 `tcp_stun`。信令只交换地址和会话票据，不转发探测业务数据。两端使用本机密钥及随机会话票据派生的 HMAC 确认对端后，交换固定探测帧；这不构成加密业务隧道。每次测试结束关闭套接字。移动网络上的 NAT 映射、同时打开及防火墙行为仍需双端公网测试验证。


APK 1.0.72 的独立 TCP IPv4 测试页随安装包内置，通过长按悬浮球进入。它复用已有 TCP 会话信令，但两端地址探测固定使用公共 `stun.nextcloud.com:443`，不使用网关域名的 3478，不要求修改 Cloudflare Tunnel 或更新已有 TCP 信令网关。仅需更新 APK 与 daemon；旧网页里的测试入口仍按其部署时的脚本运行，独立测试应使用安卓菜单入口。Mac 探测使用实际默认网卡和公共 A 记录，避免代理/TUN 映射被当作本机物理出口。标准响应按补齐属性解析，IPv6 映射在本项 IPv4 测试中明确拒绝。手机结果通过已有 `bye.tcp_report` 返回后台日志，后台只接受有界诊断字段，不接受报告中的凭据或控制指令。

TCP 独立测试 v1.0.73 增加同本地端口的 TCP 双观察者及同套接字的 UDP 双观察者比较，再继续 TCP 握手。比较仅描述本次两个目标的观测，不把两个相同结果解释为任意目的地址均保持映射，也不把超时解释为封锁。TCP 连接在完整打洞窗口保持等待，明确错误后退避，避免 700ms 周期关闭 SYN_SENT 连接。此行为参考 RustDesk 同端口 NAT 探测及持有等待连接的策略，源码对比定位于 `src/common.rs::test_nat_type_` 与 `src/rendezvous_mediator.rs::punch_tcp_until_connected`。

### UDP 多端口诊断的信令兼容

原生 UDP 实验通过现有已配对 offer/answer 携带 `udp_probe` 元数据（版本 1），SDP 为 inactive application 声明，由 daemon 在创建 WebRTC 会话前识别诊断。网关继续覆盖配对票据并检查会话归属，无需新增端口或信令类型；不会把探测帧或业务数据放进信令。设备端验证公网目标、任务容量、固定时限；同源主框架桥接边界保持不变。实现、参数和行为测试入口见 Code Map 的 UDP 多端口诊断条目。
