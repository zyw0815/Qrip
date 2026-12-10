# Windows 10 Apple Music support and test history (#123)

## English

**Release status:** Included in Qrip **1.2.3**. Use the normal Qrip installer for new installations; the separately named Experiment packages below describe historical testing. The internal compatibility label remains in diagnostics and is not shown as an extra UI warning.

- Test history: **1.2.2-win10.1** → **win10.2** → **win10.3**. The maintainer approved integration into `develop` on 2026-12-09 after the recipient recovered the existing environment and downloaded a song. This is not a new formal release.
- Target: **Windows 10 desktop version 2004 or later, x64, build 19041+**, with hardware virtualization enabled. Existing Windows 11 x64 support stays enabled. Older builds, Windows Server (below the existing Win11 build threshold), x86 and ARM64 remain outside this Win10 experiment; 22H2 is recommended, not required.
- For the archived test packages, use the isolated **Qrip Windows Experiment** installer. It has a separate application/data identity from production Qrip. It does not copy production credentials, settings or saved sessions; sign in separately. Windows prerequisites such as WSL are shared system components, so save work in other WSL applications before allowing a repair.
- Follow the GUI: prepare prerequisites, approve UAC if requested, restart only at the user's chosen time, open the fixed Apple installer page in the system browser, manually download/import the compatible build, then continue preparation and sign in. No terminal, Python, Node or Docker setup is needed.
- A fixed `windows_support=win10_experimental` label appears in the runtime response and safe diagnostic export; the interface does not show an extra experimental-support notice. It is not a readiness flag: virtualization, WSL version/control commands, ownership checks and native handshake remain required. WSL installation/repair inputs remain pinned to verified 3.0.5.
- Test one officially playable track: original ALAC, FLAC conversion, AAC, then quit/reopen and check session recovery. Record actual output properties; screenshots alone do not prove strict decoding or PCM equality.
- Feedback: Windows version/build, test version, final screen after preparation stops, safe runtime/login diagnostic JSON, and copied per-track safe error reports for download failures. Never send credentials, verification codes, cookies, Apple installers, extracted libraries or virtual disks.
- The recipient's win10.3 diagnostic reports Windows build 19045, WSL 2.6.3.0, restored ownership, matching registration/marker and runtime ready; the maintainer then reported a successful song download. Other Windows versions/editions, strict audio decoding and quit/reopen behavior were not part of that confirmation. Native CI uses Windows Server, not a Win10 desktop.
- Windows 10 stays experimental after integration. Windows 10 and 11 use the same recovery and sign-in code without an extra experimental-support notice; the compatibility label remains in diagnostics. Recovery is restricted to the current application profile's own expected distribution/path; it does not adopt the separate experiment profile. No tag or formal release is created by this integration.

The floor follows [Microsoft WSL installation requirements](https://learn.microsoft.com/windows/wsl/install) and the fixed [WSL 3.0.5 package manifest](https://github.com/microsoft/WSL/blob/3.0.5/msixinstaller/AppxManifest.in), which declares `MinVersion=10.0.19041.0`. This admits 2004, 20H2, 21H1, 21H2/LTSC 2021 and 22H2 when the actual WSL prerequisites pass; it does not establish real-machine acceptance for every edition or patch level. Older builds are not covered even where historical inbox WSL2 exists.

## 中文

**发布状态：** 已纳入 Qrip **1.2.3**。新安装请使用正常的 Qrip 安装包；下文独立 Experiment 安装包属于历史测试记录。诊断保留内部兼容性标识，界面不额外显示实验提示。

- 测试历史：**1.2.2-win10.1** → **win10.2** → **win10.3**。2026-12-09，反馈用户找回原环境并下载歌曲后，维护者批准合入 `develop`；本次不是新的正式发布。
- 实验范围：**Windows 10 桌面版 2004 及以上版本，x64、build 19041+**，电脑开启硬件虚拟化。Windows 11 x64 继续支持；低于此门槛的系统、旧 build 的 Windows Server、32 位和 ARM64 暂不在本轮范围。22H2 是推荐版本，不是唯一允许的版本。
- 使用归档测试包时，安装独立的 **Qrip Windows Experiment**。应用身份和数据目录与正式 Qrip 分开，不复制正式版账号、设置或会话，需要单独登录。WSL 等 Windows 前置组件由系统共享，授权修复前先保存其他 WSL 程序的工作。
- 全程按界面操作：准备系统组件，按提示确认 UAC，用户自行选择重启时间；用系统浏览器打开固定 Apple 安装包页面，手动下载并导入兼容版本，再继续准备和登录。无需终端、Python、Node 或 Docker。
- 运行状态和脱敏诊断保留固定的 `windows_support=win10_experimental` 标识，界面不再额外显示实验支持提示。兼容性标识不会跳过就绪检查：仍需通过虚拟化、WSL 版本／管理命令、归属验证和原生握手。WSL 安装／修复继续使用已校验的固定 3.0.5。
- 选一首官方应用能完整播放的歌曲，依次测原始 ALAC、转 FLAC、AAC，再退出重开检查会话恢复。记录实际文件规格；仅有成功截图不算严格解码或 PCM 一致验证。
- 反馈 Windows 版本／build、测试版版本、准备结束后的完整页面、脱敏运行／登录 JSON；下载失败时另外复制失败曲目的脱敏错误报告。不要发送密码、验证码、Cookie、Apple 安装包、提取库或虚拟磁盘。
- 用户的 win10.3 诊断显示 Windows build 19045、WSL 2.6.3.0，归属登记 restored、注册与内部标记 matched、运行环境 ready；随后维护者反馈用户已下载歌曲。此次确认未覆盖其他 Windows 版本／版本类型、严格音频解码或退出重开恢复。原生 CI 使用 Windows Server，不是 Win10 桌面实机。
- 合入后 Win10 仍为实验支持；Win10、Win11 共用同一套找回和登录逻辑，界面不额外显示实验支持提示；兼容性标识留在诊断中。找回仅定位当前应用自身的数据目录／专用发行版，不接管独立实验版的环境。本次合并不打 tag、不发布正式版。

最低门槛依据[微软 WSL 安装说明](https://learn.microsoft.com/windows/wsl/install)和固定的 [WSL 3.0.5 包清单](https://github.com/microsoft/WSL/blob/3.0.5/msixinstaller/AppxManifest.in)，后者声明 `MinVersion=10.0.19041.0`。2004、20H2、21H1、21H2／LTSC 2021、22H2 均可在满足实际 WSL 前置条件时尝试；这不是所有系统版本和补丁级别的实机验收结果。更旧系统即使具有历史 inbox WSL2，也不在当前固定现代 WSL 运行链路的实验范围。

## Shared Windows environment recovery / Windows 共用环境找回

When cleanup removes only the local ownership record, the explicit recovery action checks registration, VHDX identity, the original guest marker, isolation/service settings and pinned components. A separate confirmation rechecks the same candidate and exclusively publishes the local record before starting the old service. It never reimports a disk, reinstalls guest components or clears an account. Missing/unverifiable/changed data stop recovery. This is shared by supported Windows 10 x64 and Windows 11 x64, not gated to Win10.

清理工具只删了本机归属登记、原环境仍在时，可主动检查注册路径、VHDX 身份、原客体标记、隔离／服务配置与固定组件。单独勾选确认后，重新核验同一个环境，独占写回本机记录，再启动原服务；不会重新导入磁盘、重装客体组件或清空账号。数据缺失、无法核验或中途改变时会停止。此功能由受支持的 Win10 x64 与 Win11 x64 共用，不限 Win10。
