# Windows 10 Apple Music experiment (#123)

## English

- Test version: **1.2.2-win10.1**, based on `develop` after v1.2.1.
- Target: **Windows 10 desktop version 2004 or later, x64, build 19041+**, with hardware virtualization enabled. Existing Windows 11 x64 support stays enabled. Older builds, Windows Server (below the existing Win11 build threshold), x86 and ARM64 remain outside this Win10 experiment; 22H2 is recommended, not required.
- Use only the isolated **Qrip Windows Experiment** installer. It has a separate application/data identity from production Qrip. It does not copy production credentials, settings or saved sessions; sign in separately. Windows prerequisites such as WSL are shared system components, so save work in other WSL applications before allowing a repair.
- Follow the GUI: prepare prerequisites, approve UAC if requested, restart only at the user's chosen time, open the fixed Apple installer page in the system browser, manually download/import the compatible build, then continue preparation and sign in. No terminal, Python, Node or Docker setup is needed.
- A fixed `windows_support=win10_experimental` label appears in the runtime response, bilingual preparation notice and safe diagnostic export. It is not a readiness flag: virtualization, WSL version/control commands, ownership checks and native handshake remain required. WSL installation/repair inputs remain pinned to verified 3.0.5.
- Test one officially playable track: original ALAC, FLAC conversion, AAC, then quit/reopen and check session recovery. Record actual output properties; screenshots alone do not prove strict decoding or PCM equality.
- Feedback: Windows version/build, test version, final screen after preparation stops, safe runtime/login diagnostic JSON, and copied per-track safe error reports for download failures. Never send credentials, verification codes, cookies, Apple installers, extracted libraries or virtual disks.
- Testing is pending on the recipient's Win10 machine. Native CI runs on a Windows Server host; controlled Win10 API responses validate the policy, not a successful real Win10 installation/login/download.
- Keep #123 and the branch open until maintainer acceptance. Do not merge, tag or publish this experiment as a stable release.

The floor follows [Microsoft WSL installation requirements](https://learn.microsoft.com/windows/wsl/install) and the fixed [WSL 3.0.5 package manifest](https://github.com/microsoft/WSL/blob/3.0.5/msixinstaller/AppxManifest.in), which declares `MinVersion=10.0.19041.0`. This admits 2004, 20H2, 21H1, 21H2/LTSC 2021 and 22H2 when the actual WSL prerequisites pass; it does not establish real-machine acceptance for every edition or patch level. Older builds are not covered even where historical inbox WSL2 exists.

## 中文

- 测试版本：**1.2.2-win10.1**，从 v1.2.1 发布后的 `develop` 创建。
- 实验范围：**Windows 10 桌面版 2004 及以上版本，x64、build 19041+**，电脑开启硬件虚拟化。Windows 11 x64 继续支持；低于此门槛的系统、旧 build 的 Windows Server、32 位和 ARM64 暂不在本轮范围。22H2 是推荐版本，不是唯一允许的版本。
- 仅安装独立的 **Qrip Windows Experiment** 测试包。应用身份和数据目录与正式 Qrip 分开，不复制正式版账号、设置或会话，需要单独登录。WSL 等 Windows 前置组件由系统共享，授权修复前先保存其他 WSL 程序的工作。
- 全程按界面操作：准备系统组件，按提示确认 UAC，用户自行选择重启时间；用系统浏览器打开固定 Apple 安装包页面，手动下载并导入兼容版本，再继续准备和登录。无需终端、Python、Node 或 Docker。
- 运行状态、双语准备提示和脱敏诊断带有固定的 `windows_support=win10_experimental` 标识。实验标识不会跳过就绪检查：仍需通过虚拟化、WSL 版本／管理命令、归属验证和原生握手。WSL 安装／修复继续使用已校验的固定 3.0.5。
- 选一首官方应用能完整播放的歌曲，依次测原始 ALAC、转 FLAC、AAC，再退出重开检查会话恢复。记录实际文件规格；仅有成功截图不算严格解码或 PCM 一致验证。
- 反馈 Windows 版本／build、测试版版本、准备结束后的完整页面、脱敏运行／登录 JSON；下载失败时另外复制失败曲目的脱敏错误报告。不要发送密码、验证码、Cookie、Apple 安装包、提取库或虚拟磁盘。
- 真正的 Win10 安装、登录和下载等待收包用户测试。原生 CI 使用 Windows Server；受控 Win10 系统响应只能验证判断逻辑，不能写成 Win10 实机通过。
- 维护者验收前，#123 和分支继续保留，不合并、不打 tag、不正式发布。

最低门槛依据[微软 WSL 安装说明](https://learn.microsoft.com/windows/wsl/install)和固定的 [WSL 3.0.5 包清单](https://github.com/microsoft/WSL/blob/3.0.5/msixinstaller/AppxManifest.in)，后者声明 `MinVersion=10.0.19041.0`。2004、20H2、21H1、21H2／LTSC 2021、22H2 均可在满足实际 WSL 前置条件时尝试；这不是所有系统版本和补丁级别的实机验收结果。更旧系统即使具有历史 inbox WSL2，也不在当前固定现代 WSL 运行链路的实验范围。
