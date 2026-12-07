**English** | [中文](README.zh-CN.md)

<div align="center">

<img src="img/icon.png" alt="Qrip" width="160" />

**Lossless music downloads from Qobuz and Apple Music, on Windows and macOS.**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg?branch=develop)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#license)

[Download](#download) · [Features](#features) · [Screenshot](#screenshot) · [Getting started](#getting-started) · [Development](#development)

</div>

## Download

Get a packaged app from [GitHub Releases](https://github.com/zyw0815/Qrip/releases/latest): **`.exe` for Windows**, **`.dmg` for Apple Silicon Macs**. No separate Python, Node.js or Docker installation is needed.

| Service | Windows | macOS |
| --- | --- | --- |
| Qobuz | Windows 10+ · x64 | macOS 11+ · Apple Silicon |
| Apple Music | Windows 11 · x64 | macOS 13+ · Apple Silicon |

## Features

- **Two services, one app** — separate Qobuz and Apple Music accounts, with shared search, downloads and settings.
- **Search or paste a link** — browse songs, albums and playlists; download a whole collection or selected tracks.
- **Original audio quality** — up to 24-bit / 192 kHz where available. The quality setting is a ceiling, not an upsampling target. Apple Music prefers ALAC, with optional lossless FLAC conversion, and uses original AAC/M4A if no ALAC fits the limit. AAC can also be selected as the ceiling; download failures never trigger an AAC downgrade.
- **Quality information** — Qobuz specifications and identifiable Apple Music AAC badges appear from catalog data; Apple Music albums and playlists offer an explicit highest-quality lookup.
- **Download controls and verification** — progress, speed, pause/resume, cancel and retry, with per-file verification. Network failures do not automatically lower audio quality.
- **Your library, your layout** — shared folders, naming templates, metadata and cover art. Clearing downloads can remove their files and empty collection folders; failed deletions keep a retryable record.
- **English and Chinese** — system, light and dark appearance, with guided Apple Music environment preparation and repair.

## Screenshot

![Qrip searching Apple Music in dark appearance](img/screenshot.png)

## Getting started

### Qobuz

Sign in to your Qobuz account, then search or paste a Qobuz link. Choose a download folder and quality limit in **Settings** if needed. Access depends on your account and the service's catalog.

### Apple Music

1. Choose **Apple Music**. On Windows, follow **Prepare** to install or repair required Windows components; approve UAC and restart/reopen Qrip if requested. Hardware virtualization must be enabled.
2. Choose **Get installer & prepare**. Qrip opens the specified Apple Music installer page on [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/); complete any website verification and download there. Qrip then verifies, imports and prepares it automatically. An existing compatible APK/APKM can also be imported.
3. Once the environment is ready, sign in with an active Apple Music subscription and complete verification. Phone accounts need the country code, such as `+86`, without spaces.
4. Search or paste an Apple Music link and download. In Settings, choose a quality ceiling or enable **Convert Apple Music downloads to FLAC** for ALAC. Selecting AAC turns off and disables FLAC conversion; original AAC stays in M4A.
5. Later launches restore the saved session and retry temporary connection problems. Wait for restoration to finish before signing in again; if Apple requires fresh verification, follow the sign-in prompt.

Qrip manages a local Linux environment through Lima on Mac or a dedicated WSL2 distribution on Windows. Apple installers are not bundled or mirrored; the guided third-party download may require manual interaction. Runtime/session data stays on your computer. Do not share Apple packages, extracted libraries or account/session files.

## Development

Electron + React/TypeScript + FastAPI. Qobuz uses the locally modified vendored **streamrip**; Apple Music uses **Gamdl + Wrapper**. Both services share one serial download queue.

See the [build and architecture guide](docs/development/building.md) for setup, tests, packaging and runtime resources. Real installer validation and remaining clean-system checks are recorded for [Mac](docs/development/macos-ci-runtime-validation.md) and [Windows](docs/development/windows-ci-packaging-validation.md).

## Troubleshooting

- **Installer page fails:** retry the installer page, or choose **Download with system browser**, then return and **Import Apple installer**. Error details and safe diagnostics distinguish page, proxy, certificate, process and local-file failures. On Windows, fully quit/reopen first; save your work before trying a restart. Only for an access/permission error, a trusted installed copy can be tested once with **Run as administrator**; ordinary use does not require elevation.
- **Environment not ready:** use **Prepare / repair** in the Apple Music panel. If it still fails, export safe diagnostics and [open an issue](https://github.com/zyw0815/Qrip/issues).
- **Sign-in or download fails:** check network/proxy access, the selected service and your account. For Apple Music, confirm the country code and requested verification step.
- **Files remain after clearing downloads:** expand the retained record's reason, close apps using the files or check permissions, then retry. Modified/replaced files and other files in shared folders are preserved. Uncheck **Delete files too** to remove only the record; the configured download root is never removed.
- **System security prompt:** Mac builds use an ad-hoc signature rather than notarization; Windows installers are unsigned. Use a trusted download and review the OS prompt; if the backend is quarantined, check the security software's report rather than disabling protection globally.

## License


Qrip is released under the [GNU General Public License v3.0](LICENSE).

Qrip vendors the [streamrip](https://github.com/nathom/streamrip) core library (in `streamrip/`), which is also GPL-3.0 licensed — see `streamrip/LICENSE`.

Apple Music support is built on [Gamdl](https://github.com/glomatico/gamdl) and [Wrapper v2](https://github.com/glomatico/wrapper-v2), with Qrip providing the desktop integration and local runtime management.

## Disclaimer

I will not be responsible for how you use Qrip. By using Qrip, you agree to the terms and conditions of the Qobuz's API.
