# Release checklist

Desktop releases are built only from an existing semantic-version tag such as
`v1.2.3`. The `release` GitHub Environment is the approval gate for creating a
draft release.

构建环境统一使用 Node 24 LTS：各应用 Volta 与 GitHub Actions 固定为 24.18.0，Docker 使用 Node 24 系列镜像；Yarn 保持 1.22.22。Electron 内嵌 Node 由 Electron 版本决定。

## 一键发布

执行入口为 `scripts/release.py`。WorkStep 的“发布新版本”提示词由助手排查候选、撰写英文发布说明并调用脚本。一次性安装 Git、GitHub CLI、Node 24、Python 3.12、Yarn、uv、Docker。脚本从 origin 识别仓库，优先使用 GitHub CLI 的现有认证，也可复用该仓库的本机 Git 凭据。两者都不可用时，通过 `gh auth login --hostname github.com` 登录具有仓库发布权限的账号。

```bash
# 自动递增补丁版本，一键发布（例如 1.0.28 → 1.0.29）。
python scripts/release.py --include-worktree

# 只查看计划，不改文件、不登录 GitHub、不提交或推送。
python scripts/release.py --dry-run

# 只读查询候选阶段、上一个正式版及原 Tag 的 CI 结果。
python scripts/release.py --status

# 单独准备版本和变更日志；未提交、未推送，也不需要 GitHub 登录。
python scripts/release.py 1.0.29 --include-worktree --prepare-only

# 指定版本，一键执行自动检查、提交、打包和发布。
python scripts/release.py 1.0.29 --include-worktree

# 使用核对过的英文摘要，脚本自动追加提交列表。
python scripts/release.py 1.0.29 --include-worktree --notes tmp/releases/v1.0.29/release-notes.md

# 网络中断或 CI 重跑成功后，可再次点击发布，也可显式续跑同一个 Tag。
python scripts/release.py 1.0.29 --resume
```

从 `dev` 执行。`--include-worktree` 明确包含本批所有未忽略的工作区修改；未指定时，有未提交改动就停止。`apps/mobile` 已退役，不恢复、不参与版本同步或发布。main 和远端分支必须可快进到 dev，否则先解决分支分歧；脚本不会强推或自动解决冲突。

流程为：统一版本与原生构建号 → 生成英文 CHANGELOG 及自上一个正式发布以来的提交列表 → 完整前置检查 → 核对暂存树与已检查源码一致 → 提交 → 快进 main → 原子推送 main、dev → 确认远端 main 提交 → 从 main 创建并推送不可变 Tag → 仅检出该 Tag 打包 → 核对清单和 SHA-256 → Linux 安装升级验收及 Tag 官网部署 → 公开 Release → 默认只保留最新四个公开 Release。main 推送失败时不创建 Tag，CI 另行校验 Tag 提交属于远端 main 历史。清理删除旧 Release 及其附件，保留 Git Tag 和草稿；`--keep` 可在 1–4 之间调整保留数量。`--draft-only` 在草稿包就绪后停止。

版本号可省略，默认在当前统一版本的补丁位加一；显式传入版本时按指定值处理。同一候选继续使用原版本和原生构建号。`scripts/release-action.sh` 继续提供直接调用发布脚本的入口。并行运行由发布锁阻止，进程退出后操作系统释放锁。

### 快捷按钮执行

“发布新版本”把提示词填入项目聊天框，用户发送后开始执行。

1. 在仓库根目录执行 `python scripts/release.py --status`，读取候选 Tag、阶段、最近正式发布基线及已有打包结果。
2. 新候选或仅本地准备的候选，核对基线以来的提交、实际改动和将纳入的工作区内容，撰写面向用户的英文摘要，保存于 `tmp/releases/<tag>/release-notes.md`。使用明确的候选版本执行 `python scripts/release.py <version> --include-worktree --notes tmp/releases/<tag>/release-notes.md`。摘要更新候选版本的 CHANGELOG，提交清单由脚本生成。完整预检通过后，脚本才提交、推送和创建 Tag。
3. 已有发布提交时，使用同一版本。已推送 Tag 的 CI 失败时，下载对应的 `release-preflight` 脱敏报告或查看失败步骤，确认原因。对已证实的临时故障，重跑原任务。CI 可继续时用 `python scripts/release.py <version> --resume`。若修复需要改动 Tag 对应的应用源码，报告阻塞并保留原 Tag，修复后的版本按新候选处理。
4. 预检失败时查看报告，给出实际阻塞项及证据。发布结果以 CI、验收和 GitHub Release 的真实状态为准。

所有应用从同一 Tag 构建：Windows/macOS/Linux 桌面包、Android 未签名 APK、iOS 未签名设备 `.app.zip`、Web 两种模式、Gateway Web、官网及包含 daemon/Gateway/独立信令服务的过滤源码包。官网部署从 `main` 调度 Pages 工作流，检出并校验同一个 Tag 和源码提交，遵守 `github-pages` 环境只允许 `main` 部署的规则。Docker 镜像仍通过现有多架构任务发布到 GHCR。`WorkStep-release-manifest.json` 记录版本、源码提交和九个应用的附件映射；共享库保留自身版本。iOS 包需要自行签名及描述文件，**不是可直接安装的 IPA**，脚本不上传 App Store。

仓库的 `release` Environment 承接人工复核，维护者可查看工作流上传的脱敏检查报告与构建证据，脚本会等待 GitHub 审批。

本机发布回退使用 Git 凭据助手时，凭据只传给本次发布的 `gh` 子进程。CI 继续使用自带的 `GITHUB_TOKEN`。脚本不保存或生成令牌和签名密钥，不读取个人 `.env`、SSH 密钥或 Xcode 签名配置。路径根据脚本和 Git 运行时确定，未硬编码个人绝对目录；日志隐藏当前仓库／用户目录、凭据 URL 和已识别令牌。状态与脱敏报告只放在已忽略的根 `tmp/releases/`；预检报告不上传为公开 Release 附件，CI 审计附件上传前再次脱敏。安装包在干净 CI 检出中构建，并沿用发布内容过滤及密钥检查。

## 统一发布前检查

发布门禁唯一入口为 `scripts/release_preflight.py`，不调用 LLM、不自动删除疑似无用代码、不自动生成批准记录。本地与 GitHub `Desktop release → validate` 执行同一入口；检查失败时，镜像、Android、桌面打包及草稿发布均不会开始。

首次使用或需要刷新依赖时，一条命令准备锁定工具、应用依赖、验证门禁并运行完整检查：

```bash
python scripts/release_preflight.py --prepare --mode full
```

使用 Node 24、Python 3.12、Yarn、uv 和可运行的 Docker；CI 先用 Corepack 启用 Yarn。首次语法解析会下载固定工具版本对应的语言解析器；Trivy 需要更新漏洞数据库及查询依赖元数据，网络失败会阻断，不算“未发现漏洞”。`--prepare` 显式执行 frozen 安装，不修改锁文件或业务代码；日常复查已有环境时可直接运行下面的 uv 命令。

```bash
# 日常离线静态预检；首次解析器缓存准备仍需要网络。
uv run --project scripts/release-audit --frozen python scripts/release_preflight.py --mode static

# 正式发布门禁：静态检查、死代码、源码安全、许可证、漏洞和密钥历史。
uv run --project scripts/release-audit --frozen python scripts/release_preflight.py --mode full
```

输出保存在根目录 `tmp/release-preflight/`：`report.json` 的 `findings` 记录阻塞项，`advisories` 记录建议项，`summary.md` 汇总两类结果，其余文件保留各工具证据。完整模式发现阻塞项返回非零；静态模式不会将 `release_ready` 标为真。工具未安装、执行失败、报告为空、扫描途中源码变化均视为失败，不能上传旧报告代替新结果。

许可证工具的分类可能不认识已有许可标识。逐项核对后，可按报告的 `review_id` 在策略 `reviewed_dependency_licenses` 登记 `target_sha256`、`license_id`、公开许可的 HTTPS `source`、本地 `evidence_file`、`reviewer` 与 `reason`。记录仅适用于报告中的具体组件和同一锁文件内容；锁文件改变即失效，接受的记录仍完整写入报告。它不能压掉漏洞、空扫描报告或扫描工具失败，也不能用一条全局许可证白名单批准所有依赖。商业合同等私密材料不应写入公开仓库，证据应采用可公开的许可说明和合规处置记录。

| 检查 | 自动化范围与处理方式 |
| --- | --- |
| 前端无效代码 | 固定版本 Knip 按四个前端的生产入口分析无引用文件、导出和依赖。动态插件、Worker 或反射入口可能需要修正入口配置；不运行自动删除。 |
| 字体 | 枚举自有目录中的字体文件、内容摘要和源码引用。每个字体必须在 `scripts/release-audit/policy.json` 的 `reviewed_fonts` 中登记 `sha256`、`license_file`、HTTPS `source` 与 `commercial_use_reviewed: true`。未引用字体、缺少证据或远程字体引用阻断；远程字体应先固定到可复核的本地文件。许可证识别不能替代商用授权判断。 |
| 测试与调试路由 | AST 枚举 Python API 与 main 模块的静态装饰器路由。测试、调试及动态注册必须复核。业务“测试连接”和“流程调试”不能凭名字删除；确认保留时，以报告 `id` 为键登记 `reviewed_routes` 的模块 `sha256` 与 `reason`，模块改变后失效。运行时路由挂载、鉴权、是否已废弃仍需人工核对实际接口。 |
| 中文函数注释 | 自有运行代码和维护脚本中的函数、方法与匿名回调使用语法树检查。中文注释缺口作为建议项记录，不影响发布；语法解析错误与扫描器失败仍阻断发布。 |
| 开源许可证 | 固定摘要的 Trivy 镜像扫描锁文件、安装后的依赖元数据和许可证全文。未知、受限、禁止及互惠类许可证，或依赖缺失许可证元数据，均阻断并要求核对。构建前应准备所有锁定环境；只扫描源码不能覆盖后来下载的可选 SDK、模型、字体和最终安装包。 |
| 漏洞 | Trivy 阻断 HIGH、CRITICAL 与 UNKNOWN 漏洞；完整 JSON 仍保留其他等级。Bandit 对 Python 后端运行中等及以上严重性、置信度的源码安全检查。现有完整历史密钥扫描继续执行。它们不证明权限逻辑、业务漏洞或原生内存安全已经全部验证。 |

### 人工复核与发布顺序

桌面 Knip 的生产检查排除本地 `yarn start` 使用的 `electron` 开发命令，桌面源码、运行依赖和打包检查继续纳入预检。

历史密钥检查对每个 Git 文件对象只做一次初筛，再按历史提交及路径核对命中，沿用原有密钥特征、二进制处理和具名文档复核。许可证扫描排除已退役的本地 Nuitka 虚拟环境 `apps/desktop/.nuitka-venv`，继续扫描当前锁文件和运行环境。

1. 按钮运行自动预检。按报告修复阻塞项，确认废弃的代码、字体和路由后再清理。
2. 自动检查通过后，脚本核对待提交树的源码摘要，推送版本提交及 `vX.Y.Z` 标签。CI 对该 Tag 再次运行检查，并将脱敏证据上传为 `release-preflight` artifact。
3. 维护者在该次 GitHub 工作流的 `release` Environment 审批中复核资源、授权、脱敏截图和构建证据。脚本等待审批及平台验收后公开版本。需要先人工安装候选包时可用 `--draft-only`。

工具行为参考：[Knip 入口与生产模式](https://knip.dev/features/production-mode)、[Trivy 许可证扫描](https://trivy.dev/docs/latest/guide/scanner/license/)、[Bandit 检查级别](https://bandit.readthedocs.io/en/latest/man/bandit.html)。

## 统一应用版本号

九个应用使用同一发布版本，来源为 `apps/desktop/package.json` 的 `version`；使用上文一键脚本同步。Android `versionName` 与 iOS `MARKETING_VERSION` 等于该版本；各自 `versionCode` / `CURRENT_PROJECT_VERSION` 在版本改变时递增一次，iOS 工程生成器同步更新。不得独立维护旧版本兜底。只同步桌面与 daemon 的开发命令仍可在 `apps/desktop` 执行（示例版本）：

```bash
npm version 1.0.11 --no-git-tag-version
```

`postversion` 自动运行 `scripts/sync-app-version.cjs`，同步 `apps/daemon/pyproject.toml` 和 `apps/daemon/uv.lock`。手动编辑 manifest 后可运行该命令；`--all-apps` 额外同步 Web、官网、Gateway 及信令服务元数据，原生构建号由 `release.py` 维护。将这些变更一起提交；CI 核对全部应用的版本必须与 Tag 一致。

发布前在 `apps/daemon` 执行 `uv run --no-sync pytest tests/test_runtime_version.py tests/test_gateway_control_client.py -q`，核对源码启动、打包运行时和网关心跳版本。桌面后端打包会生成 `app/daemon/app-version.json`；`WORKSTEP_BUILD_VERSION`、启动器的 `WORKSTEP_VERSION` 必须与目标发布标签对应，不能以网关最新版本代替实际运行版本。运行时来源详见 [开发文档](development.md#应用版本号)。

版本变更须进入本批交付提交，按仓库约定通过“合并到 main”快捷按钮合并到本地 `main` 并返回 `dev`。远端推送、创建及推送标签、发布 GitHub Release 按用户指令执行。

Before tagging:

1. Ensure CI passes, including repository-health and full-history secret scans.
   Verify the website user manual against the merged, committed release version.
   Manual updates are batched only when merging `dev` into local `main` and
   committing the delivery, alongside the verified user-facing changes; individual
   features during development do not trigger this process. At that checkpoint,
   update instructions and real, sanitized screenshots using the fixed demo project
   on local port `8777` (see [demo environment](manual-demo.md)), and run
   `yarn --cwd apps/landing manual:check`, tests and build. If release review finds
   omissions, batch the affected corrections before publishing. Record screenshot
   gaps and do not claim completion while they remain; do not document planned
   features as available. The SDK-first setup path must still work on a clean installation.
2. Review Dependabot alerts and dependency changes in all lockfiles.
3. Confirm that the release is intentionally unsigned. The workflow disables
   macOS identity discovery and notarization and disables Windows code signing,
   so it requires no certificate or Apple account secrets. Expect Windows
   SmartScreen and macOS Gatekeeper warnings during clean-machine validation.
4. Confirm GitHub secret scanning, push protection, private vulnerability
   reporting, branch rulesets, and the `release` Environment are enabled.
5. Create and push the version tag. Do not reuse or move a published tag.

Public changelog entries and GitHub Release notes are written in English.
Keep the versioned entry in `CHANGELOG.md` as the source of truth; the desktop
workflow extracts only the matching version with `scripts/extract-release-notes.cjs`
and rejects missing, empty, duplicate, or Chinese-language entries before building.
Do not generate release prose from untranslated commit or pull-request titles.
Historical note translations change descriptions only, not tags or installer assets.

The workflow publishes a sandbox image for Linux amd64 and arm64 to GHCR under
the release tag and `latest`, and pins its immutable digest into every desktop package.
The image build restores and exports a separate GHCR `buildcache` tag with
`mode=max`, preserving browser and intermediate build layers across fresh CI runners.
The first successful cache export populates it; a missing cache falls back to a normal
build. Keep this cache tag when cleaning release images. Local builds reuse the same
Docker builder's cache; avoid `--no-cache` and pruning that cache when rebuilding.
It creates unsigned installers for Windows x64, macOS arm64 / Intel x64 and Linux x64, updater metadata,
SHA-256 checksums, and a CycloneDX SBOM. It then creates a draft
Release. Before publishing the draft, install every platform artifact on a clean
machine and verify first launch, sidecar startup, deep links, task execution,
the Settings desktop version check and GitHub download link, upgrade, and uninstall behavior.
Desktop updates query the latest published GitHub Release daily. Download and
installation start only after an explicit click in system settings or the update
rail action; verified packages then install and restart the application. Manual
GitHub downloads remain available. Windows NSIS and Linux AppImage use
electron-updater metadata; macOS uses a same-architecture ZIP, SHA-256 checks,
bundle identity/version and ad-hoc signature-integrity verification before replacing
the bundle after exit. These checks do not provide Developer ID authentication or
bypass operating-system security prompts. Publishing the draft is an explicit release step.

When packaging an existing application tag through `workflow_dispatch`, the image
acceptance script is loaded from the immutable `github.workflow_sha` revision.
The release preflight tools also run from that workflow revision and inspect
the requested tag's application checkout. This allows corrections to
release verification without moving an application tag or including later dev
changes. Image acceptance separately checks the host workbench assets and the
signaling-only P2P bootstrap JS, CSS and worker, then retains the existing STUN,
health, shared-import and persistence checks. Cache-versioned bootstrap URLs are matched by pathname while the full declared URL, including its query, is fetched during acceptance.

macOS builds use a native runner matrix (`macos-15` arm64 and `macos-15-intel`
x64), with an explicit matching CPython request and architecture checks. Each DMG
must pass `scripts/macos-desktop-acceptance.cjs` before its artifact is uploaded:
mount, copy, signature/architecture, actual first launch and restart, daemon version
and authentication, UTF-8 settings persistence and sidecar exit. Reports and
sanitized screenshots are uploaded separately from release installers. This does
not cover real-user Gatekeeper/quarantine, existing-installation upgrade/uninstall,
real LLM calls, or the Podman sandbox.

### v1.0.13 首轮安装包验收

2026-10-20 的[首轮构建](https://github.com/xzregg/workstep/actions/runs/39374390007)
成功发布双架构沙箱镜像并生成 Linux 包。macOS arm64 实际 DMG 启动、Windows
实际安装启动均发现后台缺少 `tinycss2`；皮肤模块已加入 daemon 锁文件，但桌面
`requirements-prod.txt` 未同步，导致导入失败。本轮已取消，未创建或正式发布 Release，
不能把“成功生成安装包”视为“启动验收通过”。Intel 验收尚未完成。

桌面依赖清单补齐 `tinycss2` 和 `webencodings`，CI 增加与 frozen daemon export
逐项比较的检查，覆盖版本、哈希和平台条件；仍排除按需安装的 SDK 引擎。
macOS 验收的失败清理增加有时限的自有子进程终止，避免启动错误对话框令任务悬挂。
新包须重新构建并完成验收后才能正式发布；本段不是重新验收通过的声明。

## Release payload hygiene

### Android APK

The tagged release also includes `WorkStep-android-unsigned.apk`. The Android job
runs release unit tests, release lint and `assembleRelease`, verifies the package
identity and refuses a signed substitute. The APK is covered by `SHA256SUMS.txt`.
It is deliberately **unsigned and cannot be installed until the downloader signs
it**. Subsequent upgrades require the same signing key; it cannot replace an
existing installation signed with another key. Do not publish a debug APK as a
formal release or generate disposable signing identities. The release command
synchronizes versionName with the common application version and increments
versionCode once per version; rerunning preparation is idempotent.
APK compilation and JVM tests do not replace real-device installation, WebView,
camera, microphone, notifications or P2P connectivity acceptance.

### Windows checkout bytes

SVG source and generated SVG icons use LF in Git attributes. Windows release jobs
also disable automatic CRLF conversion before checking out existing tags, which
may predate those attributes. Icon manifest hashes continue to validate the exact
canonical source and every generated variant; do not regenerate icons or skip the
guard just to accept checkout-induced byte changes.

Never copy the repository root into an installer or image. Keep only application
runtime files, compiled frontend assets, required packaged data, licenses and SBOM.
Repository `plans/`, test fixtures, temporary files, caches, logs, source maps,
databases, local credential/configuration files and `.env*` are not release inputs.
This excludes plans from distribution, not from Git history or the developer's
workspace. Do not delete source files to make a package clean.

Both desktop backend builders use `scripts/package_payload.py copy SOURCE NEW_DEST`
for first-party directory copies. It excludes prohibited paths, validates file
contents before copying, rejects symbolic links and preserves executable modes.
The destination must not already exist. `check DIR [DIR ...]` refuses a dirty
payload instead of silently removing files. The Electron `beforePack` hook checks
the actual injected daemon, Web assets and desktop source again with the bundled
Python interpreter; it fails the build on an error.

Docker excludes these files from its build context through `.dockerignore` and
checks application source and frontend artifacts inside the build. Its explicit
`--ignore-runtime-venv` exception preserves only the top-level locked environment;
it is not a general scan bypass for first-party directories. Do not remove Python
dependencies, browser binaries, fonts, skill references or legal notices as though
they were temporary files. No signing material is needed by the unsigned release.

The scanner shares the repository's high-confidence secret signatures. Candidate
values are suppressed in errors. The only documentation exception is the exact
already-reviewed role prompt content hash, not a directory or filename whitelist.
Unknown passwords, personal information or credentials with unrecognized formats
still require manual inspection; scanning is not a guarantee of complete absence.
Fix or remove the source of an unsafe payload rather than disabling the check.

Local regression tests exercise clean copies, local configuration exclusions,
ordinary-source secret candidates, symlink escapes, source preservation and real
runtime assets. A scoped baseline-versus-patch run also executes the actual shell
backend builder with offline downloader/version/SBOM substitutes. It is not native
Windows, Docker-image, installer or third-party dependency validation; those
remain release acceptance gates, and independent human review is still required.

### Docker 修改验收

- Docker 以最小可运行镜像为目标，依据实际构建与运行依赖取舍，不按文件大小机械排除源码或资源。修改复制与忽略规则前须核对跨应用共享模块、资源及本地 path 依赖；构建阶段保留必要输入，最终镜像仅保留运行必需内容。修改后必须实际构建镜像，用隔离的空数据目录启动并验证健康接口、主要页面及静态资源；涉及共享依赖时还须验证对应服务，不能仅凭构建成功或过滤检查通过认定可运行。

## Windows 安装包自动验收

The Windows acceptance workflows keep their isolated project fixtures under the
runner's user profile, within the default file-access boundary. Downloaded upgrade
baselines and acceptance reports retain their original runner artifact paths.
This also allows an updated workflow to verify an existing application tag without
moving the tag or relaxing the application's directory restrictions.

### 依赖安全更新的兼容性边界

2026-11-17 的依赖更新同步 daemon / gateway 锁文件、桌面生产依赖导出与容器 gateway 清单；源码安装最低 Python 为 3.11.5。不能仅凭锁文件更新或普通单元测试通过就宣称所有告警已关闭，桌面安装验收仍须在对应平台执行。

- `pydantic-ai-harness` 升至 0.69，配套 `pydantic-ai-slim` 2.69：SQLite 快照按消息正文去重，原生工作区按平台选择 `LocalWorkspace` / `WindowsWorkspace`，文件、Shell 和规划适配已迁移。当前组合仍不启用 CodeMode。旧内联 JSON 快照继续可读但不会自动去重；新版写入后旧 SDK 不能读取新格式，回滚前须考虑数据库兼容性。macOS 离线引擎回归不代表 Windows 原生或桌面安装验收通过。
- A2UI 上游最新 0.15 仍依赖 Zod 3；GHSA-mrhx-c7xc-m3w5 的修复版为 Zod 4.6.6。不能通过强制替换 Zod 主版本、屏蔽告警或类型强转宣称修复。WorkStep 不再直接依赖仅供 A2UI 类型使用的 Zod，但 A2UI 的传递依赖告警仍待上游兼容升级或独立迁移。

A2UI 的当前应用级缓解位于 `apps/web/src/utils/a2uiInputBudget.ts`：事件消息与 Markdown 围栏在进入 schema 校验前共用总量、宽度及深度预算；围栏还限制文本长度，并以单次平衡扫描代替反复解析未闭合 JSON。相关行为与组件入口回归覆盖正常内容保留、超限拒绝及两种入口。该措施限制 WorkStep 当前入口的资源放大风险，不改写上游包版本或宣称 Zod 依赖告警已经关闭；独立修复前后运行时证据仅针对入站预算和解析次数，不是完整浏览器内存耗尽或所有调用方的验收。

### v1.0.15 依赖兼容检查

首轮 Windows 在独立 CLI ACL 测试中缺少 daemon 的 Python 模块路径，导入 `services.config` 失败，尚未进入安装包验收。发布和试打包流程仅为该测试步骤设置 `PYTHONPATH=apps/daemon`；跨进程回归验证独立加载 CLI 后可解析隔离配置目录。应用标签源码不变，从更新后的 main 工作流调度已有 v1.0.15 标签重新构建；原标签不移动。只有 Windows 原生 ACL 测试与完整安装包验收都通过后才能发布。

合并远端依赖更新后，官网改用 Node 22（本机 Volta 22.22.2），以满足 Vitest 5 的运行时要求；手册截图检查改用 Node 原生 TypeScript 类型剥离，避免依赖 TypeScript 7 已移除的编译器接口。

Harness 0.60 的工作区接口与现有 WorkStep 适配层不兼容，本机回归出现 16 项失败（包括文件读取、Shell 与会话执行）。本次发布维持已适配的 Harness 0.27 与原锁定的 Pydantic AI 2.36 依赖，不以放宽测试或迁移功能实现的方式带入升级；0.60 的迁移另行验证。此处不是安装包验收通过的声明。

### macOS 大型 SDK 打包的文件上限

v1.0.14 首轮 macOS arm64 在临时签名扫描飞书 SDK 文件时触发 `EMFILE`，
未进入 DMG 启动验收，不能视为发布成功。Mac 发布、试打包和本机 DMG 脚本现复用
`scripts/file-limits.sh`，仅在打包 shell 内请求 65536 文件描述符，并遵守宿主硬上限。
首轮重试确认仅提高 shell 上限仍会失败；打包进程入口还需在加载签名器前，使用已有
`graceful-fs` 为异步文件打开增加耗尽排队。低上限真实文件打开测试覆盖原始 EMFILE
与排队后的完成；不删减 SDK、不跳过签名校验。可从最新 main 调度发布工作流、输入现有未发布标签，
使新版打包流程构建原标签源码；无需移动标签。通过安装启动验收后才能正式发布。

### v1.0.12 首次构建启动回归

2026-10-14 的 [发布构建](https://github.com/xzregg/workstep/actions/runs/38506803307)
完成镜像、macOS 和 Linux 打包，但 Windows 只通过中文路径安装，首次启动失败，
因此未创建或正式发布 Release。后台启动器把监听地址 `0.0.0.0` 直接写入
`WORKSTEP_DAEMON_URL`，新增本机 CLI 发现仅接受回环地址，导致启动异常。
启动器修复将 IPv4／IPv6 通配监听转换为 `127.0.0.1`／`[::1]` 客户端地址，
保留实际端口和原监听范围。回归覆盖通配及回环地址。
后续 Windows 原生检查还确认，继承 PowerShell 7 的模块路径会导致系统 PowerShell 5
无法加载 ACL 模块；ACL 子进程现在使用自身系统模块路径，规范化目录及文件所有者，
并验证拒绝任何允许其他用户读取的凭据。原生回归已通过，实际 Windows 完整验收仍在执行。
该修复不改变操作手册入口或安装步骤。

`Desktop release` 的 Windows job 在上传安装包前，调用
`scripts/windows-desktop-acceptance.cjs` 验证实际 NSIS 包；失败会阻止创建发布草稿。
它在 GitHub `windows-2025` 临时 runner 内安装到含中文和空格的路径，检查首次启动、
内置 daemon 健康及版本、实际任务列表／设置界面、桌面认证边界、占用端口回退、
`workstep://open` 深链接、退出时后台停止、重启后项目／任务／记忆保留和卸载后数据保留。
还会下载上一个正式版，验证原安装包升级后的数据保留。
旧版升级基线使用其支持的 ASCII 名称和项目路径建立数据；新包首次安装仍强制使用
中文路径、中文名称及表情符号，升级后也必须成功保存中文名称并在再次重启后保留。
这不代表旧版的中文配置缺陷已经消失。

已发布包可独立补测：运行 `Desktop package smoke`，`ref` 指向验收脚本所在分支，
设置 `acceptance_tag=v1.0.11`、`previous_tag=v1.0.10`。填写 `acceptance_tag` 时只运行
Windows 验收，下载原 Release 的 EXE 和 `SHA256SUMS.txt`；不重新打包、移动标签或修改附件。
修复代码可用同一流程构建并验收：`ref=dev`、`windows_only=true`、`acceptance_tag` 留空，
`previous_tag` 指定已发布的升级基线。产物仅上传 Actions artifact，不创建标签、Release
或镜像；即使 manifest 版本暂未递增，也不能把测试产物当作原已发布版本的替换包。
仅调整验收脚本时，可设置 `acceptance_run=<构建任务ID>` 复用该仓库的
`desktop-smoke-windows-x64` artifact，避免重新构建；此时 `acceptance_tag` 留空，
`ref` 的 manifest 版本必须与该包一致。报告记录实际 EXE 的 SHA-256。
脚本拒绝在开发者本机启动，演示配置、项目和用户数据均位于 runner 的临时目录。
Playwright 仅作为开发依赖，通过临时回环调试端口连接实际窗口，不修改正式包的安全 fuses。

无论成功失败都会上传 `windows-acceptance-evidence`（报告、窗口截图、进程日志，保留 14 天）；
验收还必须生成 `report.json` 且明确 `success: true`；缺失报告、未完成异步流程或只有
进程退出码为 0 都不能判定通过。
不上传配置、数据库、请求头或网络 trace。流程不调用真实 LLM，也不需要供应商密钥。
空工作流中的任务用于验证 CRUD 和持久化，不代表引擎执行已验收。
Windows Server 的自动检查不能替代 Windows 10/11 实机的 SmartScreen、托盘／系统通知、
原生目录选择／外部浏览器、真实认证引擎执行和 WSL2/Podman 沙箱检查；这些缺口继续登记。
更新设置的界面／IPC 检查使用临时用户目录中的可控 Release 缓存，避免共享 runner IP 的匿名
GitHub API 限流；不将其宣称为在线更新请求或浏览器下载跳转验收。

### v1.0.11 原始 Windows 包补测结果

2026-10-11 的 [GitHub 验收记录](https://github.com/xzregg/workstep/actions/runs/38067287127)
使用已发布原 EXE，并核对发布校验清单。中文／空格路径安装、首次启动、内置 daemon
版本、桌面 IPC 和业务接口认证检查通过；保存中文使用者名称时
`PUT /api/system-settings` 返回 500，整体验收失败，后续任务、重启、升级和卸载检查未执行。
原包内置 Python 的隔离复现确认：`ConfigStore._save()` 未指定文本编码，Windows runner
默认 `cp1252` 导致 `UnicodeEncodeError`。不能将该版本标为 Windows 功能验收通过，
也不能通过给验收进程强制设置 `PYTHONUTF8=1` 来掩盖正式启动路径的错误。
修复应进入新版本，再完整补测；已发布的 v1.0.11 标签和附件保持不变。
源码修复采用显式 UTF-8 读写；对无法按 UTF-8 解码的旧配置，先使用当前机器的本地编码
兼容读取，在下一次保存时迁移为 UTF-8，保留已有项目、设备身份和其他设置。
重启补测还发现 Windows 上通配地址监听可能与同账号已有的回环监听共存，导致桌面
连到占用端口的服务（见 [Microsoft Winsock 说明](https://learn.microsoft.com/en-us/windows/win32/winsock/using-so-reuseaddr-and-so-exclusiveaddruse)）。
源码启动器使用独占 socket，并持有自己的回环地址预约直到通配监听就绪；首选端口
被占用时改用空闲端口，保留 LAN 访问能力。原生 Windows socket 测试与实际重启验收
必须同时通过，不能只用 macOS 上的端口测试代替。

### Windows 修复源码验收结果

2026-10-11 的 [完整验收记录](https://github.com/xzregg/workstep/actions/runs/38097603643)
生成了 `success: true` 的报告，25 项检查全部完成。覆盖中文／空格路径安装、
中文及表情配置保存、端口冲突回退、实际任务／设置界面、深链接、退出清理、
覆盖安装原 v1.0.11、升级后保存中文配置并再次重启，以及卸载后数据保留。
验收复用 [源码构建产物](https://github.com/xzregg/workstep/actions/runs/38096823158)，
EXE 的 SHA-256 为 `d9effbc9311a5663276edca04c6d5045c3e529818c052cc41810fb1fc9f0c2bf`；
该测试包包含 UTF-8 和 Windows socket 修复，manifest 暂仍为 1.0.11，但不是已发布的
v1.0.11 原包。原标签、附件和镜像未替换，正式交付修复仍需发布新版本。

安装步骤使用有上限的五分钟预算，安装器非零退出或超时仍判失败；不跳过覆盖安装。
卸载检查先核对记忆内容，再比较卸载前后原始字节，兼容 Windows 原生 CRLF 而不放宽
数据保留要求。上文登记的实机、真实 LLM、沙箱和在线更新请求验收缺口仍保留。
本批没有改变用户界面入口或操作步骤；官网测试和构建通过，已提交版本的手册检查仍为
45/55 张截图，10 处既有缺口见 `apps/landing/src/manual/README.md`。

If a secret is ever committed, revoke it before rewriting Git history. Coordinate
history rewriting with contributors and forks; deleting a branch or force-pushing
does not itself revoke a credential.

## Linux AppImage installation acceptance

Run `Linux desktop acceptance` from main with `release_tag` pointing to the existing
draft or published tag and `previous_tag` pointing to the published upgrade baseline.
It downloads the original AppImages and `SHA256SUMS.txt`, without rebuilding or
replacing release assets. A disposable native Ubuntu 24.04 runner installs FUSE and
a virtual display, then launches the unchanged portable packages in fresh user homes.
The application sandbox and production fuses are retained. The checks cover the actual
Electron window, bundled daemon version and authentication, task/settings UI, UTF-8
settings and project/task/memory persistence, deep links, restart, replacement upgrade
and data retention after removing the portable application.

The `linux-acceptance-evidence` artifact includes `report.json`, screenshots and process
logs; acceptance requires `success: true` and matching original installer hashes.
This covers a clean CI Linux desktop environment, not physical GPU drivers, every
distribution, native notifications, authenticated model calls or Podman sandboxes.

The original v1.0.28 AppImage passed [Linux installation acceptance](https://github.com/xzregg/workstep/actions/runs/47106128879)
with 24 checks and a required `success: true` report. The upgrade baseline was the
original published v1.0.27 AppImage; both installers matched their release checksum
manifests. The application packages, tags and assets were not rebuilt or replaced.
