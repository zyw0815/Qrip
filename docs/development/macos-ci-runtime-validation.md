# Mac CI public runtime and installer validation — 2026-12-05

## English

### Changes and artifact

Issue #108 follows the #101 Windows handoff. Code commits `a3e42d3` and
`27a94da` preserve the existing ARM64 native/CA/Android/base pins and Lima checks.
Mac builds now assemble reviewed public inputs automatically instead of requiring
repository runtime URL/SHA variables. The app includes the worker's actual source
patch, historical toolchain and public CA provenance, plus native dependency and
Debian/Mozilla certificate license notices. Apple packages/libraries and used VM
images are not public build inputs.

[CI #44](https://github.com/zyw0815/Qrip/actions/runs/47377448126), source
`27a94daf7108324c559697dc617380d2f1e34fb0`, passed on both platforms:
**368 backend / 48 Electron / 80 frontend, zero skipped**. The actual Mac DMG was
downloaded, checked against GitHub's artifact ZIP digest, mounted read-only and
copied without rebuilding. DMG SHA256:
`24f6020b0767e8d614fffb5eba8c1b67eb62db2af331aa90c1bd58af6de02667`.
Deep/strict ad-hoc signature, version 1.1.0, 91 exact runtime members, native
provenance/license resources, Lima's macOS 13 minimum/entitlements and portable
macOS 11 audio tools passed inspection. Two local runtime assemblies were
byte-identical. This evidence-only documentation does not alter that installer.

### Real Mac verification

On macOS 27.2.1 ARM64, with only system directories in PATH, the CI package's
backend prepared a fresh isolated Lima VM after verifying a local supported APKM.
Without that package it correctly requested the package. A real native handshake
returned `logged_out`, not a simulated ready response. Public-file corruption was
repaired while VM ownership and imported libraries stayed unchanged. Exit, cold
restart, prepare and second exit passed. The anonymous test VM was then deleted
only after ownership verification.

The actual frozen backend downloaded complete Apple Music ALAC and FLAC, plus
Qobuz original FLAC through the shared serial queue. Strict complete-file decoding
passed for all three. AM: 16-bit/44.1 kHz, stereo, 256.733 s; both formats decoded
to PCM SHA256 `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`.
Qobuz: original 24-bit/44.1 kHz, 228.773 s; FLAC CRC/duration passed.

Native desktop clicks verified both provider sessions, English/Chinese,
system/light/dark, dynamic ALAC/FLAC option labels, provider-specific link hints,
Mac environment ready and a further GUI-initiated complete FLAC download. That
file independently decoded to the same AM PCM hash. Quit released the isolated
backend port; reopen recovered both providers without account entry. Original
credentials/settings/UI files stayed unchanged; the final test profile's download
folder, quality, FLAC, language and theme were restored. The actual CI desktop
was left open on the Chinese Apple Music link screen for manual testing.

### Remaining scope and recovery

A separate clean macOS user/host and real macOS 13 were not tested. Fresh login,
2FA and the third-party APKM acquisition website were not repeated this round;
local import, real anonymous bootstrap and saved-session restoration were tested.
The GUI download completed before the pause click, so native pause/resume is not
counted here. The DMG is ad-hoc signed, not notarized. Windows system-level edge
cases still require the Windows host. No release or merge is authorized by these
results; #108 remains open for maintainer confirmation.

Combined forward/reverse patches were verified on an extra copy of all 16 changed
code/input files against `98d7c63`, including original SHA256s. On a clean copy of
the experiment branch, `git revert 27a94da a3e42d3` restores the previous code/build
inputs using new commits, without rewriting history. This does not delete user
accounts, music or runtime data. Sanitized hashes and outcomes:
[JSON evidence](evidence/mac-ci-runtime-20261205.json).

## 中文

### 改动与安装包

#108 接续 #101 的 Windows 交接。代码提交 `a3e42d3`、`27a94da` 保留已有
ARM64 原生程序、CA、Android、基础镜像哈希及 Lima 检查。Mac 构建现在自动
准备经过审查的公开输入，不再依赖缺失的仓库运行包 URL/SHA 变量。应用内包含
worker 的实际源码补丁、历史工具链、公开 CA 来源，以及原生依赖和 Debian/Mozilla
证书的许可证说明。公开构建输入不含 Apple 安装包、提取库或运行过的 VM 磁盘。

[CI #44](https://github.com/zyw0815/Qrip/actions/runs/47377448126) 对应源码
`27a94daf7108324c559697dc617380d2f1e34fb0`，双平台均为 **后端 368 / Electron
48 / 前端 80 通过，无跳过**。实际 Mac DMG 已下载，核对 GitHub 工件 ZIP 摘要，
只读挂载后复制安装，没有本机重编替代。DMG SHA256：
`24f6020b0767e8d614fffb5eba8c1b67eb62db2af331aa90c1bd58af6de02667`。
完整严格临时签名、1.1.0 版本、91 项精确运行资源、源码/许可证、Lima 的 macOS 13
最低版本和权限、macOS 11 目标的可移植音频工具均检查通过。本机两次组装运行包
字节一致。此验收文档不改变已经测试的安装包。

### Mac 真实验证

在 macOS 27.2.1 ARM64 上，PATH 仅保留系统目录，使用 CI 包中的后端校验并导入
本机支持的 APKM，准备全新隔离 Lima VM。缺安装包时正确提示导入；准备后真实
原生握手返回 `logged_out`，不是模拟就绪。人为损坏测试目录内的公开文件后，修复
恢复文件，VM 归属及导入库保留。退出、冷启动、再次准备和退出均通过。匿名测试
VM 已在核对归属后清理。

实际打包后端通过公用串行队列下载完整 AM ALAC、FLAC 和 Qobuz 原始 FLAC，
三份文件严格完整解码通过。AM 为 16-bit/44.1 kHz、双声道、256.733 秒，两种格式
PCM SHA256 均为 `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`。
Qobuz 为原始 24-bit/44.1 kHz、228.773 秒，FLAC CRC/时长校验通过。

原生窗口实际点击检查了两平台会话、中英文、系统/浅色/深色、ALAC/FLAC 选项联动、
平台专属链接提示、Mac 环境就绪，并从界面另下载一份完整 FLAC，独立解码的 PCM
仍一致。退出释放隔离后端端口；重开后两平台恢复，无需输入账号。原账号、设置及
界面配置保持；测试配置中的目录、音质、FLAC、语言和主题已还原。实际 CI 版前端
留在中文 Apple Music 链接页，供维护者手动测试。

### 剩余范围与恢复

尚未使用另一个干净 macOS 用户/主机或真实 macOS 13。本轮不重复新账号/2FA 和
第三方 APKM 网站获取流程；已测试本机导入、真实匿名环境配置和保存会话恢复。
GUI 下载在暂停点击前完成，因此不计入原生暂停/继续覆盖。DMG 为临时签名，未公证。
Windows 系统边界仍需 Windows 主机实测。本结果不执行合并或发版；#108 等维护者确认。

全部 16 个改动代码/输入文件均在额外副本上通过正反补丁恢复检查，对比 `98d7c63`
原始 SHA256。在干净实验分支副本执行 `git revert 27a94da a3e42d3`，即可通过新提交
恢复此前代码/构建输入，不改写历史，也不删除用户账号、音乐或运行数据。脱敏哈希
和结果见 [JSON 证据](evidence/mac-ci-runtime-20261205.json)。
