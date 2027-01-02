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

[**下载最新版**](https://github.com/zyw0815/Qrip/releases/latest) · [1.4.0 更新内容](docs/releases/v1.4.0.md#更新内容)

| 平台 | 安装包 | Qobuz | Apple Music |
| --- | --- | --- | --- |
| Windows x64 | `.exe` | Windows 10+ | Windows 10 2004（19041）或更高版本，需开启虚拟化 |
| Apple 芯片 Mac | `.dmg` | macOS 11+ | macOS 13+ |

从旧版升级到 1.4.0 请手动安装一次。之后可在 **设置 → 关于** 检查更新或关闭启动检查。更新会等下载和校验结束，再重启 Qrip。

## 主要功能

- **找音乐**：搜索或粘贴链接，点击歌手名浏览作品，按发行时间排序并批量选择。
- **管理下载**：同一专辑或歌单可并行下载 1–5 首，随时调整。不可播放的曲目单独列出，其余歌曲照常下载。
- **选择音质**：最高 24-bit / 192 kHz，取决于音源，不升采样。Apple Music 支持 ALAC、AAC 和无损转换为 FLAC。
- **整理曲库**：自定义文件夹、文件名、标签和封面。多碟专辑按碟归档，`{track}` 默认显示为 `01`、`02`。

## 截图

![Qrip 深色外观下的 Apple Music 搜索界面](img/screenshot.png)

## 开始使用

音乐目录请选在程序安装目录之外。Windows 首次安装可选空文件夹，升级沿用原路径。Mac 请将 Qrip 拖到“应用程序”后打开。

### Qobuz

点击“登录 Qobuz”，在弹窗中登录即可。使用 Token 时，还要填写同一账号的数字用户 ID。

### Apple Music

1. 选择 Apple Music，按提示准备运行环境。Windows 可能需要授权安装 WSL 并重启电脑。
2. 从 [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/) 下载 **Apple Music 3.6.0-beta（build 1109）** 的 APK/APKM，回到 Qrip 导入。
3. 使用有有效订阅的账号登录，完成验证后即可搜索或粘贴链接下载。只使用 Qobuz 可跳过以上步骤。

## 交流与反馈

遇到问题先看[常见问题](docs/troubleshooting.zh-CN.md)。[提交 issue](https://github.com/zyw0815/Qrip/issues) 时请附版本、系统和复现步骤。可在 **设置 → 环境** 导出脱敏诊断，分享前请检查内容，切勿发送密码、验证码或令牌。

<details>
<summary>加入 QQ 交流群：1018919154</summary>

<img src="img/qq-group.png" alt="Qrip 用户交流 QQ 群二维码" width="280" />

</details>

## 开发

[构建与测试](docs/development/building.md#中文) · [安装与卸载](docs/development/windows-installation-validation.md) · [更新与恢复](docs/development/public-updates.md#中文) · [鸣谢](docs/ACKNOWLEDGMENTS.md)

## 许可证


Qrip 以 [GNU General Public License v3.0](LICENSE) 发布。

Qrip vendor 了 [streamrip](https://github.com/nathom/streamrip) 核心库(位于 `streamrip/`),同样是 GPL-3.0 许可证——见 `streamrip/LICENSE`。

Apple Music 支持基于 [Gamdl](https://github.com/glomatico/gamdl) 和 [Wrapper v2](https://github.com/glomatico/wrapper-v2) 实现，Qrip 负责桌面集成与本地运行环境管理。

## 免责声明

我不对您使用 Qrip 的方式负责。使用 Qrip 即表示您同意 Qobuz API 的条款与条件。
