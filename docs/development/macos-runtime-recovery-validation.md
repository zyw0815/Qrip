# macOS first-boot and shared-directory recovery — issue #131

## English

### Cause and changes

The affected 1.2.2 host completed its initial apt index download in 17 minutes 41 seconds, exceeding Qrip's former 300-second Lima start budget. On a retry, the old boot-asset assembler deleted and replaced the shared directory. A running VZ/virtiofs mount could retain the deleted directory: the host had `wrapperd`, but the guest did not, so the service could not be installed.

- Keep existing shared-root and subdirectory identities; replace only individually verified runtime files. Reject links, unexpected files and type conflicts without deleting them.
- Allow a bounded 20-minute Lima start and wait for cloud-init plus Lima's current-instance completion marker before installing the guest service. Warning-only cloud-init status does not itself fail a completed boot.
- Check guest file contents against host SHA256s. For a mismatched share, verify the private VM's ownership and incomplete bootstrap state, restart that instance once, then recheck before installing. Revalidate ownership before restart and before installation. Do not delete the disk, reset accounts or restart unrelated instances.
- Report separate inspection/start/guest-boot/share/install/service errors. Export only fixed-schema stages, results, exit codes and coarse error categories; no raw output, paths, account identifiers or tokens.
- Version: `1.2.3-test.2`. No change to Windows preparation or Apple account authentication.

### Real isolated VM verification

A real VZ Debian VM used a separate random Lima home, separate profile and port 18135. Verified local runtime libraries were copied privately for the test; no saved account or existing VM was copied. The test-only VM skipped Lima's default dependency download to isolate mount behavior; the production configuration still performs normal dependency setup.

1. Confirmed the initial guest share matched the verified host files.
2. Executed the old delete-and-replace directory operation: the host file remained present while the running guest lost access. This reproduced the stale share on real VZ.
3. Ran the modified preparation: one owned-instance restart repaired the share, installed the service and passed the real native handshake (`runtime_ready`).
4. Confirmed the new host root inode and a synthetic guest-home account marker survived recovery.
5. Stopped and deleted only the ownership-checked test VM and its random test profile.

Additional regressions cover stable nested directories, damaged public files, unexpected-file preservation, rejected links, real checksum-script execution, healthy shares without restart, one-restart limit, ownership changes before/after stop, guest-boot timeout, cancellation, child-process cleanup, foreign running VMs and diagnostics filtering. Real root, directory and file symlinks were separately rejected on macOS.

Original test-build checks passed: **660 backend + 126 frontend + 78 Electron = 864 tests**, zero skipped; frontend build, Electron compilation and Node typecheck passed.

The isolated VM test did not authenticate an Apple account or download music. The affected user has since reported that environment preparation was fixed, then successfully signed in. The later native authentication and `worker_busy` download reports are separate from this startup defect; #134 addresses native request contention. The maintainer authorized merging #131 after this feedback. Before merging, the existing branch was synchronized with current develop, preserving catalog-first tags, Qobuz TLS/proxy handling, native-request queueing and session diagnostics. The combined code is revalidated rather than reusing the old test counts.

## 中文

### 原因与修改

反馈用户的 1.2.2 环境首次下载 apt 索引用了 17 分 41 秒，超过旧版 Lima 启动的 300 秒限制。再次准备时，旧版会删除并替换共享目录。运行中的 VZ/virtiofs 可能仍指向已经删除的目录，于是 Mac 上有 `wrapperd`，客体里却看不到，服务无法安装。

- 保留已有共享根目录及子目录的身份，只逐个替换已经校验的运行文件。拒绝链接、不明文件及类型冲突，保留原内容。
- Lima 启动等待上限改为 20 分钟；安装服务前等待 cloud-init 和当前实例的 Lima 完成标记。只有弃用警告、但初始化已完成时不再误判失败。
- 对比客体文件与主机 SHA256。共享异常时，核验专用 VM 归属且应用初始化尚未完成，再只重启该实例一次，重新校验后继续安装；重启和安装前再次核验归属。不删磁盘、不重置账号、不重启其他实例。
- 区分检查、启动、客体初始化、共享、安装及服务启动错误。导出固定字段的阶段、结果、退出码和粗分类，不导出原始输出、路径、账号或令牌。
- 测试版本为 `1.2.3-test.2`，不调整 Windows 准备流程或 Apple 账号认证。

### 真实隔离虚拟机验证

使用真实 VZ Debian VM，单独生成 Lima 目录、配置和 18135 端口。只私下复制经过校验的运行库，不复制已有账号或 VM。测试配置跳过了与挂载测试无关的 Lima 默认依赖下载，生产配置仍执行正常依赖准备。

1. 首次检查确认客体共享文件与主机一致。
2. 实际执行旧版删除并替换目录的操作，复现主机文件存在、运行中的客体不可见。
3. 使用修改后的准备流程，只重启一次经过归属核验的专用 VM，恢复共享、安装服务，通过真实原生握手，返回 `runtime_ready`。
4. 核对共享根目录身份和客体主目录中的合成账号标记均保留。
5. 核验归属后，只清理本轮测试 VM 及随机测试配置。

回归覆盖子目录身份、损坏文件、不明文件保留、链接拒绝、真实校验脚本、健康共享不重启、最多一次重启、停止前后归属变化、客体初始化超时、取消、子进程清理、外部运行中 VM 和诊断脱敏。另在 macOS 实际创建根目录、子目录及文件符号链接，均被拒绝。

原测试包的本地 **后端 660 + 前端 126 + Electron 78，共 864 项测试**通过，无跳过；前端构建、Electron 编译和 Node 类型检查通过。

隔离 VM 测试未登录 Apple 账号或下载歌曲。反馈用户随后已确认环境准备问题解决，之后也成功登录。后续原生认证和 `worker_busy` 下载反馈与本启动缺陷分开处理，原生请求争用已由 #134 修复。维护者收到反馈后授权合并 #131。合并前在原分支同步最新 develop，保留曲库优先标签、Qobuz TLS/代理、原生请求排队和会话诊断，并重新验证组合后的代码，不沿用旧测试计数。


## Combined integration validation / 组合验证（2026-12-11）

The existing recovery branch was merged with develop `ead66f0`, retaining all newer production behavior. Only appended frontend/Electron test blocks conflicted; both sides were kept. Local combined checks passed **714 backend + 128 frontend + 81 Electron = 923 tests**, no skips; frontend build, Electron compilation and Node typecheck passed. The same real isolated VZ script was rerun against the combined code: old directory replacement reproduced the stale guest share, new preparation recovered to `runtime_ready`, the root inode and synthetic guest account marker survived, and the generated VM/home/profile were removed. Native CI evidence for the final synchronized commit is linked in issue #131.

在原恢复分支合入 develop `ead66f0`，保留后续全部功能。冲突只涉及前端／Electron 文件尾部追加的测试，已同时保留。组合后本地 **后端 714 + 前端 128 + Electron 81，共 923 项**通过，无跳过；前端构建、Electron 编译和 Node 类型检查通过。对组合代码重跑真实隔离 VZ 测试：旧版替换目录再次复现客体共享失效，新准备流程恢复为 `runtime_ready`，共享根目录身份和合成账号标记保留，测试 VM／目录／配置均已清理。最终同步提交的原生 CI 证据见 #131。
