# Apple Music deferred automatic recovery — issue #114 reopened

## English

Base: develop `00b2c0f`; test version `1.2.2-test.4`. The maintainer reported that Restore saved sign-in succeeds after the apparent logout. The original source reproduced one matching gap: four temporary startup failures exhaust automatic restoration, and the process-wide attempted flag blocks later automatic attempts even when the next preparation would succeed. Manual restoration bypasses that gate. The original first failure on the maintainer's machine is still to be captured.

### Changes

- Keep the initial four-attempt burst, 2/5/10-second backoff, 45-second attempt and 180-second burst limits. After a classified temporary failure, schedule one further attempt after 30/60/120/300 seconds, capped at a five-minute cooldown. These later attempts do not repeat a four-request burst. Success resets the cooldown. Status polls stay read-only and non-blocking.
- Reuse the one restoration task and session lock. Logout, manual login/verification/restoration and backend shutdown cancel the pending timer and current automatic attempt. Terminal authentication, missing saved sessions, subscription and setup errors do not loop. Download activity defers restoration rather than replacing the active account.
- Record automatic restoration's preparation/request/validation/connection stage, attempt and fixed restore code. Preserve allowed local-service HTTP/native validation fields and structural exception types. Do not store credentials, raw responses or exception messages. A recovered automatic failure remains exportable with `outcome=recovered` and is not shown as a new login error.
- Re-sanitize the extra fields at the renderer and Electron export boundaries; rebuild `dist-electron`. Both languages explain scheduled recovery instead of requiring account re-entry.

### Verification

Before implementation, the expanded integration run failed with four assertions and one timeout; the frontend had two failing new tests. After implementation: **577 backend, 110 frontend, 66 Electron tests passed**, no skips. Frontend and Electron builds passed. Coverage includes delayed success after exhaustion, growing/capped cooldowns, authentication stop conditions, session-lock/concurrent-call safety, native HTTP/transport classification, manual takeover, explicit logout during a later attempt, shutdown cancellation, schema exclusions and translated UI.

An isolated Electron window used the actual compiled frontend/backend and existing real native service. Only runtime preparation was fault-injected four times and the initial burst gaps shortened; the new **30-second cooldown was unchanged**. Without entering credentials or clicking Restore, the fifth preparation used real session restoration and connection, reached authenticated/complete, and returned 20 catalog results (HTTP 200). The UI showed the scheduled retry and fixed preparation-failure details, then automatically switched to Main. The owned frontend/backend were closed, followed by a **normal source launch with no fault injection or fake authentication**, which restored the saved session and showed version `1.2.2-test.4` and Signed in in Settings.

Production settings, credentials and app configuration SHA256 values match their initial snapshot. An original-source archive and a forward/reverse patch are retained outside the repository; reversal is checked on an extra source copy. The maintainer approved merging directly into develop and removing the temporary tests. Long-interval behavior remains unverified by this approval; any recurrence should reopen #114 with the new automatic-restoration diagnostics. This is local macOS/warm-native-session verification, not a Windows installer, cold-VM startup or long-term token-expiry test.

[Safe verification fields](evidence/apple-session-recovery-20261208.json).

## 中文

基线：develop `00b2c0f`；测试版本 `1.2.2-test.4`。维护者反馈，掉登录后点击“恢复已保存的登录”可以成功。原版源码复现了相符的一处缺口：启动暂时失败四次后，进程内的已尝试标记让后续自动恢复直接返回，即使下一次准备环境就能成功也不会再试；手动恢复则绕过这一限制。维护者实机最初那次失败的具体原因仍需诊断捕获。

### 改动

- 保留首轮最多四次尝试、2/5/10 秒退避、单次 45 秒和整轮 180 秒限制。已分类的临时失败后，按 30/60/120/300 秒安排后续单次尝试，冷却最长五分钟；不会每次再连发四次。成功后重置冷却。状态查询继续只读、不等待网络恢复。
- 复用一个恢复任务与会话锁。退出账号、手动登录／验证码／恢复，以及后端关闭，都会取消定时器和正在进行的自动尝试。明确认证失败、无已存会话、订阅及安装配置错误不会循环尝试；下载活动只延后恢复，不替换使用中的账号。
- 记录自动恢复的环境准备／请求／校验／连接步骤、尝试次数及固定恢复错误码，保留白名单中的本地服务 HTTP／原生校验字段和结构化异常类型。不保存凭证、原始响应或异常原文。恢复成功后将旧错误标为 `outcome=recovered`，仍可导出，但不再作为新登录错误显示。
- 前端及 Electron 导出再次校验新增字段，并重新编译 `dist-electron`。中英文均明确提示稍后自动恢复，不要求先重新输入账号。

### 验证

修改前，扩展的集成测试有四项断言失败和一项超时，前端两项新增测试失败。修改后：**后端 577、前端 110、Electron 66 项通过**，无跳过；前端及 Electron 构建通过。覆盖首轮耗尽后延迟成功、冷却递增与上限、认证停止规则、会话锁／并发安全、原生 HTTP／连接错误分类、手动接管、后续尝试中主动退出、关闭取消、字段排除和双语界面。

独立 Electron 窗口加载真实编译后的前后端，复用现有真实原生服务。仅注入四次环境准备失败并缩短首轮间隔，新增的 **30 秒冷却保持原值**。无需输入凭证或点击恢复，第五次准备后实际恢复原生会话、连接成功，状态达到 authenticated／complete，并查询到 20 条目录结果（HTTP 200）。界面先显示稍后重试及固定的准备失败详情，随后自动进入主界面。关闭本轮前后端后，再以**不注入故障、不虚假认证的正常源码**重开，已存会话恢复成功，设置页显示版本 `1.2.2-test.4` 和已登录。

正式设置、凭证及应用配置文件的 SHA256 与初始快照一致。原始源码归档及正／反向补丁保存在仓库外，在额外源码副本上检查恢复。维护者已同意直接合入 develop 并清理临时测试；这次批准不作为长间隔使用通过的记录。后续若复发，使用新增自动恢复诊断重新打开 #114 跟进。本轮为本机 macOS／暖原生会话验证，不作为 Windows 安装包、虚拟机冷启动或长期令牌失效的测试。

[脱敏验证字段](evidence/apple-session-recovery-20261208.json)。
