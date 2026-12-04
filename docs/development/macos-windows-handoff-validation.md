# Mac regression after the Windows handoff / Windows 交接后的 Mac 回归

Issues: #101, #106. Windows baseline: `1e3f910`. Fixture fix: `ca90c93`.

## English

### Fix and automated verification

The WSL ownership fixture now resolves its own temporary directory before invoking the strict runtime path guard. macOS aliases `/var` to `/private/var`; the unresolved fixture caused 10 setup errors. The production ownership and anti-symlink checks were not weakened.

Using the normal macOS temporary directory, without a TMPDIR workaround: backend 326/326, frontend 80/80 and Electron 43/43 passed, with no skips. TypeScript/Vite and the native PyInstaller backend build passed. A reverse patch was applied to an extra copy and reproduced the original file SHA256.

### Real packaged Mac verification

A separate ad-hoc-signed Apple Silicon validation app used isolated profiles, a private download directory and a restricted system PATH. Its backend matches the newly built binary; the previous package's Lima resources remain byte-identical. This is a local test app, not a notarized release.

The frozen backend downloaded the complete Apple Music CN song `535791118` as FLAC and original ALAC, plus Qobuz track `246029015` through the shared serial queue. All three files passed full bundled-tool decoding; FLAC CRC/duration checks passed. Apple ALAC/FLAC were 16-bit/44.1 kHz and decoded to the same PCM SHA256, `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`. Qobuz remained original 24-bit/44.1 kHz.

Native desktop checks covered both signed-in providers, the existing Mac environment showing ready without Windows UAC/restart controls, both languages, system/light/dark themes and ALAC/FLAC label changes. A separate GUI-initiated Apple FLAC download completed and passed independent full decoding/PCM verification. Quitting released the isolated backend port; explicit relaunch recovered both providers without account entry. The original account/settings/UI files remained byte-identical, the original Wrapper process remained running and authenticated, and tested preferences were restored in the isolated profile.

### Remaining scope

This round reused the already-authenticated Lima environment. Fresh password/2FA, new Lima provisioning and a VM cold restart were not repeated. The UI download finished before the pause action could be exercised, so this round does not claim native pause/resume/cancel coverage; automated coverage passed.

Windows CI still needs a verified public-runtime input, staging and fail-closed pre/post-package checks. Its existing build command can omit the new runtime resources because electron-builder treats a missing extraResources source as a warning. Local Windows installer success does not establish clean CI build correctness. Windows reboot continuation/UAC refusal boundaries remain live tests for the Windows host.

Detailed sanitized results: [JSON evidence](evidence/mac-windows-handoff-20261204.json). Private local logs, account copies, music and application bundles are not included in the repository. No merge, tag or release was performed; #106 remains open for maintainer confirmation.

## 中文

### 修复与自动化验证

WSL 所有权测试现在先解析自己创建的临时目录，再调用严格的运行时路径校验。macOS 的 `/var` 实际指向 `/private/var`，原 fixture 未解析路径导致 10 项在初始化时报错。本次没有放宽生产代码的所有权或符号链接防护。

使用 Mac 默认临时目录，没有通过修改 TMPDIR 绕过：后端 326/326、前端 80/80、Electron 43/43 全部通过，无跳过。TypeScript/Vite 与本机 PyInstaller 后端构建通过。反向补丁已在额外副本上验证，恢复后的 SHA256 与原文件一致。

### Mac 安装布局实测

使用独立临时签名的 Apple 芯片验证应用，账号配置、下载目录和端口与现用版本隔离，PATH 仅包含系统目录。包内后端与新构建一致，Lima 资源与前一包逐字节一致；这是本地验证应用，不是已公证的正式发行版。

独立后端通过公共串行队列真实下载完整 Apple Music CN 曲目 `535791118` 的 FLAC、原始 ALAC，以及 Qobuz 曲目 `246029015`。三份文件均通过包内工具完整解码，FLAC 的 CRC/时长校验通过。Apple ALAC/FLAC 均为 16-bit/44.1 kHz，解码 PCM SHA256 同为 `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`；Qobuz 为原始 24-bit/44.1 kHz。

真实桌面验证了两平台已登录、Mac 既有环境就绪且不显示 Windows 提权/重启按钮、中英文、系统/浅色/深色主题，以及 ALAC/FLAC 标签切换。另经界面发起一次 Apple FLAC 下载并独立完整解码、比对 PCM。退出后隔离后端端口释放，显式重新打开后两平台自动恢复，无需输入账号。原账号/设置/界面配置文件逐字节保持，原 Wrapper 进程和认证状态保留；隔离配置内的测试偏好已恢复。

### 剩余范围

本轮复用已登录的 Lima 环境，未重新执行新密码/2FA、新 Lima 配置或虚拟机冷启动。界面下载在尝试暂停前已经完成，因此本轮不声称原生界面的暂停/继续/取消实测覆盖；对应自动化通过。

Windows CI 仍需补齐公开运行资源输入、staging，以及打包前后缺资源即失败的检查。现有打包命令可能省略新资源，因为 electron-builder 对缺少的 extraResources 源只警告；本地安装包成功不能替代干净 CI 构建验证。Windows 重启续接/UAC 拒绝等系统边界仍需在 Windows 主机实测。

脱敏结果见 [JSON 证据](evidence/mac-windows-handoff-20261204.json)。私有日志、账号副本、音乐和应用包不进入仓库。本次不合并、打标签或发版，#106 保持打开等待维护者确认。
