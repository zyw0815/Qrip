# Apple Music native-worker contention validation (#134)

## English

### Report and reproduced defects

A macOS ARM64 tester on `1.2.3-test.2` signed in successfully, but album transfers failed at `wrapper_context` with local Wrapper HTTP 503 / `worker_busy`, even at the third whole-song attempt. Reopening Qrip restored downloads. The source was ALAC 16-bit / 44.1 kHz under a 24-bit / 192 kHz ceiling.

The pinned Wrapper has a single native-worker mutex and rejects concurrent calls immediately. Qrip's Wrapper client serialized requests only per instance; runtime `/session` probes and sign-in clients used separate connections. Two deterministic regressions fail on base `c0a00b4`: a held health request rejects a context request, and two explicit busy replies are not recovered inside one context request. Both pass after this change. The tester's original lock owner was not recorded, so this does not identify which particular operation occupied that user's worker.

### Implementation

- `python/apple_worker.py` shares an event-loop-local gate per service origin across provider, runtime health and session clients. It intercepts only fixed native routes; catalog, media, `/info` and pending-challenge GETs retain their existing behavior.
- A health probe still validates `/info`, but skips native `/session` while Qrip has pending native work. Only an already-proven native handshake remains healthy; an unverified service does not become ready from static metadata alone.
- GET recovery requires **HTTP 503 + `worker_busy` + boolean `retryable=true` + boolean `restart_required=false`**. Backoff grows from 0.25 to 2 seconds. Queueing and busy recovery share a 135-second window, slightly longer than Wrapper's 125-second ordinary-command bound. An executing HTTP request retains its existing timeout; it is not interrupted just because the waiting window expires.
- The gate is released during backoff, allowing a verification-code POST to progress. Password, verification-code, restore and logout POSTs are never replayed by this policy. Other errors retain their existing transport behavior.
- Exhaustion raises a fixed `WorkerBusyTimeout`, reports `runtime_busy` in both UI languages, preserves login and prevents another three complete song attempts. Queue-only timeouts do not invent a Wrapper HTTP status.
- Cancellation frees local queue state promptly. If native IPC continues after an HTTP disconnect, the next read waits for explicit busy replies to clear instead of assuming the previous operation stopped.
- Exported `apple_worker` contains the current operation, pending requests and the last 32 outcomes, with fixed operation/state labels, durations, retry counts and numeric HTTP status. Busy recovery, waiting exhaustion and cancellation additionally enter the existing bounded `apple_session_lifecycle` history, surviving reopening Qrip. Known local blockers are labeled; unknown remote owners are not guessed. Python, renderer and Electron apply allowlists. No account, password, code, token, key URI, signed URL, payload, raw exception or command line is stored.

### Verification

Local final checks: **699 backend + 127 frontend + 80 Electron = 906 tests**, no skips; frontend build, Electron compilation and Node typecheck passed.

Coverage includes cross-client queueing, independent origins, preserved request data, strict busy classification, non-replayed POSTs, verification progress during backoff, cancellation while queued/backing off and exactly at lock handoff, finite exhaustion, no repeated whole-song attempts, account-state preservation, live diagnostic snapshots, restart-retained history and malformed/private-field rejection.

Real loopback HTTP fixtures exercise the unmodified Gamdl Wrapper client. Generated ALAC audio additionally runs the real transfer, mux/tag, strict decode, PCM hash comparison and publication paths in both ALAC and FLAC modes. A synthetic context exchange is injected at transfer entry; the audio fixture is unencrypted and this is **not** a real-account/native-DRM download acceptance test.

Native CI results and the exact tested commit are recorded in issue #134. Local audit evidence also includes the original source archive/SHA256, original failures, command logs, frozen-backend checks and patch round-trip verification.

### Recovery

No VM restart, service restart, account deletion, WSL reset or data migration is part of this fix. To undo the source change, revert the fix commit (or its merge commit with `git revert -m 1` on a separate branch). Do not delete the application profile or VM. A reverse patch is verified on an extra source copy during delivery.

## 中文

### 反馈与复现

macOS ARM64 用户在 `1.2.3-test.2` 登录成功后，专辑下载在 `wrapper_context` 报本机 Wrapper HTTP 503 / `worker_busy`，第三次整曲尝试仍失败，退出重开 Qrip 后恢复。歌曲为 ALAC 16-bit / 44.1 kHz，低于设置的 24-bit / 192 kHz 上限。

固定版本的 Wrapper 只有一个原生进程锁，并发请求会被直接拒绝。原来的 Qrip 只在单个 Wrapper 客户端实例内排队，运行环境 `/session` 检查及登录客户端使用其他连接。基线 `c0a00b4` 上的两个回归用例失败：健康检查占用时上下文请求被拒绝；明确的繁忙响应无法在同一次上下文请求内恢复。修复后均通过。用户现场没有记录锁的占用者，因此本轮没有将某个具体操作认定为现场根因。

### 实现

- `python/apple_worker.py` 按服务地址共用当前事件循环的请求队列，覆盖下载、运行环境检查与会话客户端。只处理固定的原生接口；曲库、媒体、`/info` 和查询待输入验证码的 GET 保留原有行为。
- 健康检查仍先验证 `/info`；Qrip 有待完成的原生请求时，不再插入 `/session`。只有已经通过原生握手的服务能维持就绪，未经验证的服务不会只靠静态信息变成就绪。
- 仅在 **HTTP 503、`worker_busy`、布尔 `retryable=true`、布尔 `restart_required=false` 同时成立**时恢复 GET。等待从 0.25 秒逐步增加至 2 秒；排队和繁忙恢复共用 135 秒窗口，略长于 Wrapper 普通原生命令的 125 秒限制。已经执行的 HTTP 请求沿用原超时，不会因等待窗口到期而中断。
- 重试间隔内释放队列，允许验证码 POST 继续。密码、验证码、恢复和注销 POST 都不会由此策略重发；其他错误沿用原传输逻辑。
- 等待耗尽后返回固定的 `WorkerBusyTimeout` 和双语 `runtime_busy` 提示，保留登录状态，避免再重复三遍整首下载。本地排队超时不会伪造 Wrapper HTTP 状态。
- 取消时及时清理本地队列。如果 HTTP 断开后原生 IPC 仍在继续，下一次读取会等明确的繁忙响应消失，而不是假定之前的操作已经结束。
- `apple_worker` 导出正在执行的操作、排队请求和最近 32 条结果，只保留固定操作名、状态、耗时、重试次数和数字 HTTP 状态。繁忙恢复、等待超时与取消还会进入已有的有限条数 `apple_session_lifecycle`，重开后仍能导出。已知的本地占用操作会注明，未知的远端占用者不猜测。Python、前端与 Electron 均做白名单过滤，不保存账号、密码、验证码、令牌、密钥 URI、签名链接、请求正文、原始异常或命令行。

### 验证

本地最终 **后端 699、前端 127、Electron 80，共 906 项测试通过，无跳过**；前端构建、Electron 编译及 Node 类型检查通过。

覆盖跨客户端排队、独立服务、请求参数保持、繁忙响应严格分类、POST 不重发、等待时验证码可继续、排队及重试期间取消、锁刚好交接时取消、有限等待、避免重复整曲、保留账号状态、实时诊断、跨重启历史及异常字段脱敏。

真实本机 HTTP 测试使用未修改的 Gamdl Wrapper 客户端。生成的 ALAC 音频另外走完真实传输、封装、标签、严格解码、PCM 哈希比对和发布，覆盖 ALAC 与 FLAC。上下文请求在传输入口人工注入；测试音频未加密，**不是实际账号／原生 DRM 下载验收**。

原生 CI 结果及精确测试提交记录在 #134。审计还保存原源码归档及 SHA256、原版失败、命令日志、打包后端验证和补丁往返验证。

### 恢复

本修复不执行虚拟机／服务重启、账号删除、WSL 重置或数据迁移。需要撤销时，在独立分支 revert 修复提交，或用 `git revert -m 1` 撤销合并；不删除应用数据和虚拟机。交付时会在额外源码副本上验证反向补丁。
