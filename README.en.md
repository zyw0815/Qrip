[中文](README.md) | **English**

<div align="center">

<img src="img/icon.png" alt="Qrip" width="160" />

**Lossless music downloads from Qobuz and Apple Music, on Windows and macOS.**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg?branch=develop)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#license)

[Download](#download) · [Features](#features) · [Screenshot](#screenshot) · [Getting started](#getting-started) · [Community](#community-and-feedback) · [Development](#development)

</div>

## Download

[**Download the latest release**](https://github.com/zyw0815/Qrip/releases/latest) · [What's new in 1.4.0](docs/releases/v1.4.0.md#whats-new)

| Platform | Installer | Qobuz | Apple Music |
| --- | --- | --- | --- |
| Windows x64 | `.exe` | Windows 10+ | Windows 10 2004 (19041) or later, virtualization enabled |
| Apple silicon Mac | `.dmg` | macOS 11+ | macOS 13+ |

Install 1.4.0 manually when upgrading from an older version. After that, use **Settings → About** to check for updates or turn off startup checks. Qrip waits for downloads and verification to finish before restarting.

## Features

- **Find music:** Search or paste a link. Click an artist's name to browse releases, sort by date and select multiple titles.
- **Manage downloads:** Download 1–5 tracks at a time within an album or playlist. Adjust the limit while downloading. Unavailable tracks are listed separately.
- **Choose quality:** Up to 24-bit / 192 kHz when available, without upsampling. Apple Music supports ALAC, AAC and lossless conversion to FLAC.
- **Organize your library:** Customize folders, filenames, tags and covers. Multi-disc albums are grouped by disc. `{track}` defaults to `01`, `02` and so on.

## Screenshot

![Apple Music search in Qrip's dark theme](img/screenshot.png)

## Getting started

Keep music outside the application folder. On Windows, pick an empty folder on first install; upgrades reuse it. On Mac, drag Qrip to Applications before opening it.

### Qobuz

Choose **Sign in with Qobuz** and sign in through the pop-up. Token sign-in also requires the numeric user ID for the same account.

### Apple Music

1. Select Apple Music and follow the setup prompts. Windows may ask for permission to install WSL and restart the computer.
2. Download the **Apple Music 3.6.0-beta (build 1109)** APK/APKM from [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/) and import it in Qrip.
3. Sign in with an active subscription, complete verification, then search or paste a link. Skip these steps if you only use Qobuz.

## Community and feedback

Check [Troubleshooting](docs/troubleshooting.md) first. When [opening an issue](https://github.com/zyw0815/Qrip/issues), include the app version, OS and steps to reproduce. You can export safe diagnostics in **Settings → Environment**. Review the report before sharing it. Never share passwords, verification codes or tokens.

<details>
<summary>Join the QQ group: 1018919154</summary>

<img src="img/qq-group.png" alt="Qrip QQ community QR code" width="280" />

</details>

## Development

[Build and test](docs/development/building.md#english) · [Install and uninstall](docs/development/windows-installation-validation.md) · [Updates and recovery](docs/development/public-updates.md#english) · [Acknowledgments](docs/ACKNOWLEDGMENTS.md)

## License


Qrip is released under the [GNU General Public License v3.0](LICENSE).

Qrip vendors the [streamrip](https://github.com/nathom/streamrip) core library (in `streamrip/`), which is also GPL-3.0 licensed — see `streamrip/LICENSE`.

Apple Music support is built on [Gamdl](https://github.com/glomatico/gamdl) and [Wrapper v2](https://github.com/glomatico/wrapper-v2), with Qrip providing the desktop integration and local runtime management.

## Disclaimer

I will not be responsible for how you use Qrip. By using Qrip, you agree to the terms and conditions of the Qobuz's API.
