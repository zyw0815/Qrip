**中文** | [English](README.en.md)

<div align="center">

<img src="img/icon.png" alt="Qrip" width="160" />

**支持 Qobuz 和 Apple Music 的无损音乐下载器，适用于 Windows 和 macOS。**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg?branch=develop)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#许可证)

[下载安装](#下载安装) · [主要功能](#主要功能) · [截图](#截图) · [开始使用](#开始使用) · [交流与反馈](#交流与反馈) · [开发](#开发)

</div>

## 下载安装

从 [GitHub Releases](https://github.com/zyw0815/Qrip/releases/latest) 下载安装包：**Windows 选 `.exe`**，**Apple 芯片 Mac 选 `.dmg`**。无需另装 Python、Node.js 或 Docker。

| 音乐平台 | Windows | macOS |
| --- | --- | --- |
| Qobuz | Windows 10+ · x64 | macOS 11+ · Apple 芯片 |
| Apple Music | Windows 10 2004+ / 11 · x64 | macOS 13+ · Apple 芯片 |

> **1.3.5 更新：** Windows 首次安装可选择目录，Mac 安装包改为按需下载系统镜像。两端优先复用已有环境，下载中断后可续传。自定义命名会带入当前模板，分隔符不再自动加空格。参见 [1.3.5 更新内容](docs/releases/v1.3.5.md#更新内容) 和 [Windows 安装说明](docs/development/windows-installation-validation.md)。

## 主要功能

- **双平台，一个应用**：分别管理 Qobuz 和 Apple Music 账号，共用搜索、下载和设置界面。
- **搜索或粘贴链接**：浏览单曲、专辑和歌单，支持整张下载或选择其中的曲目。已复制链接时，可点击“剪贴板下载”自动识别平台并直接加入队列；只在点击时读取剪贴板。
- **艺人作品**：搜索时选择“艺人”，进入作品列表后可筛选专辑、单曲 / EP，按发行时间从新到旧或从旧到新排序；支持勾选、全选当前筛选结果及下载所选。完整列表加载成功后才能批量入队，已在队列的作品会跳过。
- **自定义命名**：文件夹和文件名都可自定义，支持歌手、专辑、年份、位深和采样率；预设使用半角 `-`。文件名中的 `{track}` 默认至少两位（`01`、`10`、`100`），百首以上按文件名排序可用 `{track:03d}`。采样率显示为 `44.1`、`48`、`192` 等。旧内置预设自动迁移，自定义内容和已有文件不改名。Qobuz 音质字段取曲库规格，Apple Music 取已验证下载规格。
- **全局下载管理**：可统一停止或开始下载中和等待中的任务，或按原音质重试失败项。“全部删除”会取消未完成的下载，移除失败记录及其残留文件，保留已完成的音频和记录。适用于艺人勾选和单独加入的任务。
- **原始音质**：最高支持音源实际提供的 24-bit / 192 kHz。音质设置是上限，不会升采样凑规格；Apple Music 优先下载 ALAC，可选无损转换为 FLAC，没有符合上限的 ALAC 时下载原始 AAC/M4A，也可将上限设为 AAC。下载失败不会触发 AAC 降级。
- **查看音质**：根据曲库信息显示 Qobuz 规格和可识别的 Apple Music AAC 标识。Apple Music 查询最高音质时读取 ALAC 初始化参数，不下载整首；取不到参数时保留待确认状态，不从分组名称猜定规格。
- **并行下载**：Qobuz 与 Apple Music 共用最大并行歌曲数设置，可选 1–5 首，默认 1。同一专辑或歌单内并行，专辑／歌单队列仍逐个处理。保存后当前任务也会调整：调高立即补位，调低等已开始的歌曲自然完成。
- **失败诊断**：下载页可回看、复制或清空最近 32 条脱敏摘要。每条最多记录 8 次近期错误、任务耗时和并行数。清空摘要不会删除音乐或当前失败任务。
- **下载控制与校验**：显示进度和速度，支持暂停/继续、取消、重试及逐文件校验；网络失败不会自动降低音质。若 Qobuz 同一 FLAC 音源连续三次提前中断且满足重试条件，可确认仅让该曲尝试下一档可用音质，全局设置不变。
- **元数据恢复**：文字标签优先使用 Apple Music 曲库信息，缺失字段再用播放元数据补齐，匹配同一曲目和明确关联的专辑。可恢复的播放标签错误或可选歌词／封面获取失败，会在验证后的下载中显示提示；常规字段补全不额外提示。认证失败、音频损坏、实际超出音质上限和写盘失败仍会报错。
- **专辑归档**：整张专辑按所选版本的专辑发行年份归档，歌曲日期独立保留；多碟专辑放在同一专辑目录的 `CD1`、`CD2` 等子目录，单碟和单曲下载不额外分碟。规则用于新下载，不自动移动已有文件。
- **自定义音乐库**：共用目录、命名模板、标签和封面选项；清空下载时可删除所属文件和空专辑/歌单文件夹，删除失败会保留记录供重试。
- **中英文与主题**：默认紫色，可切换蓝色主题；两种配色均支持跟随系统、浅色和深色外观，按钮与选中状态同步换色。Apple Music 环境准备与修复有图形界面引导。

## 截图

![Qrip 深色外观下的 Apple Music 搜索界面](img/screenshot.png)

## 开始使用

Windows 首次安装可选其他本地磁盘上的空文件夹，升级沿用原位置。安装位置只影响程序文件，账号和运行环境仍保存在用户目录，音乐目录在设置里另选。请勿把音乐存进程序目录。[安装与卸载说明](docs/development/windows-installation-validation.md)

编辑文件夹或文件名时，会带入当前模板。点一次分隔符只插入这个字符；需要空格请单独点“␣”。

### Qobuz

登录 Qobuz 账号，搜索或粘贴 Qobuz 链接即可下载。需要时在**设置**中调整目录和音质上限；可用内容取决于账号权限和平台曲库。之后打开应用时，Qrip 会先校验已保存的登录。遇到临时网络故障会在后台有限重试，也可以手动恢复。用 Token 登录时，需同时填写同一账号的数字用户 ID。

### Apple Music

1. 选择 **Apple Music**。Windows 按“**准备**”的提示安装或修复系统组件，确认 UAC；如需重启，重启后再打开 Qrip。电脑需开启硬件虚拟化。
2. 点“**打开 Apple Music 下载页**”，在自己的浏览器中从 [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/) 下载指定的 **3.6.0-beta（build 1109）** APK/APKM。回到 Qrip 点“**导入 Apple 安装包**”，校验完成后点“**继续准备运行环境**”。下载不会自动导入；已经导入成功时不用重新下载。
3. 环境就绪后，登录有有效 Apple Music 订阅的账号并完成验证码验证。手机号需带国家区号，例如 `+86`，不留空格。
4. 搜索或粘贴 Apple Music 链接下载。在设置中选择音质上限，需要将 ALAC 转为 FLAC 时开启“**将 Apple Music 下载转换为 FLAC**”。选择 AAC 会关闭并禁用 FLAC 转换，原始 AAC 保留为 M4A。
5. 之后启动会恢复已保存的会话。遇到暂时的启动或连接问题时，Qrip 会间隔一段时间在后台继续尝试；也可以直接点“**恢复已保存的登录**”，无需先重新输入账号。Apple 明确要求重新验证时，再按登录提示操作。

Mac 使用 Lima + Debian，Windows 使用 WSL2 + Ubuntu。首次创建时才按需下载镜像，支持中断续传、自动切换备用源和手动导入校验。已有环境优先复用；不因镜像更新而重装。只用 Qobuz 时无需准备 Apple Music 环境。不内置或镜像分发 Apple 安装包，第三方下载页面可能需要手动操作。运行环境和会话保存在本机，请勿分享 Apple 安装包、提取库或账号/会话文件。

## 交流与反馈

欢迎加入 Qrip 用户交流 QQ 群：**1018919154**，交流使用经验、寻求帮助、反馈 Bug 和讨论功能建议。使用 QQ 扫描下方二维码，或搜索群号即可加入。

反馈问题时请附软件版本、系统版本、复现步骤和报错截图或脱敏错误报告，也可以[提交 GitHub issue](https://github.com/zyw0815/Qrip/issues)方便跟踪。请勿分享密码、验证码或账号／会话文件。

<img src="img/qq-group.png" alt="Qrip 用户交流 QQ 群二维码，群号 1018919154" width="320" />

## 开发

技术栈为 Electron + React/TypeScript + FastAPI。Qobuz 使用保留本地修改的 **streamrip**，Apple Music 使用 **Gamdl + Wrapper**；两平台共用一个串行下载队列。

环境、测试、打包和运行资源说明见[构建与架构指南](docs/development/building.md)。实际安装包验证及剩余干净系统验收，分别记录在 [Mac](docs/development/macos-ci-runtime-validation.md) 和 [Windows](docs/development/windows-ci-packaging-validation.md) 文档中。

构建配置集中在 `config/`，三层测试集中在 `tests/`，运行 `npm test`；目录说明见[仓库目录](docs/development/building.md#仓库目录)。

## 常见问题

- **安装包页面打不开**：下载使用你自己的浏览器和网络设置。可换浏览器或检查网络/代理，下载完成后回到 Qrip“**导入 Apple 安装包**”；获取安装包不需要以管理员身份运行 Qrip。
- **Windows 环境未就绪**：使用“**重新检查环境**”，或明确授权安装／修复系统组件。需要安装时选择兼容的稳定版 WSL；已正常工作的版本会继续使用。耗时检查在后台进行，修复结束后 WSL 仍无响应时，先保存工作并重启 Windows，再重试；仍失败请导出脱敏诊断。无法确认可安全恢复时，软件会保留已有数据并停止操作。
- **运行环境组件下载失败**：按提示重试，或点击“用浏览器下载”。下载后不要双击运行，回到 Qrip 选择“导入并校验文件”，再继续准备。若系统明确要求 WSL 可选功能，授权后只启用该功能。若 Windows 不识别所需功能，请先用微软官方镜像修复或更新系统。
- **Apple Music 重开后尚未恢复登录**：可等待自动重试，或点“**恢复已保存的登录**”，无需先重新输入账号。若反复出现，请先导出脱敏诊断，再尝试手动恢复，方便排查自动恢复的失败原因。
- **Qobuz 登录窗口已关闭，应用仍提示失败**：打开“登录错误详情”，查看网络、账号或播放校验具体卡在哪一步。播放校验返回 403 时，先用同一账号在官方应用试播完整歌曲。反馈时点“导出脱敏诊断”，发送 `Qrip-Qobuz-diagnostics.json`，不要发送 Token 或原始日志。
- **Apple Music 登录失败**：展开错误详情，区分原生认证、验证码和会话校验。若登录时连接异常，点“检查登录连接”，对比本机与运行环境的结果，再导出脱敏诊断。检查不会发送账号、密码或验证码。手机号登录失败可改用关联邮箱。
- **Mac 上 Apple Music 启动卡住**：首次初始化可能需要 20 分钟。可从启动页进入“**管理 Apple Music 运行环境**”，查看进度、停止准备或导出诊断。Qrip 会先重启并复查持续故障的专用环境，符合条件时才原位重装一次。也可在停止准备后点“**检查是否可以重建**”。重装会删除旧环境及其中的 Apple Music 登录，需要重新登录；已下载音乐、应用设置和 Qobuz 账号会保留。
- **Apple Music 会话失效／服务忙碌**：提示需要恢复时，直接到设置恢复已保存的登录；繁忙请求会自动等待。反复出现时导出诊断，会保留重开前的繁忙及会话事件。
- **Windows 上 Apple Music 保存路径过长**：Qrip 会优先缩短较长的艺人、专辑和歌曲名称。如果仍提示路径过长，请改用较短的下载目录（如 `D:\Qrip`）或简化命名模板。
- **下载失败**：展开失败曲目，点“**复制脱敏错误报告**”。报告包含失败步骤、音源／实际文件规格，以及可取得的请求服务、操作名、HTTP 状态和本机服务错误码；[提交 issue](https://github.com/zyw0815/Qrip/issues) 时请附上软件版本。
- **清空后仍有文件**：展开保留原因，关闭占用文件的应用或检查权限后重试。已修改/替换的文件及共享目录中的其他文件会保留；取消勾选“**同时删除文件**”可只移除记录，设置中的下载根目录始终保留。
- **系统安全提示**：当前构建尚未完成正式分发签名/公证，请使用可信来源并核对系统提示；后端被隔离时先查看安全软件记录，不要全局关闭防护。

项目对上游项目的鸣谢见[鸣谢](docs/ACKNOWLEDGMENTS.md)。

## 许可证


Qrip 以 [GNU General Public License v3.0](LICENSE) 发布。

Qrip vendor 了 [streamrip](https://github.com/nathom/streamrip) 核心库(位于 `streamrip/`),同样是 GPL-3.0 许可证——见 `streamrip/LICENSE`。

Apple Music 支持基于 [Gamdl](https://github.com/glomatico/gamdl) 和 [Wrapper v2](https://github.com/glomatico/wrapper-v2) 实现，Qrip 负责桌面集成与本地运行环境管理。

## 免责声明

我不对您使用 Qrip 的方式负责。使用 Qrip 即表示您同意 Qobuz API 的条款与条件。
