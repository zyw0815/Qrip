[English](README.md) | **中文**

<div align="center">

<img src="img/icon.png" alt="Qrip" width="160" />

**支持 Qobuz 和 Apple Music 的无损音乐下载器，适用于 Windows 和 macOS。**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg?branch=develop)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#许可证)

[下载安装](#下载安装) · [主要功能](#主要功能) · [截图](#截图) · [开始使用](#开始使用) · [开发](#开发)

</div>

## 下载安装

从 [GitHub Releases](https://github.com/zyw0815/Qrip/releases/latest) 下载安装包：**Windows 选 `.exe`**，**Apple 芯片 Mac 选 `.dmg`**。无需另装 Python、Node.js 或 Docker。

| 音乐平台 | Windows | macOS |
| --- | --- | --- |
| Qobuz | Windows 10+ · x64 | macOS 11+ · Apple 芯片 |
| Apple Music | Windows 11 · x64 | macOS 13+ · Apple 芯片 |

## 主要功能

- **双平台，一个应用**：分别管理 Qobuz 和 Apple Music 账号，共用搜索、下载和设置界面。
- **搜索或粘贴链接**：浏览单曲、专辑和歌单，支持整张下载或选择其中的曲目。
- **原始音质**：最高支持音源实际提供的 24-bit / 192 kHz。音质设置是上限，不会升采样凑规格；Apple Music 优先下载 ALAC，可选无损转换为 FLAC，没有符合上限的 ALAC 时下载原始 AAC/M4A，也可将上限设为 AAC。下载失败不会触发 AAC 降级。
- **查看音质**：根据曲库信息显示 Qobuz 规格和可识别的 Apple Music AAC 标识；Apple Music 专辑和歌单可手动查询最高音质。
- **下载控制与校验**：显示进度和速度，支持暂停/继续、取消、重试及逐文件校验；网络失败不会自动降低音质。
- **自定义音乐库**：共用目录、命名模板、标签和封面选项；清空下载时可删除所属文件和空专辑/歌单文件夹，删除失败会保留记录供重试。
- **中英文与主题**：支持跟随系统、浅色和深色外观，Apple Music 环境准备与修复有图形界面引导。

## 截图

![Qrip 深色外观下的 Apple Music 搜索界面](img/screenshot.png)

## 开始使用

### Qobuz

登录 Qobuz 账号，搜索或粘贴 Qobuz 链接即可下载。需要时在**设置**中调整目录和音质上限；可用内容取决于账号权限和平台曲库。

### Apple Music

1. 选择 **Apple Music**。Windows 按“**准备**”的提示安装或修复系统组件，确认 UAC；如需重启，重启后再打开 Qrip。电脑需开启硬件虚拟化。
2. 点“**获取并准备**”。Qrip 会打开 [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/) 上指定版本的 Apple Music 安装包页面；完成必要的网站验证并点击下载，后续校验、导入和环境配置自动完成。已有兼容 APK/APKM 时也可以直接导入。
3. 环境就绪后，登录有有效 Apple Music 订阅的账号并完成验证码验证。手机号需带国家区号，例如 `+86`，不留空格。
4. 搜索或粘贴 Apple Music 链接下载。在设置中选择音质上限，需要将 ALAC 转为 FLAC 时开启“**将 Apple Music 下载转换为 FLAC**”。选择 AAC 会关闭并禁用 FLAC 转换，原始 AAC 保留为 M4A。
5. 之后启动会恢复已保存的会话，临时连接问题会自动重试。先等待恢复完成；Apple 要求重新验证时，再按登录提示操作。

Qrip 在 Mac 上通过 Lima、在 Windows 上通过专用 WSL2 发行版管理本机 Linux 环境。不内置或镜像分发 Apple 安装包，第三方下载页面可能需要手动操作。运行环境和会话保存在本机，请勿分享 Apple 安装包、提取库或账号/会话文件。

## 开发

技术栈为 Electron + React/TypeScript + FastAPI。Qobuz 使用保留本地修改的 **streamrip**，Apple Music 使用 **Gamdl + Wrapper**；两平台共用一个串行下载队列。

环境、测试、打包和运行资源说明见[构建与架构指南](docs/development/building.md)。实际安装包验证及剩余干净系统验收，分别记录在 [Mac](docs/development/macos-ci-runtime-validation.md) 和 [Windows](docs/development/windows-ci-packaging-validation.md) 文档中。

## 常见问题

- **安装包页面打不开**：点“**重试获取页面**”，或“**用系统浏览器下载**”后回到 Qrip“**导入 Apple 安装包**”。错误详情和脱敏诊断会区分页面、代理、证书、进程及本地文件故障。Windows 可先完全退出重开，保存工作后再尝试重启；只有访问/权限错误时，才对可信来源的已安装软件临时测试“以管理员身份运行”，日常使用不要求提权。
- **环境未就绪**：在 Apple Music 面板使用“**准备 / 修复**”；仍失败时导出脱敏诊断并[提交 issue](https://github.com/zyw0815/Qrip/issues)。
- **登录或下载失败**：检查网络/代理、所选音乐平台和账号状态；Apple Music 还需核对国家区号及验证码步骤。
- **清空后仍有文件**：展开保留原因，关闭占用文件的应用或检查权限后重试。已修改/替换的文件及共享目录中的其他文件会保留；取消勾选“**同时删除文件**”可只移除记录，设置中的下载根目录始终保留。
- **系统安全提示**：当前构建尚未完成正式分发签名/公证，请使用可信来源并核对系统提示；后端被隔离时先查看安全软件记录，不要全局关闭防护。

## 许可证


Qrip 以 [GNU General Public License v3.0](LICENSE) 发布。

Qrip vendor 了 [streamrip](https://github.com/nathom/streamrip) 核心库(位于 `streamrip/`),同样是 GPL-3.0 许可证——见 `streamrip/LICENSE`。

Apple Music 支持基于 [Gamdl](https://github.com/glomatico/gamdl) 和 [Wrapper v2](https://github.com/glomatico/wrapper-v2) 实现，Qrip 负责桌面集成与本地运行环境管理。

## 免责声明

我不对您使用 Qrip 的方式负责。使用 Qrip 即表示您同意 Qobuz API 的条款与条件。
