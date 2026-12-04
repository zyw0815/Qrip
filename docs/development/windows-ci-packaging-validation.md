# Windows 干净 CI 打包与安装验收（#107，关联 #101）

起点 `7124c57`，包含 Mac 临时路径测试修复 `ca90c93`。Windows WSL 与
macOS Lima 实现继续独立；没有放宽生产路径或发行版所有权检查。

## 根因与修复

Windows `extraResources` 引用了未在 CI staging 的运行目录。electron-builder
仅警告缺目录，可能输出缺组件的 NSIS。开发机手工资源不能证明干净 CI 可用。

`fetch-windows-apple-runtime.py` 从两个固定 HTTPS 输入获取公开资源：

- 本仓库固定提交 `b323a05798dd2a1a9d0ca56c4f8f5f889d7b9dfb` 的原生归档，
  SHA256 `4f2d58b7ab1c21d3a938a7a2d112057e8134128c5854a5a557d1cbd434c0d73b`。
- upstream Wrapper `c87379dc611e48d92d7dbd55d70ec337b0b12dab` 的源码归档，
  SHA256 `98475bfa7d2d782a5b0e009057f8c6e91ba32bfb3ac3e398fe5852783ecdf7e9`，
  仅选择已固定的 Android x86_64 系统文件。

来源、大小、校验值在 `scripts/windows-runtime-pins.json`。
`vendor/windows-native/README.md` 和归档内 `BUILD_PROVENANCE.json` 说明历史构建
工具链与 ABI 链接依赖；采用审查后的固定二进制输入，不声称 CI 已从纯公开
源码重新构建三个可执行文件。其 SHA256 与此前真实链路验证一致。
Windows CA 改为固定 Ubuntu 24.04.5 原始 WSL 镜像的证书包，需用新产物重验网络链路。
Mac CA 和 Lima 保持原行为。

完整运行资源为 91 个公开文件，另加精确 manifest。下载、解包、staging、
beforePack、afterPack 及最终 NSIS 内嵌 7z 验证均失败即停止。校验包含完整文件
集合、每文件哈希、ELF64 x86_64、后端 PE x64，以及许可证和来源记录。
额外文件、空目录、链接、错误清单、私有包、会话、虚拟磁盘和音乐均不允许进入
运行资源；最终安装布局再次检查。失败不会替换先前有效 stage。

CI 从 checkout 下载输入，没有开发机路径或运行资源缓存依赖。保留原 Mac
构建检查，增加两平台前端测试。实验分支 push 可触发验证，不创建标签或 Release。
同一 checkout 同时产生正式身份和独立实验身份的 NSIS，均禁用安装完成后自动启动。

## 验收状态

本节将随实际 CI 和新产物安装验收更新。此前手工资源实验包不计入本轮通过。
真实账号、APKM、提取库、磁盘及音乐仅留在 Git 外的隔离验证目录。

已完成本机自动化：后端 335 项（332 通过、3 项平台条件跳过），前端 80 项
通过；Electron 48 项（47 通过，1 项普通用户无符号链接权限的条件跳过）。
新增 Windows 资源失败测试覆盖缺失、坏哈希、错误架构、额外私有文件、
清单错误、下载清理以及安装包路径攻击。

CI #34（`64bf16f`）Windows 已在干净 runner 上通过下载、staging、后端构建
和 335 项后端测试，随后原 Electron 测试入口的 shell 通配符在 Node 20 /
Windows 上未展开而失败。现改为脚本枚举完整测试集合，不跳过测试。
Mac 的后端、Electron、前端测试通过，但既有资源 staging 因仓库变量
`APPLE_RUNTIME_BUNDLE_URL` / `APPLE_RUNTIME_BUNDLE_SHA256` 为空失败。
此检查继续保留，需 Mac 维护者提供审查后的固定公开输入；未把失败忽略为绿灯。

CI #35（`be7db46`）Windows 的 335 / 48 / 80 项测试全部通过、两个 NSIS
均生成并完成 Wrapper 资源审计。工件 ZIP SHA256 为
`b8dc7418d972f15c467bcdbeed4298961eb19b2d9915bfd69e6aac8f4ec83409`。
但本机提取新工件后发现 FFmpeg/FFprobe 实为 Chocolatey ShimGen 启动代理：
各 392704 字节、PE x86，独立运行找不到 Chocolatey 目标。因此该包判为失败，
没有安装或替换现有应用，不能记作真实验收通过。补全后的最终包审计也已实测
拒绝此已知坏工件。

音频工具改从发布者固定的 FFmpeg 9.1 essentials x64 静态归档获取，详见
`scripts/windows-audio-pins.json`。归档 SHA256
`b9bbbb3acece000cbeec994f856649354e52c773807841e78908374b24d658fd`
与 Gyan 发布者校验及 GitHub 发布资产校验一致。保留原始 GPLv3 LICENSE、
README（构建配置、来源）以及 Qrip 来源说明。Windows 后端构建、afterPack、
最终 NSIS 均强制验证五个文件的清单、哈希、PE x64，并在临时工作目录和仅含
Windows System32 的 PATH 下实际运行两个工具。Mac 音频构建与许可证行为保留。

本机首次下载该公开 ZIP 出现截断，校验拒绝；从发布者固定版本镜像重试并
断点续传后，整包长度与固定 SHA256 均通过，才用于文件审查与本机 staging。
没有改变期望校验值或关闭 TLS。此为开发输入获取记录，不算产品网络失败场景通过。
使用固定 FFmpeg/FFprobe 再运行本机完整后端回归：341 项，338 通过、3 项条件跳过。
五文件来源校验及受限 PATH 的真实启动检查通过；新增音频代理回归未放宽 Mac 检查。
干净 Windows checkout 还复现了执行临时目录内 EXE 后立即迁移目录的
`WinError 5`；现在在原子迁移前验证哈希/架构，迁移后再执行启动检查。
专门回归确保迁移前不运行该目录内程序，避免 Windows 可执行映像句柄影响重命名。

CI #36（`da3dc02`）已产出具备真实独立音频工具的 NSIS，但复核完整日志发现
后端有 57 项夹具因 `PATH` 不含 FFmpeg 被条件跳过（342 项中的 285 项实际运行）。
该覆盖缺口不计作完成验收，没有安装该工件。补充 CI 专用 `GITHUB_PATH`，并在
测试前断言 `shutil.which` 必须解析到固定工具，防止缺工具时以跳过掩盖失败。

待实测：干净 CI 产物、NSIS 安装与重装、停止且回写稳定后的磁盘对照、
保存会话恢复、两份空白配置的首次获取/导入、新发行版握手、完整 ALAC/FLAC
严格解码及同规格 PCM 比较。正式配置安装需隔离 Windows 用户或虚拟机；
当前用户的旧生产 Qrip 配置不得用于此项测试。
