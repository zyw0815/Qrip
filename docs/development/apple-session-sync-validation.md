# Apple Music download-session state synchronization — issue #129

## English

Baseline: develop `59b385ef23975508828f89c8c0d94658dfea9c4e`. Branch: `yiwei-zhang/apple-session-sync`. Test version: `1.2.3-test.1`. This branch is separate from the ongoing Windows 10 experiment.

### Observed failure and fix

The maintainer reported macOS ARM64 version 1.2.2 showing “Signed in · Ready to download” while the local Wrapper rejected `wrapper_context` with HTTP 403 / `authentication_required`. The supplied runtime-only diagnostic reports `runtime_ready`; it does not establish a valid download session. The maintainer confirmed that signing out and restoring saved sign-in restored downloading. The exact reason for the original native-session loss is not established by these files.

The old account status tested only whether an API client remained in memory. Added tests against the unchanged code reproduced the stale authenticated status and lack of a recovery UI without signing out.

- Only explicit local Wrapper HTTP 401/403 with allowlisted `authentication_required` or `session_expired` marks the account as needing recovery. Ordinary Apple catalog 403s, ambiguous local errors, network failures and busy workers do not invalidate the global sign-in.
- Public account status becomes `authenticated: false, session_recovery_required: true`. The saved account and clients are retained until an explicit restore/replacement or sign-out. New Apple work is blocked locally; later collection tracks do not repeatedly request an unauthenticated service.
- The existing session and failed-download APIs retain fixed diagnostic fields, with download-session failure exported through the Python, renderer and Electron allowlists. Raw bodies, tokens, signed links and private error text are excluded.
- The current main view and download history remain mounted for an Apple-only user. A warning links to Settings; the account reads “Session needs recovery · Downloads unavailable” and exposes the saved-session restore flow automatically. An intentional sign-out option remains available. Qobuz is independent.
- Restoring uses the existing explicit restore endpoint. No password/code POST replay, automatic whole-album retry, native-session reset, VM/WSL deletion or account/settings cleanup was added. Successful reconnection clears the recovery flag and diagnostic; failed recovery retains the flag and saved configuration.

### Verification

The original source passed 580 backend, 110 frontend and 71 Electron tests. New controlled regressions failed on the original stale account status and absent recovery UI before production edits. One initial direct unittest command omitted the repository's Python source path; it was corrected and rerun. One synthetic restore fixture initially omitted its runtime URL; the fixture was fixed, not production error handling. After removing a duplicate recovery button, the SSR assertion was corrected to expect the mounted form's initial readiness check; the stateful component test separately clicks the actual restore control after readiness.

The initial state-sync implementation passed **588 backend**, **115 frontend**, **72 Electron** tests (775 total), no skips, plus TypeScript/Vite, Electron source compilation and Node configuration typecheck.

The actual FastAPI routes and Gamdl HTTP transport are exercised with synthetic MockTransport responses: authenticated state -> local Wrapper context 403 -> account/diagnostic endpoints report recovery required -> explicit restore -> authenticated state and cleared diagnostic, without a logout or password/code submission. Coverage also includes Apple-only navigation preservation, both UI languages, individual-source 403 safety, subsequent-track request suppression, failed restoration, cancellation, Qobuz independence, optional-dependency degradation and Electron diagnostic privacy. Tests use temporary output/profile directories and no real account or production runtime.

Native CI results are recorded separately on the issue and in the local audit directory when completed. Controlled replay is not a claim that the spontaneous native-session loss was reproduced with the maintainer's live account. The maintainer subsequently approved adding lifecycle diagnostics, then merging into develop and closing #129 after validation. Future spontaneous session-loss reports can use the retained history.

### Persistent lifecycle diagnostics

Issue #129 also adds a separate `apple_session_lifecycle` export. Its last 64 structural events are saved atomically in `apple-session-lifecycle.json` in Qrip's data directory. They survive normal app restarts and successful recovery; clearing the current login error does not clear this history. Auth polls record state transitions only.

Events cover backend startup/shutdown, account availability and saved-session flags, automatic restore attempts/failure stages, skipped restoration reasons, cooldown retries, manual restore/login, connection replacement and explicit download authentication loss. Unix timestamps and per-backend elapsed milliseconds allow the close/reopen sequence to be reconstructed without account identifiers. Repeated backend-start events do not by themselves establish a crash.

On managed macOS Lima, successful connection, download start and explicit authentication loss also take a two-second-bounded, read-only systemd `/proc` snapshot: service PID/start time/restart count/exit status and up to eight child PID/start-time pairs. These can reveal daemon or native-child replacement. Windows retains the same host lifecycle events but marks guest process observations unavailable; it does not invoke WSL merely to inspect a possibly stopped guest. External services are marked external. No observation starts, repairs or stops a runtime or makes extra native authentication requests.

Export diagnostics after the problem, even if saved-session recovery has already succeeded. Backend, renderer and Electron each whitelist the new schema. Raw journal lines, command lines, environments, credentials, account names, private paths, track IDs and signed URLs are excluded. Storage or observation failure must not interrupt login/downloads. Controlled tests cover persistence, bounded history, close/reopen with failed automatic restoration, retained successful manual recovery evidence, poll deduplication and privacy; native session loss itself still needs real-world feedback.

After integrating develop `aaf7ba2` (shared Windows connection/recovery), local checks passed **639 backend**, **125 frontend**, **77 Electron** tests (841 total), no skips, and all builds/typechecks. Both connection diagnostics and lifecycle history are retained. Explicit restore accepts an expired session as well as a logged-out one; an already-authenticated service is reattached without a restore/login POST. The persisted history keeps fixed connection step/service/status and shutdown-cancellation codes.

## 中文

基线为 develop 的 `59b385ef23975508828f89c8c0d94658dfea9c4e`，分支 `yiwei-zhang/apple-session-sync`，测试版本 `1.2.3-test.1`。与正在处理的 Win10 实验分支分开。

### 已观察的问题与修改

维护者的 macOS ARM64 正式版 1.2.2 显示“已登录 · 可下载”，但本机 Wrapper 的 `wrapper_context` 返回 HTTP 403 / `authentication_required`。所附仅运行环境诊断为 `runtime_ready`，运行环境就绪不等于下载会话有效。维护者确认退出后恢复已保存登录可继续下载；原生会话最初为什么失效，需要另外定位。

旧账号状态只判断内存中是否仍有 API 客户端。改业务代码前，新增回归在旧代码复现认证失败后仍显示已登录、缺少无需退出的恢复入口。

- 仅识别本机 Wrapper 明确的 HTTP 401/403 与 `authentication_required`／`session_expired`。普通 Apple 曲库 403、不明确的本机错误、网络失败和服务忙都不全局判作退出。
- 状态改为 `authenticated: false, session_recovery_required: true`。保留已保存账号和当前客户端，直到用户主动恢复／换账号或退出。后续 Apple 操作先在本机拦截，专辑后续曲目不反复请求已拒绝认证的服务。
- 原有下载错误报告保留固定诊断，并通过后端、界面和 Electron 白名单导出下载会话失效信息，不导出响应体、令牌、签名链接和原始错误文本。
- 只有 Apple 账号的用户仍保留主界面和下载记录。警告可跳到设置，账号显示“会话需要恢复 · 暂不可下载”，自动展开已有恢复流程；仍保留主动退出选项。Qobuz 状态独立。
- 恢复沿用现有手动入口，不自动重发密码／验证码、不自动重下整张专辑，不重置本机会话、虚拟机、WSL 或账号配置。恢复成功清除失效状态和诊断，失败则继续保留提示与原有配置。

### 验证

原版后端 580、前端 110、Electron 71 项通过。新增受控测试在旧版复现状态与界面问题。最初一次直接 unittest 命令漏了源码路径，修正后重跑；一次模拟恢复对象漏了运行时 URL，修正测试夹具后通过，未通过放宽业务错误处理绕过测试。去掉重复恢复按钮后，SSR 测试改为检查已挂载表单的初始运行环境检查；带状态组件测试另行等待 ready 后点击实际恢复按钮。

最初状态同步实现的本地后端 **588**、前端 **115**、Electron **72** 项（共 775 项）通过，无跳过；前端、Electron 和 Node 配置编译通过。

使用真实 FastAPI 路由与 Gamdl HTTP 客户端配合模拟网络响应，验证“已登录 → 本机解密服务 403 → 账号／诊断接口提示恢复 → 用户主动恢复 → 已登录并清除诊断”，不先退出，不提交密码／验证码。另覆盖 Apple-only 主界面保留、双语展示、曲库 403 不误判、后续曲目请求拦截、恢复失败、取消、Qobuz 独立、可选依赖缺失降级及 Electron 导出隐私。测试使用临时目录和模拟账号，不操作正式运行环境。

原生 CI 完成后另在 issue 和本地审计目录记录。受控回放不冒充维护者真实账号的自发掉会话复现；维护者随后批准补充生命周期诊断，验证后合并 develop 并关闭 #129。后续自发掉会话的反馈可使用保留的历史继续排查。

### 跨重启的会话诊断

#129 另增加独立的 `apple_session_lifecycle` 导出字段。最近 64 条结构化事件原子保存到 Qrip 数据目录中的 `apple-session-lifecycle.json`，关闭重开、恢复成功后继续保留；清除当前登录错误不会清除此历史。账号轮询只记录状态变化。

记录后台启动／关闭、账号可用状态与已保存会话标记、自动恢复尝试与失败步骤、跳过恢复的原因、冷却重试、手动恢复／登录、连接替换，以及下载时明确的认证失效。使用时间戳与每次后台运行内的相对毫秒数还原关闭重开过程，不记录账号身份。多次后台启动记录本身不直接认定为崩溃。

托管 macOS Lima 在连接成功、开始下载和明确认证失效时，另读取限时两秒的 systemd／`/proc` 快照：服务 PID、启动时间、重启次数、退出状态，以及最多八个子进程的 PID／启动时间，供比较服务或原生子进程是否被替换。Windows 保留相同的宿主会话事件，但将客体进程快照标为不可用，不为诊断进入可能已停止的 WSL；外部服务单独标记。采样不启动、修复或停止运行环境，不额外发原生认证请求。

出现问题后导出诊断即可，恢复已保存登录成功后也能导出先前记录。后端、界面和 Electron 均再次执行字段白名单；不记录原始日志、进程命令行、环境变量、密码、令牌、账号、私有路径、歌曲 ID 或签名链接。写日志或采样失败不打断登录／下载。受控测试覆盖跨重启保留、容量限制、重开后自动恢复失败、手动恢复成功后保留故障记录、轮询去重和隐私；自发失效原因继续等实际反馈。

合入 develop `aaf7ba2` 的 Windows 共用连接／恢复修改后，本地后端 **639**、前端 **125**、Electron **77** 项（共 841 项）通过，无跳过，构建与类型检查通过。连接诊断和生命周期记录同时保留；主动恢复兼容 expired 和 logged_out 状态，服务已有登录时只重新连接，不提交恢复／登录 POST。历史中保留固定的连接步骤、服务、状态码和关闭时取消恢复的原因。
