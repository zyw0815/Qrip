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

Final local checks pass **588 backend**, **115 frontend**, **72 Electron** tests (775 total), no skips, plus TypeScript/Vite, Electron source compilation and Node configuration typecheck.

The actual FastAPI routes and Gamdl HTTP transport are exercised with synthetic MockTransport responses: authenticated state -> local Wrapper context 403 -> account/diagnostic endpoints report recovery required -> explicit restore -> authenticated state and cleared diagnostic, without a logout or password/code submission. Coverage also includes Apple-only navigation preservation, both UI languages, individual-source 403 safety, subsequent-track request suppression, failed restoration, cancellation, Qobuz independence, optional-dependency degradation and Electron diagnostic privacy. Tests use temporary output/profile directories and no real account or production runtime.

Native CI results are recorded separately on the issue and in the local audit directory when completed. Controlled replay is not a claim that the spontaneous native-session loss was reproduced with the maintainer's live account. Keep this issue and branch open until the maintainer tests the changed UI and restore behavior.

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

最终本地后端 **588**、前端 **115**、Electron **72** 项（共 775 项）通过，无跳过；前端、Electron 和 Node 配置编译通过。

使用真实 FastAPI 路由与 Gamdl HTTP 客户端配合模拟网络响应，验证“已登录 → 本机解密服务 403 → 账号／诊断接口提示恢复 → 用户主动恢复 → 已登录并清除诊断”，不先退出，不提交密码／验证码。另覆盖 Apple-only 主界面保留、双语展示、曲库 403 不误判、后续曲目请求拦截、恢复失败、取消、Qobuz 独立、可选依赖缺失降级及 Electron 导出隐私。测试使用临时目录和模拟账号，不操作正式运行环境。

原生 CI 完成后另在 issue 和本地审计目录记录。受控回放不冒充维护者真实账号的自发掉会话复现；等待维护者测试新版界面和恢复行为后，再决定合并与关闭 issue。
