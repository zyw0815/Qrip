**English** | [中文](README.zh-CN.md)

<div align="center">

<img src="img/icon.png" alt="Qrip" width="180" style="border-radius: 24px" />

**A beautiful desktop GUI for downloading hi-res music from Qobuz — built on top of streamrip.**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![release](https://img.shields.io/github/v/release/zyw0815/Qrip)](https://github.com/zyw0815/Qrip/releases/latest)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#license)

[Download](#download) · [Features](#features) · [Screenshots](#screenshots) · [Build from source](#build-from-source) · [Architecture](#architecture) · [License](#license) · [Disclaimer](#disclaimer)

</div>

---

## Download

Download the installer from the [latest GitHub release](https://github.com/zyw0815/Qrip/releases/latest).

| Platform | Installer filename pattern |
| --- | --- |
| Windows | `Qrip.Setup.<version>.exe` |
| macOS (Apple Silicon) | `Qrip-<version>-arm64.dmg` |

Requirements:

- Windows 10 or later
- macOS 11.0 or later (Apple Silicon)

> The installer bundles the standalone backend and runs without a separate Python installation.
>
> The macOS app uses an ad-hoc signature. macOS may ask you to approve the app in System Settings, and Windows SmartScreen may show a warning when you open the installer.

## Features

- **Sign in with Qobuz**: the app opens a Qobuz login window and captures your auth token automatically — any login method works (Google, Apple, email). Credentials are stored locally and reused until they expire; every login window starts fresh so switching accounts is easy. A paste-a-token fallback is available.
- **Search & browse**: keyword search across albums, tracks and playlists, with covers, quality tags (FLAC bit depth / sample rate), year, label and duration shown up front. Results load more pages on demand.
- **Paste a link**: drop a Qobuz track / album / playlist URL and download it directly.
- **High-res downloads**: up to 24-bit / 192 kHz FLAC, quality configurable in settings.
- Expand **album and playlist track lists** to browse and download individual tracks.
- **Live progress**: per-item progress bars, speed and queue management on the Downloads tab — pause / resume / delete, with partial files cleaned up when you cancel.
- The Downloads tab shows **file verification and retry status**. Qrip checks FLAC frame integrity and compares track duration with Qobuz metadata when available, then retries failed tracks individually.
- **CD-quality recovery** retries a hi-res track at CD quality (FLAC 16-bit / 44.1 kHz) if it repeatedly arrives incomplete at the original quality. Qrip lists tracks that pass verification at CD quality and keeps the original quality of successful tracks.
- **No database, no dedup**: available tracks can always be downloaded again; existing files are simply overwritten.
- **Sensible defaults**: `{artist} — {album} ({year})` folder layout, `{artist} — {title}` file names, cover embedded in the audio files.
- **Naming templates**: pick from presets or assemble your own from tokens, with a live preview.
- **Cover art options**: embed in audio files, optionally save `cover.jpg` separately.
- **Rich metadata**: preserve Qobuz's track copyright, performer credits, producer, label, UPC, release type and content rating when supplied, alongside the usual tags and cover art.
- **Backend recovery**: reopening the app focuses the existing window; unexpected backend exits are detected and retried, with clear diagnostics if recovery fails. Re-add unfinished downloads after a backend restart.
- **Extensible design**: Qobuz-only today, but the architecture keeps the door open for more sources.

### What's new in 1.0.0

- **Appearance** in Settings offers **System**, **Light**, and **Dark**. Qrip follows the system by default. The glass interface has an animated background and a light that travels around a card as the pointer enters it. The effects follow the system’s reduced-motion setting.
- **Search filters** refresh the current results when selected. Settings menus match the current theme and support keyboard navigation.
- **Download badge** counts active and queued tasks together. The tooltip shows the two counts separately.
- **Album and playlist track lists** show a loading indicator, animate when opened or closed, and offer a retry if loading fails.
- **Download animations** give the same feedback when you queue a whole album or playlist, a track from search or a pasted link, or a track inside an expanded list. After the task enters the queue, an icon flies from the clicked button to the Downloads tab. The animation respects the system’s reduced-motion setting.
- **Empty Downloads view** fills the available height and aligns with the main navigation and Settings.

## Screenshots

![Qrip search results in Dark appearance](img/screenshot.png)

![Qrip in Light appearance](img/screenshot-light.png)

## Build from source

> Most users should just grab a packaged build from [Download](#download). This section is for running / packaging from source.

Requires Python 3.10+ and Node.js 20+.

Backend dependencies:

```bash
pip install -r python/requirements-build.txt
```

Frontend dependencies:

```bash
npm install
```

Run in development (Electron + Vite + FastAPI):

```bash
npm run electron:dev
```

Install PyInstaller and build the standalone backend binary.

```bash
pip install pyinstaller
npm run build:backend
```

Package the app (electron-builder — run on macOS for a `.dmg`, on Windows for an `.exe`):

```bash
npm run electron:build
```

The output is placed in the `release/` directory.

PyInstaller requires a native build on each platform. The [Build Installers workflow](.github/workflows/build.yml) runs when a `v*` tag is pushed or when triggered manually from the Actions tab. It runs the backend and Electron tests on each platform, builds the Apple Silicon `.dmg` on macOS and the `.exe` installer on Windows, and uploads the packages as GitHub Actions artifacts. The installers are added to GitHub Releases in a separate publishing step.

## Architecture

Qrip is three layers working together:

```
┌─────────────────────────────────────────┐
│  Electron (desktop shell)               │
│  · window & lifecycle management        │
│  · spawns the backend as a child proc   │
│  · OAuth window + token capture         │
│  · OS integration (file dialogs, links) │
├─────────────────────────────────────────┤
│  React + TypeScript (UI, inside Electron)│
│  · Login / Search / Downloads / Settings│
│  · talks to the backend over HTTP       │
├─────────────────────────────────────────┤
│  FastAPI (backend, localhost:8000)      │
│  · wraps the streamrip core library     │
│  · auth / search / download / config    │
└─────────────────────────────────────────┘
           ↓ calls
   streamrip core (vendored in this repo)
```

Highlights:

- **Token capture**: the OAuth window is created with a fresh in-memory session every time (no remembered accounts), and the `X-User-Auth-Token` header that the Qobuz web player sends after login is intercepted via `webRequest`.
- **Real progress bars**: streamrip's terminal progress bars don't work in a GUI, so Qrip polls the download folder's file sizes to derive progress and speed.
- **Pause / resume / cancel**: streamrip's download loop is a blocking sync loop that the event loop can't interrupt. Qrip monkey-patches it — the real transfer runs in a worker thread, and the chunk callback becomes the control point for pausing (sleeps the transfer thread), resuming and cancelling (raises through, closes file handles cleanly). Cancelling also sweeps away partial files and empty folders.
- **Serial downloads**: one track at a time, matching the streamrip CLI experience.

## License

Qrip is released under the [GNU General Public License v3.0](LICENSE).

Qrip vendors the [streamrip](https://github.com/nathom/streamrip) core library (in `streamrip/`), which is also GPL-3.0 licensed — see `streamrip/LICENSE`.

## Troubleshooting

### Windows: "backend failed to start" / spawn ENOENT (or a crash popup)

Your antivirus (most commonly Windows Defender) quarantined the backend binary — unsigned apps built with PyInstaller are frequently false-flagged. To fix:

1. Open **Windows Security → Virus & threat protection → Protection history**, find `qrip-server.exe` and click **Restore**.
2. Add Qrip's install folder (e.g. `C:\Users\<you>\AppData\Local\Programs\Qrip`) to **Virus & threat protection → Manage settings → Exclusions → Add an exclusion → Folder**.
3. Restart Qrip (reinstall if the file can't be restored).

Backend diagnostics are written to `%APPDATA%\Qrip\backend.log` — attach it when reporting issues.

### Login fails with a network / DNS error (e.g. "Could not contact DNS servers")

The sign-in window needs access to `play.qobuz.com` and the backend needs access to the Qobuz API at `www.qobuz.com`. The backend tries a direct connection first and can fall back to the system proxy. If sign-in fails while using a proxy or VPN, check that both domains are reachable.

## Disclaimer

I will not be responsible for how you use Qrip. By using Qrip, you agree to the terms and conditions of the Qobuz's API.
