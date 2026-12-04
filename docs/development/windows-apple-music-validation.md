# Windows Apple Music 实际验证记录

关联中文 issue：[#101](https://github.com/zyw0815/Qrip/issues/101)。
起点：`yiwei-zhang/apple-music-lossless-backend` / `2df3573`。
Windows WSL 与 macOS Lima 分开实现。以下区分实现、自动化、原生实测和待维护者操作的项目。

## 2026-12-03：系统前置条件

- Windows 11 Pro x64，10.0.26300.10075；Intel i7-12800HX，约 32 GB RAM。
- Hypervisor 已运行，VirtualMachinePlatform 已启用。
- 初始 WSL 2.5.10.0 安装记录和文件存在，但 WSLService 缺失；查询返回
  `Wsl/ERROR_SERVICE_DOES_NOT_EXIST`，当前用户没有发行版。
- 经维护者明确授权，通过 UAC 修复原版本；全程使用 `/norestart`。
- 微软官方 MSI：`wsl.2.5.10.0.x64.msi`，签名有效，发布者 Microsoft Corporation。
  官方来源：https://github.com/microsoft/WSL/releases/tag/2.5.10
- SHA256：`1b3e238f39afab2040907c616df101d63181579d68b3260d5147fb3985b37872`。
- 首次修复返回 1603；安装日志定位为 1706，原安装源失效。
- 将相同校验值的 MSI 按原文件名置于固定本地缓存，再重新缓存并修复：返回 0，
  WSLService 恢复并运行；未要求重启，也未重启。
- 随后真实 `wsl --status`、`wsl --version` 成功，内核组件版本 6.6.87.2-1。
  这尚不证明 Linux 客体和 Wrapper 已启动。
- 修复前后默认发行版、全局 `.wslconfig` 状态一致；未注销、重置任何发行版。
- 开发环境和运行数据放在仓库外的独立验证目录。未使用生产 Qrip 配置。

## 当前验收状态

- [x] 本机 WSL 服务缺失已定位并修复，无需重启。
- [x] 带主客体所有权标记的专用 WSL2 客体真实启动。
- [x] 固定来源和校验值的 x86_64 组件构建与原生握手。
- [x] 维护者本机界面登录、2FA、退出重启后的会话恢复。
- [x] 真实完整歌曲 ALAC / FLAC 解码、规格、时长与 PCM 对照。
- [x] 图形准备/修复流程、本地安装包及安装版自动准备通过。
- [x] 安装版新账号登录与真实 ALAC / FLAC 完整下载、PCM 对照。
- [x] 安装版退出、原生服务停止、再次启动后自动恢复会话。
- [x] 安装版修复后自动恢复会话，使用恢复后的会话重新完整下载。

首选曲目：Apple Music CN `535791118`（《反方向的钟》）。
账号、密码、验证码不进入记录；会话、Apple 安装包与提取库不进入 Git 或公开工件。
不得把模拟测试、HTTP 存活或容器标签视为原生链路成功。

## 专用客体与开发界面实测

- 官方 Ubuntu 24.04.5 x64 WSL 镜像完整 SHA256 校验通过，来源与校验值见
  `scripts/windows-runtime-pins.json`。某个 Debian 候选下载返回 HTML，已拒绝导入。
- 导入 `Qrip-Apple-Validation-x64`，真实输出 `x86_64`、
  `6.6.87.2-microsoft-standard-WSL2`；主机记录、WSL 注册路径与客体标记核对通过。
- 仅在该客体内配置 systemd、独立 qrip 用户，关闭 Windows 盘自动挂载与互操作。
  仅终止并重启该实例，未调用全局 `wsl --shutdown` 或切换默认发行版命令。
  本机最初没有发行版，首个发行版的默认项由 WSL 自行产生。
- 真实客体 PID 1 为 systemd，`unshare --mount --pid --fork /bin/true` 成功。
- Rust 1.91.1、NDK r23b 及固定 Wrapper 源码已在专用客体准备。
- 原 Windows 开发界面被向失效控制台管道写日志的 EPIPE 对话框阻塞。
  应用日志转发和 Node 自身 warning 两条路径均已补充回归；修复后实际启动、
  后端连接、中文切换与 Apple 环境入口点击成功。
- 起点源码对 Windows 返回 unsupported；本次新增独立 Windows 编排和平台工厂，
  不是仅放开原 Lima 实现的平台判断。
- 固定安装包获取窗口经过维护者在本机完成来源网站验证和下载，Qrip 已验证并导入
  build 1109 的 18 个 x86_64 库。库内容仅在仓库外的私有运行目录。

## x86_64 原生握手实测

- 固定 Wrapper 提交的 `worker-launch`、`apple-music-worker`、`wrapperd` 均已在
  专用客体构建；二进制 SHA256 见 `scripts/windows-runtime-pins.json`。
- Rust 网络直连遇到 TLS 传输失败，未关闭证书校验；使用官方 crates 下载入口，
  逐个验证 Cargo.lock 中 56 个包的校验值后离线构建成功。
- 102 个运行文件经过固定 profile 校验后组装，Wrapper 以专用非 root 用户运行，
  仅 launcher 具有 namespace/chroot 所需 capability；服务输出关闭以避免原生诊断
  意外进入账户验证日志。未安装 Docker。
- Windows 本机回环 `/info`：200，Wrapper 协议校验成功，架构 `x86_64`、profile
  `apple-music-1109-x86_64`；`/session`：200、`logged_out`、operations 为 0。
  这是实际原生 Apple worker 响应，尚不代表账号登录或下载成功。
- WSL 的 systemd 服务不会单独保持实例驻留。实际验证加入仅绑定专用发行版的
  驻留进程后，Windows localhost 转发正常；未修改全局 WSL 网络配置。
  产品实现必须接管驻留进程和启动就绪等待，不能仅检查 systemd active。
- 开发界面已通过原生握手显示环境就绪；维护者可在本机填写账号与验证码。
  账号输入期间暂停桌面截图和界面树读取，只观察脱敏会话状态。
- 第一次真实登录已触发 Apple 设备验证，但暴露共享界面缺陷：原生 worker 等待 2FA
  时 `/session` 返回 503 `worker_busy`，状态轮询将 Windows 标为 unsupported，
  连同已生成的验证码输入区一起隐藏。此时 `/session/challenge` 实际返回 202。
- 已修复：登录/验证期间暂停界面环境轮询；只有曾完成原生握手的运行实例可以
  保持明确 busy 响应前的就绪状态；原生错误和断连仍使检测失败。待验证表单不再
  依赖瞬时环境检测，新只读接口支持界面重启后恢复待验证请求，不返回账号或会话。
- 已构建并实际重启隔离 Qrip；原生待验证请求仍保持 202，等待维护者在本机验证。

## 自动化结果（与真实 Apple 验收分开）

- Windows 后端完整测试：326 项，323 项通过、3 项因本机缺少创建符号链接权限跳过，
  无失败或错误。路径比较采用平台原生语义，归档路径统一为 POSIX 分隔符；
  POSIX mode 检查在 Mac/Linux 保留，Windows 不将 mode 位当成 ACL 证明。
- 固定 SHA256 的 Wrapper 许可证在 Windows checkout 中受到 CRLF 转换影响，
  已通过针对该文件的 `.gitattributes` 固定 LF；原完整性校验保持不变。
- 独立 Windows WSL 模块：10 项通过，覆盖校验失败、所有权不符、同名外来实例、
  注册路径变化、仅终止专用实例、输出编码、秘密环境变量隔离、专用驻留进程的
  stdin 管道生命周期。驻留进程不接受账号数据，应用退出即关闭该管道。
  该 API 也在真实专用客体执行：qrip 用户的 cat 驻留进程启动成功，关闭 stdin 后
  返回 0；未重启正在等待验证的原生服务。
- 前端：80 项通过，包含真实生产组件的验证请求恢复、过期后重新登录、暂停轮询、
  Windows 授权和重启步骤不自动执行、能力检测前后禁用获取等回归。
- Windows 系统、编排、打包边界专项：30 项通过，使用隔离模拟与文件夹 fixture，
  不实际修改系统或启动 UAC。共享 Apple 集成专项：32 项通过。
- 桌面：42 项通过、1 项跳过。包含 Windows 失效控制台管道回归、隐藏后端控制台、
  Mac 原有控制台日志和启动选项回归、真实本地 HTTP 子进程恢复。
- 跳过原因：普通 Windows 用户没有创建文件符号链接的权限。完整大小损坏文件校验
  单独执行并通过；不把 Windows POSIX mode 位当成 NTFS ACL 的验证结果。
- 自动化用的合成音频仅用于回归；以下独立记录是真实 Apple 链路。

## 真实账号与完整歌曲验收（2026-12-04）

- 维护者在本机完成账号、密码和 2FA 输入，原生 `/session` 返回 authenticated。
- 退出隔离 Qrip、重启原生 Wrapper 进程后，原生初始状态为 logged_out；重新打开
  Qrip 后通过保存的会话恢复为 authenticated，界面自动回到 Apple Music 搜索页，
  未再次输入密码或验证码。代理未读取或导出 `/session/credentials` 响应；
  会话仅由应用在本机内部使用。
- 通过真实 Windows 桌面界面解析 CN 曲目 `535791118`，并两次加入共享下载队列：
  首次保留 ALAC/M4A，第二次启用 FLAC。质量上限保持原始最高规格，没有升采样。
- ALAC：29,313,974 字节；FLAC：29,053,539 字节。
- 两份文件实际音频均为 16-bit、44,100 Hz、双声道、256.733333 秒。
- 两份文件均通过 FFmpeg `-xerror -err_detect explode` 完整解码，退出码 0。
- 逐字节统计完整解码输出：两份文件均为 11,321,940 个采样帧、90,575,520 字节
  `pcm_s32le`，实际解码时长 256.733333333 秒；内嵌歌曲 ID 也与 `535791118` 一致。
- 解码为同一 `pcm_s32le` 格式后的 SHA256 均为
  `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`。
  没有 AAC、预览或合成样本作为成功证据；完整音乐文件仅留在仓库外的验证目录。
- 系统、后端、Electron、下载目录均隔离；生产用户设置未被测试配置替换。
- 第一阶段完成时进入第二阶段；上述验收不替代下列安装版、系统前置变更、
  重启续接和拒绝 UAC 等情景的独立验证。

## Windows 产品实现与第二份专用环境实测

- `apple_runtime_windows_app.py` 独立编排 WSL，未继承 Mac Lima 类；共享部分仅为
  固定 profile、安装包校验和只读原生协议检查。Mac 仍选择原 `AppleRuntime`。
- 支持 Windows 11 x64 检测、虚拟化与服务检查、固定微软 WSL MSI 的 SHA256 和
  Authenticode 双校验。需要系统配置时由用户点击授权按钮并确认 UAC，仅启用
  VirtualMachinePlatform、安装或修复固定 WSL；固定代码不改默认发行版、全局
  `.wslconfig` 或启动项，也不会自动重启。
- 保存准备意图和系统配置结果；需要重启时显示说明，由用户选择时间，重新打开
  Qrip 后续接。系统安装正在进行时不会强行终止；拒绝 UAC 后可重试。
- 专用发行版有主客体所有权标记、固定镜像校验、独立系统服务和非 root 用户。
  只有受限 launcher 具有 namespace/chroot 所需 capability；关闭 Windows 盘挂载
  和互操作，仅绑定本机回环。日常运行不要求 Windows 管理员权限。
- 自动获取固定镜像，校验公开原生组件和用户导入的 Apple 组件，组装并启动。
  保存的 Apple 会话目录不被运行文件修复覆盖；取消、网络错误、重试和只读握手
  失败均有状态。明确拒绝同名外来实例或不匹配的所有权标记。
- 前端按能力隐藏安装包入口；Electron 打开来源窗口前再次向后端检查能力。
  Mac/Windows 的状态、步骤和错误同步提供中英文。
- 第二个全新配置已通过代码实测走完整准备：固定镜像缓存校验、导入、配置、
  启动、原生握手全部成功。此前默认发行版保持不变，原验证环境的 authenticated
  会话仍可用。此项是 Windows 实机编排验证，不能当成安装器界面验证。
- 镜像自带运行所需 Python、setcap 和基础库；用户无需另装 Windows Python、
  Node 或 Docker。独立 PyInstaller 后端已在移除外部工具 PATH 后成功运行，
  `/health` 200；没有配置原生环境时保持 stopped，未将 HTTP 存活当成就绪。
- 公开运行文件共 90 个、约 60 MB，固定文件清单和哈希。打包阶段严格排除额外
  文件，安装包不包含 Apple 包、提取库、会话、虚拟磁盘或测试下载。
- 安装版私有目录 NTFS ACL 已真实核对：继承已关闭，仅当前用户、SYSTEM、
  Administrators 三个主体获准访问。此项与跳过的 POSIX mode 检查分开记录。

## 本地安装器及界面测试

- 本机存在原 Qrip 1.0.0。实验包使用独立 appId 和 `qrip-windows-experiment`
  元数据，默认配置目录、后端和 Wrapper 端口独立；Mac 与正常构建默认值不变。
- 实际发现：NSIS 通过 Explorer 自动启动时没有继承测试环境变量。首个中间包
  打开原配置主界面后已停止，没有在该实例操作设置或发起下载。随后补上实验
  元数据的独立默认配置和端口，并通过不带隔离参数的真实启动及回归测试。
- 维护者本地构建遇到 winCodeSign 包中的 Darwin 符号链接权限问题；未启用系统
  开发者模式或提权构建。本地实验构建关闭签名/PE 资源编辑，安装器为未签名
  测试工件，系统组件的微软签名校验仍保留。未创建 tag、合并或发布 release。
- 实际 NSIS 安装、安装后启动、中文切换、Windows 能力检测、点击首次准备、
  缺少 Apple 包时的提示、获取入口和来源窗口均已验证。
- 新获取窗口触发 Windows 防火墙授权；代理不代操作安全授权窗口，建议维护者
  选择“取消”，不需要开放入站网络。随后取消本轮重复获取，复用先前已由真实
  安装包导入并验证的 18 个 Apple 组件。复用过程只复制固定 allowlist，重新校验
  全部库哈希；没有迁移账号或会话。安装版未重复原始 APKM 的完整获取/导入链路。
- 更新到最终构建后续接已请求的准备，安装版独立后端实际完整下载官方镜像：
  388,975,696 字节，SHA256 与固定值一致。自动创建专用发行版、配置并启动，
  主客体归属校验通过，原生 `/info` 和 `/session` 均为 200、x86_64、logged_out。
  先前默认发行版保持不变；外部 Windows Python、Node、FFmpeg 不在测试 PATH 中。
- 维护者随后关闭防火墙设置窗口并报告安装版登录成功；原生 `/session` 实际返回
  authenticated，真实桌面已经进入 Apple Music 主界面。账号与验证码仍由维护者
  在本机处理，代理没有观察其输入过程。
- 第一阶段开发界面已经关闭、验证发行版已停止，保留其会话数据；开发测试的
  FLAC 开关已从 true 恢复为原来的 false。安装版单独配置继续保留作手测使用。

最终本地安装包（未签名，不公开发布）：`Qrip Windows Experiment Setup 1.1.0.exe`，
246,128,710 字节；SHA256：
`56f3547b7a8c6e9f616c82955120a931ff80f2850ea9293e37509dd3f8df18a9`。
安装后的 `app.asar` 和后端 EXE 与最终构建逐个哈希比对一致。

## 安装版完整下载补充实测（2026-12-04）

- 开始前独立安装版下载目录为空，原设置为最高原始规格、FLAC 关闭。
- 通过真实 Windows 桌面在安装版打开同一 CN 曲目 `535791118`，依次下载 ALAC
  与开启转换后的 FLAC；共享下载队列实际显示两项完成并通过应用文件校验。
- 安装版输出 ALAC 为 29,313,974 字节，FLAC 为 29,053,539 字节；两份内嵌歌曲 ID
  均核对一致，实际为 16-bit、44,100 Hz、双声道、256.733333 秒。
- 使用安装包自身附带的 FFmpeg 对每份文件执行 `-xerror -err_detect explode`
  严格完整解码并流式计算 PCM；均退出 0，无错误输出。没有保存额外 PCM 文件。
- 两份均为 11,321,940 个采样帧、90,575,520 字节 `pcm_s32le`，SHA256 均为
  `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`。
  此项是安装版重新真实下载，不复用第一阶段音乐文件。
- 通过界面把 FLAC 开关从 true 还原为 false；下载目录与原始音质设置逐项核对
  与测试前相同。没有修改生产 Qrip 设置。
- 随后通过真实桌面关闭安装版。确认其窗口消失，后端和原生服务均不再可连接。
  工具自动审批两次拒绝重开已安装应用，只返回 `blocked by policy`，未给出具体
  原因；已提供仅指定隔离配置的本地无终端入口，由维护者手动重开。
- 维护者确认自动回到主界面；代理随后实测原生 `/session` 为 authenticated，
  服务 PID 从 514 变为 590，真实桌面已经进入 Apple Music 主界面，没有再次输入
  密码或验证码。默认发行版和测试前的设置保持不变。此项为应用和原生服务重开，
  没有执行 Windows 系统重启。
- 随后通过安装版界面点击“修复专用环境”，实际暴露缺口：原生握手恢复为就绪，
  但会话停在 logged_out。Windows 独立编排现已补上原生重启后的保存会话恢复，
  等待准备结束再恢复以避免锁等待，并避开启动时已有的恢复任务。失败时清除
  过时的内存登录状态，保留客体数据供重试；退出会取消待执行的恢复任务。
- 新增 5 项自动化回归，覆盖恢复与准备的锁等待、已退出或无桌面授权不恢复、
  失败和下载冲突、退出取消、启动不重复恢复。Mac Lima 与共享实现保持不变。
- 修复补丁已重新构建为独立后端并更新到现有隔离安装目录，322 个后端文件与
  构建逐一核对一致；最终 NSIS 也已重新生成，后端 EXE 和 app.asar 与安装布局
  哈希一致。补丁后尚未重新执行 NSIS 安装；以下另行记录更新后的真实修复验收。

## 修复补丁后的安装版真实回归（2026-12-04）

- 维护者重新打开隔离安装版，代理确认实际后端 EXE SHA256 为
  `f7f91b77ec2cc6735aae148398d34dee0b31edc19f2a75ec634a0703a1a51c06`，
  与最终 NSIS 安装布局一致；主界面和原生会话均已自动恢复，无需再次输入账号。
- 在真实桌面“设置 → 管理本机运行环境”点击“修复专用环境”。修复前原生 PID
  为 576，修复后为 553，systemd InvocationID 也发生变化；主客体归属重新核对通过。
- 只记录脱敏状态，实际观察到 logged_out、暂时断连、authenticated；修复结束后
  界面显示“本机环境已就绪”，原生会话自动恢复，没有再次输入密码或验证码。
- 默认发行版保持不变，测试前的下载目录、质量和 FLAC 开关均保持原值。未触发
  Windows 系统变更、UAC 或系统重启；修复只作用于该配置的专用发行版。
- 将先前的 ALAC 单文件移至仓库外私有验证归档，保留原文件且确认活动下载目录
  中不存在 M4A 后，通过安装版真实界面重新下载完整曲目 `535791118`。共享队列
  显示完成，实际新文件为 29,313,974 字节、ALAC、16-bit / 44.1 kHz / 双声道。
- 新 ALAC 通过严格完整解码，11,321,940 帧、256.733333333 秒；其 PCM SHA256
  仍为 `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`，
  与修复前真实 FLAC 的 PCM 完全一致。本轮修复后重下的是 ALAC，未重下 FLAC。
- 安装版保持打开在成功下载界面，供维护者继续手测。源码回归结果仍为 326 项、
  323 通过和 3 跳过；本轮仅补充实测记录，没有额外修改代码或重复构建。

## 可复现的本地实验构建（维护者）

先通过固定构建产出并校验公开 x64 文件，将其目录设置为
`QRIP_WINDOWS_RUNTIME_SOURCE`，运行 `scripts/stage-windows-apple-runtime.py`。
`scripts/build-backend.py` 将本机目标平台的后端及 FFmpeg/FFprobe 打入独立程序。
`npm run build`、`npm run test:electron` 后，本次 NSIS 使用以下额外构建配置：

```text
--win nsis --x64 --publish never
--config.appId=com.qrip.app.windows-experiment
--config.productName="Qrip Windows Experiment"
--config.extraMetadata.name=qrip-windows-experiment
--config.win.signAndEditExecutable=false
--config.nsis.runAfterFinish=false
```

本地 Electron 使用经官方 SHA256 校验的 31.3.1 分发包，Node 使用系统 CA，未关闭
TLS 校验。这些是维护者构建步骤，产品界面不要求用户运行命令。

## Mac 回归交接

- Mac 实机尚未在本轮运行；Windows 自动化通过不能替代 Apple Silicon 实测。
- 核对 macOS 13+ ARM64 原 Lima 准备、已有环境复用、退出后恢复和目录所有权。
- 重点验证共享登录改动：等待 2FA 不隐藏输入框；渲染器刷新后恢复待验证请求；
  验证过期后可重新登录，取消已失效请求可返回登录页。
- 验证 ALAC 与 FLAC 的原始规格、完整解码和 PCM 一致性，以及 Qobuz 登录、
  公共串行队列、设置、暂停/取消/重试等既有功能。
- 用 Mac 原打包流程验证固定许可证 LF 校验与原 Lima 资源保持一致；Mac 不应
  显示 Windows 系统授权或重启步骤。

## 尚未实际覆盖的系统情景

- 本机系统修复后不需要重启，未执行 Windows 重启。重启续接、UAC 拒绝、虚拟化
  关闭和组件缺失后的系统配置仅有自动化情景覆盖（最初 WSL 服务修复另有实测）。
- 较新 WSL 版本健康时可复用；其系统级修复不降级至固定版本，会保留数据并提示
  导出诊断。异常断电打断发行版导入等极端情况尚未实测，归属不明时拒绝接管。
- Qobuz 有共享自动化回归，本轮未另用真实 Qobuz 账号完成下载；没有导出其凭据。
