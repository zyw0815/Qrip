[English](README.md) | **中文**

<div align="center">

<img src="img/icon.png" alt="Qrip" width="180" style="border-radius: 24px" />

**Qobuz 高解析度音乐桌面下载器，正在开发 Apple Music 无损支持。**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#许可证)

[下载安装](#下载安装) · [功能特性](#功能特性) · [截图](#截图) · [从源码构建](#从源码构建) · [架构](#架构) · [许可证](#许可证) · [免责声明](#免责声明)

</div>

---

## 下载安装

前往 [GitHub 最新发布页](https://github.com/zyw0815/Qrip/releases/latest) 下载对应平台的安装包。

| 平台 | 安装包文件名格式 |
| --- | --- |
| Windows | `Qrip.Setup.<version>.exe` |
| macOS（Apple 芯片） | `Qrip-<version>-arm64.dmg` |

已发布 Qobuz 应用的系统要求:

- Windows 10 或更高版本
- macOS 11.0 或更高版本(Apple 芯片)

> 安装包内置独立运行的后端，无需另装 Python。
>
> macOS 应用采用临时签名（ad-hoc），系统可能提示前往「系统设置」允许打开。打开 Windows 安装包时，SmartScreen 可能显示警告。

> **开发分支说明：** Apple Music 集成正在作为 1.1.0 开发。本页下方的 Apple Music 功能与配置流程描述的是本分支，并非新发布的版本。macOS ARM64 构建包含 Lima（macOS 13+）；Windows 11 x64 使用 Qrip 管理的专用 WSL2 发行版。两个平台都随包提供审核过的公开运行组件和配置向导。实际安装、下载验证及尚未覆盖的干净系统场景，分别记录在 [Mac](docs/development/macos-ci-runtime-validation.md) 和 [Windows](docs/development/windows-ci-packaging-validation.md) 验收文档中。

## 功能特性

- **登录 Qobuz**:应用弹出 Qobuz 登录窗口并自动抓取 auth token——Google、Apple、邮箱等任何登录方式都可以。凭证本地保存、过期前自动复用;每次登录窗口都是全新会话,换账号很方便。也提供粘贴 token 的备用登录方式。
- **搜索浏览**:按关键词搜索专辑 / 曲目 / 歌单,直接展示封面、音质标签(FLAC 位深 / 采样率)、年份、厂牌、时长;结果支持加载更多翻页。
- **粘贴链接**:直接粘贴 Qobuz 曲目 / 专辑 / 歌单链接下载。
- **高解析度下载**：设置选择的是音质上限。Qrip 下载不超过该上限的最高可用原始音质，最高支持 24-bit / 192 kHz，不会为匹配设置而升采样。
- 展开**专辑和歌单曲目列表**即可查看曲目并单独下载。
- **实时进度**:下载页逐项进度条、速度与队列管理——暂停 / 恢复 / 删除,取消时自动清理半成品文件。
- 下载页显示**文件验证和重试状态**。Qrip 检查 FLAC 帧的完整性，在有 Qobuz 时长数据时进行比对，并逐首重试失败曲目。
- **下一档无损重试**先按原音质重试。只有多次完整下载的同一原始音频，经独立验证确认损坏，才会自动尝试平台实际提供的下一档无损，且最多自动降一档。反复截断或原因不明的音频失败需要你先确认；网络、账号、磁盘和本地处理失败不会自动降档。设置中的音质上限不变，成功后会列出恢复前后的实际原始规格。
- **无数据库、不去重**:当前可用的曲目可以反复下载,已存在的文件直接覆盖。
- **合理默认值**:文件夹结构 `{artist} — {album} ({year})`,文件名 `{artist} — {title}`,封面内嵌进音频。
- **命名模板**:从预设中挑选,或用 token 自己拼接,带实时预览。
- **封面选项**:内嵌封面,可选单独保存 `cover.jpg`。
- **丰富元数据**:除基础标签和封面外,保留 Qobuz 提供的曲目版权、参与人员、制作人、厂牌、UPC、发行类型及内容分级;来源未提供的字段不编造。
- **后端恢复**:重复打开会聚焦已有窗口;后端异常退出时自动尝试恢复,恢复失败会提供明确诊断。后端重启后,请重新加入未完成的下载任务。
- **共用桌面功能**：Qobuz 和 Apple Music 共用搜索、下载、设置界面与一个串行队列，也共用下载目录、命名模板和封面选项，来源标记用于区分平台。

### Apple Music 开发版集成（尚未发布）

- **账号与验证**：登录有有效 Apple Music 订阅的 Apple 账号，在应用里完成验证，之后可恢复本机保存的会话。Qobuz 和 Apple Music 账号分别管理。
- **搜索与链接**：支持搜索单曲、专辑和歌单、加载更多结果、解析 Apple Music 链接、展开集合，以及下载单曲或整份集合。精确位深和采样率取自下载后的实际文件，不会根据曲库标签猜测。
- **按需查询原始音质**：点击 Apple Music 专辑或歌单上的“查询最高音质”，才检查这份集合的原始音源规格。搜索和展开列表不会自动开始检查。查过的结果会复用缓存，也可以不查音质直接下载。Qobuz 继续自动显示曲库提供的规格。
- **只下无损**：默认保留 ALAC/M4A。开启 Apple Music 的“转换为 FLAC”开关后进行无损转换，不会回退 AAC。可选上限为 16-bit / 44.1 kHz、24-bit / 96 kHz、24-bit / 192 kHz，实际下载取决于每首歌可用的原始音源。
- **平台独立设置**：登录 Qobuz 后才展示 Qobuz 设置，登录 Apple Music 后才展示其音质与 FLAC 设置；目录、命名和封面设置共用。
- **校验与恢复**：Apple Music 会检查实际无损编码、音质上限与时长，完整解码音频，转换 FLAC 时比对 PCM，并对失败曲目单独重试。两个平台都显示逐首已验证规格，并使用同一套谨慎的下一档无损规则。Apple 音频存在解密或兼容处理歧义时，需要你确认，不会自动降档。恢复只选择平台已有的原始无损版本，不在本机重采样、改变位深，也不退到 AAC/MP3。
- **不用终端的配置界面**：应用内提供环境检查、准备/修复、Apple 安装包获取向导、手动导入和脱敏诊断。向导与系统弹框都跟随登录页选择的语言。当前前置条件见“[Apple Music 首次使用](#apple-music-首次使用)”。


### 1.0.0 更新

- **外观**可在「设置」中选择**跟随系统**、**浅色**或**深色**。默认跟随系统。玻璃界面带有背景流光，指针进入卡片时有光沿边缘移动。动效遵循系统的减少动态效果设置。
- **搜索筛选**会在选择后立即刷新当前结果。设置菜单会跟随当前主题，支持键盘操作。
- **下载角标**显示进行中和排队中的任务总数，悬停提示分别显示两项数量。
- **专辑和歌单曲目列表**会显示加载提示，展开和收起时有过渡动效，加载失败时可以重试。
- **下载动效**覆盖整张专辑、整份歌单、搜索或链接解析结果中的单曲，以及展开列表里的单曲。任务成功入队后，图标从点击的按钮飞向「下载」标签。动效遵循系统的减少动态效果设置。
- **下载空态**填满可用高度，左右与顶部导航和设置页对齐。

## Apple Music 首次使用

这个开发版集成在本机运行，不需要安装 Docker，也不需要远程部署 Wrapper。Apple Music 与 Qrip 常规后端协作，在 macOS 上使用 Lima、在 Windows 上使用 Qrip 管理的专用 WSL2 发行版运行小型隔离 Linux 环境。

1. 打开 Qrip，选择语言和 **Apple Music**。已有 Qobuz 账号时，可从“**设置 → 账号**”添加。
2. 点击“**获取并准备**”。Qrip 会在独立窗口打开第三方 APKMirror 上指定的 **Apple Music 3.6.0-beta、build 1109** 页面。在来源页面完成必要的网站验证并点击下载后，Qrip 会自动接收文件，检查固定大小和 SHA256，在本机校验、导入原生组件，再开始准备环境。受支持的安装包会提供公开运行组件，不用另装 Homebrew、Python、Docker 或操作终端。Windows 准备/修复 WSL 系统前置条件时，可能需要确认 UAC 或按提示重启。首次准备会创建隔离虚拟机，可能需要几分钟和网络连接；应用里可以看进度、取消和重试。已有兼容 APK/APKM 时，仍可“**导入 Apple 安装包**”，再点“**准备环境**”。
3. 环境显示就绪后，恢复已有登录，或填写 Apple 账号和密码，再完成 Apple 要求的验证。手机号账号需带国家区号，不留空格。
4. 搜索或粘贴链接，按需要调整 Apple Music 音质/FLAC 设置，然后加入下载。之后启动可以恢复本机会话。

**当前限制：** 此路线适用于 macOS 13+ 的 Apple 芯片 Mac 和 Windows 11 x64。空白目录和全新虚拟机测试不等于独立干净系统安装或 Gatekeeper 放行测试。首次启用系统级 WSL、UAC 拒绝和整机重启续接仍需在干净 Windows 主机验收。Qrip 不内置或镜像分发 Apple 安装包。第三方页面可能要求手动验证，也可能暂时不可用；这是获取向导，不保证静默一键下载。组件缺失、不兼容或损坏时会准确提示，不把导入成功当成启动成功。这些开发功能需要正式发布后才会进入已发布的安装包。

**私有组件：** Apple 运行库由用户提供的安装包在本机提取并校验，不包含在仓库或公开运行环境包中。没有相应权利时，不要公开分发 Apple 安装包、提取的 Apple 运行库、会话、凭据或私有运行环境镜像。Wrapper 开源代码和其他运行环境组件各自遵循原有许可证与声明。

## 截图

![Qrip 深色外观下的搜索结果](img/screenshot.png)

## 从源码构建

> 普通用户直接到「[下载安装](#下载安装)」拿打包好的程序即可。本节面向需要自行运行 / 打包源码的用户。

需要 Python 3.10+ 和 Node.js 20+。构建后端需要 FFmpeg 和 ffprobe；安装版会一起内置，用于音频校验、转换和原始音频包取证。Apple Music 路线还需要兼容的本机 Linux 运行环境。

后端依赖:

```bash
pip install -r python/requirements-build.txt
```

这会安装 Qobuz 后端依赖和固定版本的 Gamdl Apple Music 组件。开发时若默认 Python 解释器不可用，可将 `QRIP_PYTHON` 指向安装了这些依赖的解释器。

前端依赖:

```bash
npm install
```

开发模式运行(Electron + Vite + FastAPI):

```bash
npm run electron:dev
```

安装 PyInstaller 并构建可独立运行的后端程序。`npm run build:backend` 使用 `scripts/build-backend.py`，从 `QRIP_FFMPEG`/`QRIP_FFPROBE` 或构建机器的 `PATH` 加入 FFmpeg/ffprobe。本机工具必须匹配目标系统、架构和**最低系统版本**。构建可移植的 Apple 芯片 macOS 包时，请用固定源码的构建脚本，避免 Homebrew 二进制要求更高的 macOS：

```bash
bash scripts/build-macos-audio-tools.sh
export QRIP_FFMPEG="$PWD/python/dist/audio-tools/ffmpeg"
export QRIP_FFPROBE="$PWD/python/dist/audio-tools/ffprobe"
```

此脚本仅供构建时使用，需要 Xcode 命令行工具；保留 FFmpeg 原生编解码和系统 zlib，以 macOS 11 为目标，不依赖 Homebrew 运行库。后端会一起内置两个程序、来源说明和许可证；Windows 构建可使用 `PATH` 中兼容的原生 FFmpeg/ffprobe。

```bash
pip install pyinstaller
npm run build:backend
```

macOS ARM64 构建现在会根据 `scripts/macos-runtime-pins.json` 自动准备**仅含公开数据的运行环境**：`vendor/macos-native` 中审核过的开源 ARM64 程序和公开根证书、原始 Debian 镜像，以及固定上游压缩包中的 Android 系统文件。每项输入和选中的文件都必须匹配已有固定哈希；出现额外文件、错误架构或校验不符时，构建立即停止。原生源码补丁、工具链与证书来源说明也会放进应用。构建输入不包含 Apple APK、提取的 Apple 库或运行过的虚拟机磁盘。

```bash
python scripts/stage-apple-runtime.py
```

准备脚本下载固定版本的官方 Lima 压缩包获取 guest agent；宿主启动器则从固定、干净的 Lima revision，使用 Go 1.26.8、`-trimpath` 和 macOS 13 部署目标构建，再检查真实 Mach-O 最低版本、仅系统动态依赖和虚拟化权限。维护者需要 Git、Go launcher 和 Xcode 命令行工具。复用审核过的本机输入时，可设置 `QRIP_LIMA_ARCHIVE` 和可选的 `QRIP_LIMA_SOURCE`。可选运行包覆盖方式是 `QRIP_APPLE_RUNTIME_BUNDLE`（本地包），或**同时**提供 `QRIP_APPLE_RUNTIME_BUNDLE_URL`（HTTPS）和 `QRIP_APPLE_RUNTIME_BUNDLE_SHA256`；覆盖输入仍须通过同样严格的逐组件校验。普通用户不需要这些工具或变量。Windows/WSL x64 使用独立的固定资源准备脚本 `scripts/fetch-windows-apple-runtime.py`。

打包应用(electron-builder——在 macOS 上构建 `.dmg`,在 Windows 上构建 `.exe`):

```bash
npm run electron:build
```

产物在 `release/` 目录。打包后的桌面后端不需要用户安装 Python。Apple 运行环境资源与普通后端包分开，公开构建不能悄悄带入 Apple 专有运行库或已登录的私有虚拟机镜像。

PyInstaller 需要在目标平台上原生构建。[Build Installers 工作流](.github/workflows/build.yml) 会在 Apple Music 实验分支推送、`v*` 标签推送或手动运行时触发。它在两个平台上用固定的真实音频工具运行后端、Electron 和前端测试，准备公开运行资源，构建 Apple 芯片版 `.dmg` 和 Windows `.exe`，再上传为 GitHub Actions 产物。Mac CI 不再要求仓库运行包变量；可选的托管覆盖输入仍须提供固定 SHA256。发布 GitHub Release 仍是单独审批的步骤。

## 架构

Qrip 将 Electron 界面、本机业务后端与平台下载组件分开：

```text
Electron 桌面应用
├─ React + TypeScript：登录 / 搜索 / 下载 / 设置
└─ FastAPI 子进程：带身份校验的本机 HTTP API
   ├─ 共用串行队列、设置、命名和封面选项
   ├─ Qobuz 适配层 → 仓库内的 streamrip → Qobuz
   └─ Apple Music 适配层 → Gamdl → Apple Music
      └─ 环境管理器 → macOS：Lima / Windows：专用 WSL2 → Wrapper
```

要点：

- **桌面生命周期**：Electron 启动独立后端，提供系统文件选择窗口，通过有限的 preload 接口传递每次启动生成的本机 API 令牌。界面不会直接加载 Python，也不会直接访问运行环境凭据。
- **Qobuz Token 抓取**：OAuth 窗口每次使用全新内存会话，通过 `webRequest` 抓取登录后发送的 `X-User-Auth-Token` 请求头。仓库内经过修改的 streamrip 实现继续保留。
- **Apple Music 本机辅助环境**：Wrapper 在本机 Linux 环境里处理 Apple 登录及播放/解密上下文；Gamdl 在宿主后端负责媒体传输和音频处理。服务只监听本机回环地址，不是托管在云端的后端。
- **真实进度与操作**：Qobuz 只轮询当前任务写入的文件，通过修改后的传输回调处理暂停、继续和取消。Apple Music 使用实际传输字节及分段进度，先暂存、校验，再原子发布文件，并提供相同的队列操作。不知道总字节数时不会编造。
- **串行下载**：两个适配层共用一个活动队列任务，既保留 streamrip 的模块级进度和取消假设，也能混合排队两个平台的任务。
- **只清理自己启动的环境**：环境管理器检查就绪状态，退出时只停止自己启动的虚拟机或服务；原本已经运行的本机环境仍由调用方管理。密码和验证码不写入应用日志或设置。

## 许可证

Qrip 以 [GNU General Public License v3.0](LICENSE) 发布。

Qrip vendor 了 [streamrip](https://github.com/nathom/streamrip) 核心库(位于 `streamrip/`),同样是 GPL-3.0 许可证——见 `streamrip/LICENSE`。

## 常见问题

### Windows：提示「backend failed to start」/ spawn ENOENT（或弹崩溃窗口）

您的杀毒软件（最常见的是 Windows Defender）隔离了后端程序——未签名的 PyInstaller 打包程序很容易被误报。解决方法：

1. 打开 **Windows 安全中心 → 病毒和威胁防护 → 保护历史**，找到 `qrip-server.exe` 点击「还原」。
2. 将 Qrip 安装目录（如 `C:\Users\<你>\AppData\Local\Programs\Qrip`）加入 **病毒和威胁防护 → 管理设置 → 排除项 → 添加排除项 → 文件夹**。
3. 重启 Qrip（若无法还原，重新安装）。

后端的运行日志写在 `%APPDATA%\Qrip\backend.log`——反馈问题时请附上该文件。

### 登录失败，报网络 / DNS 错误（如 "Could not contact DNS servers"）

登录窗口需要访问 `play.qobuz.com`，后端需要访问 `www.qobuz.com` 上的 API。后端会先尝试直连，也支持回退到系统代理。如果使用代理或 VPN 时登录失败，请检查这两个域名是否都能访问。

### Apple Music 运行环境未就绪

打开 Apple Music 登录/配置面板，点击“**准备 / 修复运行环境**”。受支持的 macOS 安装包会自动准备内置公开组件。按提示使用“**导入 Apple 安装包**”，导入器会检查支持的版本和架构；“**导入运行环境包**”是高级修复选项，不是正常首次使用的必需步骤。向导仍提示组件缺失或系统不支持时，当前安装还不能用于 Apple Music。可用“**导出脱敏诊断**”保存排查报告，不要复制账号数据或原始运行环境文件。Qobuz 账号与使用流程独立。

## 免责声明

我不对您使用 Qrip 的方式负责。使用 Qrip 即表示您同意 Qobuz API 的条款与条件。
