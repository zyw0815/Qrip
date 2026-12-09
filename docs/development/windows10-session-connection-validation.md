# Windows session attachment follow-up — issue #123

Integration update / 合并更新（2026-12-09）：The recipient recovered the old environment with win10.3 and downloaded a song; the maintainer approved integration into develop. The following win10.2 validation is historical. The sign-in and recovery changes are shared by Windows 10 and 11. / 用户使用 win10.3 找回旧环境后已下载歌曲，维护者批准合入 develop。以下 win10.2 验证属于历史记录；登录及环境找回由 Win10、Win11 共用。

## English

Baseline: `75eee682d602f0082b97eefdbabc86f41df67aae`, the existing Windows 10 experimental branch. Test version: `1.2.2-win10.2`. This section records the isolated test package before integration, not a formal release.

### Field evidence and changes

The recipient's `1.2.2-win10.1` report shows Windows build 19045, WSL 2.6.3.0, owned/matched storage and runtime ready. One report contains a successful local login response (200), followed by `session_connect_failed` with Gamdl HTTP 502; another contains `already_authenticated` / 409 on a login request. These reports do not identify which attachment request produced 502 and do not establish a Windows 10-specific or Apple upstream root cause.

- A failed attachment after completed native sign-in leaves verification mode and unlocks explicit session reconnection. Incorrect codes retain their pending challenge. A late challenge lookup cannot restore an obsolete verification form.
- `already_authenticated` has a separate translated message. Reusing the old account requires the user's restore click; the entered account is not silently substituted.
- Explicit restore first queries the local session. An authenticated session is connected without a restore/login POST. A logged-out session uses the existing restore operation; a pending verification or restoration is not replaced.
- Factory-time request diagnostics distinguish local identity, local session, local restore, credential export and Apple account validation. `connect_step`, `connect_service` and `connect_http_status` are independently allowlisted in Python, renderer and Electron export. The original login/verification/restore response status is separate from the subsequent connection response. No bodies, credentials, full URLs, headers or query values are retained.
- Existing Gamdl GET/HEAD retry behavior is unchanged. No password, verification-code or music-token POST retry was added. Authentication/subscription failures remain errors, and a failed/cancelled candidate preserves the previous account. Externally supplied diagnostic HTTP clients close with their owning session; observation hooks end after attachment, while the license-status hook remains.

### Verification in this checkout

Before production changes, the added frontend tests reproduced the stuck verification mode and lost diagnostic fields. Added backend regressions failed on the baseline's error classification and unconditional restore POST. These controlled fixtures are separate from the recipient's real reports.

Local final checks: **544 backend**, **109 frontend**, **68 Electron** tests; no skips. TypeScript/Vite and Electron source compilation passed. The HTTP API test replays local login 200 -> account-validation 502 -> explicit reconnect 200 through the actual routes and Gamdl factories, with no second login or verification POST. Mock transports use synthetic accounts only. Additional coverage includes each factory request failing independently, pending verification, incorrect codes, stale challenge replies, previous-session preservation, cancellation, HTTP-client cleanup and diagnostic privacy through Electron export.

Native CI and the resulting installer are recorded separately in the delivered test package. No live Windows 10 sign-in/download success is claimed here. The recipient must test normal reopening, retrying the saved account and a playable track; if 502 persists, export the new diagnostic at that failure state.

## 中文

基线为原 Win10 实验分支的 `75eee682d602f0082b97eefdbabc86f41df67aae`，测试版本 `1.2.2-win10.2`。本节记录合并前的独立测试包，不是正式发布。

### 用户反馈与修改

旧测试版报告显示 Windows build 19045、WSL 2.6.3.0，专用环境归属和存储匹配、运行环境 ready。一份报告是本机登录请求 200 后 `session_connect_failed` / Gamdl HTTP 502，另一份为登录请求 `already_authenticated` / 409。旧报告没有记录具体哪个连接请求返回 502，不将它归因于特定 Win10 或 Apple 上游问题。

- 原生登录完成、但接入失败时退出验证码界面，开放用户主动重试；验证码错误仍保留有效验证流程。过期的验证码查询响应不能重新锁住恢复按钮。
- “已有登录”单独提示，由用户主动点恢复来接入原账号，不静默切换成刚输入的另一个账号。
- 手动恢复先查询会话：已登录时直接接入，不再发恢复／登录 POST；未登录时沿用原恢复流程；进行中的验证码和恢复不被替换。
- 在客户端创建阶段就记录固定的本地身份检查、会话查询、会话恢复、凭据获取、Apple 账号校验步骤。新增三个连接字段在 Python、前端、Electron 导出分别过滤；原登录／验证／恢复响应与后续连接响应分开展示。不保存响应体、凭据、完整链接、请求头和查询参数。
- 不新增密码、验证码或音乐令牌 POST 自动重试，保留 Gamdl 原有 GET/HEAD 重试行为。认证／订阅错误照常失败；候选连接失败或取消时保留原账号。诊断专用 HTTP 客户端随所属会话关闭，接入完成后移除诊断钩子、保留许可状态观察。

### 本地验证

改业务代码前，新前端回归在旧版复现验证码界面卡住、连接诊断字段被丢弃；后端回归复现已有登录被混为忙碌、恢复入口无条件发恢复 POST。模拟测试与用户真实诊断分别记录。

最终本地回归：**后端 544、前端 109、Electron 68 项**，无跳过，前端与 Electron 编译通过。HTTP API 测试通过实际路由和 Gamdl 客户端工厂，模拟“本机登录 200 → 账号校验 502 → 主动重连 200”，仅有一次登录 POST，不重复密码／验证码请求。另覆盖各个请求独立失败、有效验证码、过期响应、账号保留、取消、HTTP 客户端清理及 Electron 导出脱敏。

原生 CI 和真实安装器记录随测试包交付。本轮没有冒充 Win10 实机登录／下载成功；仍需反馈用户测试重新打开、恢复原账号和一首可播放歌曲。若再次 502，请在报错状态导出新版诊断。
