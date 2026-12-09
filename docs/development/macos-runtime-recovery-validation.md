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

Local checks passed: **660 backend + 126 frontend + 78 Electron = 864 tests**, zero skipped; frontend build, Electron compilation and Node typecheck passed.

The test does not authenticate an Apple account or download music. The affected user's macOS 27.0.1 machine must confirm recovery with the test package. Keep issue #131 and the branch open until that feedback.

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

本地 **后端 660 + 前端 126 + Electron 78，共 864 项测试**通过，无跳过；前端构建、Electron 编译和 Node 类型检查通过。

本轮不登录 Apple 账号或下载歌曲。反馈用户需要用测试包在原来的 macOS 27.0.1 机器确认恢复；#131 与分支保留，等反馈再决定合并。
