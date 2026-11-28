[English](README.md) | **中文**

<div align="center">

<img src="img/icon.png" alt="Qrip" width="180" style="border-radius: 24px" />

**给 streamrip 套上漂亮桌面 GUI 的 Qobuz 高解析度音乐下载器。**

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

系统要求:

- Windows 10 或更高版本
- macOS 11.0 或更高版本(Apple 芯片)

> 安装包内置独立运行的后端，无需另装 Python。
>
> macOS 应用采用临时签名（ad-hoc），系统可能提示前往「系统设置」允许打开。打开 Windows 安装包时，SmartScreen 可能显示警告。

## 功能特性

- **登录 Qobuz**:应用弹出 Qobuz 登录窗口并自动抓取 auth token——Google、Apple、邮箱等任何登录方式都可以。凭证本地保存、过期前自动复用;每次登录窗口都是全新会话,换账号很方便。也提供粘贴 token 的备用登录方式。
- **搜索浏览**:按关键词搜索专辑 / 曲目 / 歌单,直接展示封面、音质标签(FLAC 位深 / 采样率)、年份、厂牌、时长;结果支持加载更多翻页。
- **粘贴链接**:直接粘贴 Qobuz 曲目 / 专辑 / 歌单链接下载。
- **高解析度下载**:最高 24-bit / 192 kHz FLAC,音质可在设置中调整。
- 展开**专辑和歌单曲目列表**即可查看曲目并单独下载。
- **实时进度**:下载页逐项进度条、速度与队列管理——暂停 / 恢复 / 删除,取消时自动清理半成品文件。
- 下载页显示**文件验证和重试状态**。Qrip 检查 FLAC 帧的完整性，在有 Qobuz 时长数据时进行比对，并逐首重试失败曲目。
- **CD 音质补下载**会在 Hi-Res 曲目按原音质反复下载仍不完整时，对该曲尝试 CD 音质（FLAC 16-bit / 44.1 kHz）。Qrip 会列出以 CD 音质补下载并通过验证的曲目，已成功下载的曲目保留原音质。
- **无数据库、不去重**:当前可用的曲目可以反复下载,已存在的文件直接覆盖。
- **合理默认值**:文件夹结构 `{artist} — {album} ({year})`,文件名 `{artist} — {title}`,封面内嵌进音频。
- **命名模板**:从预设中挑选,或用 token 自己拼接,带实时预览。
- **封面选项**:内嵌封面,可选单独保存 `cover.jpg`。
- **丰富元数据**:除基础标签和封面外,保留 Qobuz 提供的曲目版权、参与人员、制作人、厂牌、UPC、发行类型及内容分级;来源未提供的字段不编造。
- **后端恢复**:重复打开会聚焦已有窗口;后端异常退出时自动尝试恢复,恢复失败会提供明确诊断。后端重启后,请重新加入未完成的下载任务。
- **可扩展设计**:目前只支持 Qobuz,但架构为未来接入更多音源留好了门。

### 1.0.0 更新

- **外观**可在「设置」中选择**跟随系统**、**浅色**或**深色**。默认跟随系统。玻璃界面带有背景流光，指针进入卡片时有光沿边缘移动。动效遵循系统的减少动态效果设置。
- **搜索筛选**会在选择后立即刷新当前结果。设置菜单会跟随当前主题，支持键盘操作。
- **下载角标**显示进行中和排队中的任务总数，悬停提示分别显示两项数量。
- **专辑和歌单曲目列表**会显示加载提示，展开和收起时有过渡动效，加载失败时可以重试。
- **下载动效**覆盖整张专辑、整份歌单、搜索或链接解析结果中的单曲，以及展开列表里的单曲。任务成功入队后，图标从点击的按钮飞向「下载」标签。动效遵循系统的减少动态效果设置。
- **下载空态**填满可用高度，左右与顶部导航和设置页对齐。

## 截图

![Qrip 深色外观下的搜索结果](img/screenshot.png)

![Qrip 浅色外观](img/screenshot-light.png)

## 从源码构建

> 普通用户直接到「[下载安装](#下载安装)」拿打包好的程序即可。本节面向需要自行运行 / 打包源码的用户。

需要 Python 3.10+ 和 Node.js 20+。

后端依赖:

```bash
pip install -r python/requirements-build.txt
```

前端依赖:

```bash
npm install
```

开发模式运行(Electron + Vite + FastAPI):

```bash
npm run electron:dev
```

安装 PyInstaller 并构建可独立运行的后端程序。

```bash
pip install pyinstaller
npm run build:backend
```

打包应用(electron-builder——在 macOS 上构建 `.dmg`,在 Windows 上构建 `.exe`):

```bash
npm run electron:build
```

产物在 `release/` 目录。

PyInstaller 需要在目标平台上原生构建。推送 `v*` 标签或在 Actions 页面手动运行均可触发 [Build Installers 工作流](.github/workflows/build.yml)。工作流在两个平台上分别运行后端和 Electron 测试，在 macOS 上构建 Apple 芯片版 `.dmg`，在 Windows 上构建 `.exe` 安装包，再上传为 GitHub Actions 构建产物。安装包会在单独的发布步骤中上传到 GitHub Releases。

## 架构

Qrip 是三层协作:

```
┌─────────────────────────────────────────┐
│  Electron(桌面外壳)                     │
│  · 窗口与生命周期管理                    │
│  · 以子进程方式启动后端                  │
│  · OAuth 窗口 + token 抓取              │
│  · 系统集成(文件对话框、外部链接)        │
├─────────────────────────────────────────┤
│  React + TypeScript(界面,跑在 Electron 内)│
│  · 登录 / 搜索 / 下载 / 设置             │
│  · 通过 HTTP 与后端通信                 │
├─────────────────────────────────────────┤
│  FastAPI(后端,localhost:8000)           │
│  · 包装 streamrip 核心库                │
│  · auth / search / download / config   │
└─────────────────────────────────────────┘
           ↓ 调用
   streamrip 核心(vendor 在本仓库内)
```

要点:

- **Token 抓取**:OAuth 窗口每次都用全新内存会话创建(不记住任何账号),并通过 `webRequest` 拦截 Qobuz 网页播放器登录后发出的 `X-User-Auth-Token` 请求头。
- **真实进度条**:streamrip 的终端进度条在 GUI 里用不了,Qrip 通过轮询下载文件夹里的文件大小来推算进度与速度。
- **暂停 / 恢复 / 取消**:streamrip 的下载循环是阻塞式同步循环,事件循环无法打断。Qrip 对它做了 monkey-patch——真实传输跑在工作线程里,chunk 回调成为控制点:暂停时让传输线程休眠、恢复时放行、取消时抛异常穿透并干净关闭文件句柄。取消还会清扫半成品文件和空文件夹。
- **串行下载**:一次一首,与 streamrip CLI 的体验一致。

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

## 免责声明

我不对您使用 Qrip 的方式负责。使用 Qrip 即表示您同意 Qobuz API 的条款与条件。
