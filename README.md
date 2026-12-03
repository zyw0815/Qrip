**English** | [中文](README.zh-CN.md)

<div align="center">

<img src="img/icon.png" alt="Qrip" width="180" style="border-radius: 24px" />

**A desktop GUI for downloading hi-res music from Qobuz, with Apple Music lossless support in development.**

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

Published Qobuz app requirements:

- Windows 10 or later
- macOS 11.0 or later (Apple Silicon)

> The installer bundles the standalone backend and runs without a separate Python installation.
>
> The macOS app uses an ad-hoc signature. macOS may ask you to approve the app in System Settings, and Windows SmartScreen may show a warning when you open the installer.

> **Development branch:** Apple Music integration is being developed for 1.1.0. The features and setup below describe this branch, not a newly published release. The Apple Music runtime has been validated locally on Apple Silicon with macOS 13 or later; Windows setup and clean-machine installer support are not yet verified.

## Features

- **Sign in with Qobuz**: the app opens a Qobuz login window and captures your auth token automatically — any login method works (Google, Apple, email). Credentials are stored locally and reused until they expire; every login window starts fresh so switching accounts is easy. A paste-a-token fallback is available.
- **Search & browse**: keyword search across albums, tracks and playlists, with covers, quality tags (FLAC bit depth / sample rate), year, label and duration shown up front. Results load more pages on demand.
- **Paste a link**: drop a Qobuz track / album / playlist URL and download it directly.
- **High-res downloads**: the selected quality is an upper limit. Qrip downloads the highest available original quality up to that limit, up to 24-bit / 192 kHz; it does not upsample tracks to match a setting.
- Expand **album and playlist track lists** to browse and download individual tracks.
- **Live progress**: per-item progress bars, speed and queue management on the Downloads tab — pause / resume / delete, with partial files cleaned up when you cancel.
- The Downloads tab shows **file verification and retry status**. Qrip checks FLAC frame integrity and compares track duration with Qobuz metadata when available, then retries failed tracks individually.
- **Next-lossless recovery** retries the same original quality first. Only repeated, independently confirmed damage in a complete original audio version can trigger one automatic step to the next distinct, provider-offered lossless specification. Repeated truncation or ambiguous audio failures require confirmation; network, account, disk and local-processing failures never trigger automatic downgrades. The quality limit in Settings stays unchanged, and successful recovery lists the actual original specifications before and after.
- **No database, no dedup**: available tracks can always be downloaded again; existing files are simply overwritten.
- **Sensible defaults**: `{artist} — {album} ({year})` folder layout, `{artist} — {title}` file names, cover embedded in the audio files.
- **Naming templates**: pick from presets or assemble your own from tokens, with a live preview.
- **Cover art options**: embed in audio files, optionally save `cover.jpg` separately.
- **Rich metadata**: preserve Qobuz's track copyright, performer credits, producer, label, UPC, release type and content rating when supplied, alongside the usual tags and cover art.
- **Backend recovery**: reopening the app focuses the existing window; unexpected backend exits are detected and retried, with clear diagnostics if recovery fails. Re-add unfinished downloads after a backend restart.
- **Shared desktop workflow**: Qobuz and Apple Music use the same Search, Downloads and Settings screens, one serial queue, and common download-folder, naming-template and artwork options. Source labels keep the services distinct.

### Apple Music development integration (unreleased)

- **Account and verification**: connect an Apple Account with an active Apple Music subscription, complete verification in the app, and restore the locally saved session later. Qobuz and Apple Music accounts are managed separately.
- **Search and links**: search songs, albums and playlists, load more results, open Apple Music links, expand collections and queue individual tracks or a whole collection. Exact bit depth and sample rate are shown from downloaded files rather than inferred from a catalog badge.
- **Source quality on demand**: select **Check highest quality** on an Apple Music album or playlist to inspect its original stream specifications. Searching or expanding a collection does not start these checks. Cached results are reused, and downloads work without checking first. Qobuz continues showing catalog specifications automatically.
- **Lossless only**: downloads keep ALAC in M4A by default. The Apple Music **Convert to FLAC** switch performs lossless conversion; Qrip does not fall back to AAC. Quality limits are 16-bit / 44.1 kHz, 24-bit / 96 kHz, or 24-bit / 192 kHz, depending on the original streams available for each track.
- **Per-service settings**: Qobuz settings appear only while a Qobuz account is signed in; Apple Music quality and FLAC settings appear only while an Apple Music account is signed in. Folder, naming and artwork settings are shared.
- **Verification and recovery**: the Apple Music provider checks the actual lossless codec, quality limit and duration, fully decodes the audio, checks PCM equivalence when converting to FLAC, and retries individual failures. Both platforms show per-file verified specifications and use the same conservative next-lossless policy. Apple audio with unresolved decryption or compatibility ambiguity requires confirmation, not an automatic downgrade. Recovery selects an existing native lossless version; it never resamples, changes bit depth locally or falls back to AAC/MP3.
- **No-terminal setup UI**: environment checking, preparation/repair, compatible runtime-bundle import, Apple installer import, and safe diagnostics are available in the app. The language chosen on the login page also controls this setup flow and native dialogs. Read [Apple Music first use](#apple-music-first-use) for the current prerequisites.


### What's new in 1.0.0

- **Appearance** in Settings offers **System**, **Light**, and **Dark**. Qrip follows the system by default. The glass interface has an animated background and a light that travels around a card as the pointer enters it. The effects follow the system’s reduced-motion setting.
- **Search filters** refresh the current results when selected. Settings menus match the current theme and support keyboard navigation.
- **Download badge** counts active and queued tasks together. The tooltip shows the two counts separately.
- **Album and playlist track lists** show a loading indicator, animate when opened or closed, and offer a retry if loading fails.
- **Download animations** give the same feedback when you queue a whole album or playlist, a track from search or a pasted link, or a track inside an expanded list. After the task enters the queue, an icon flies from the clicked button to the Downloads tab. The animation respects the system’s reduced-motion setting.
- **Empty Downloads view** fills the available height and aligns with the main navigation and Settings.

## Apple Music first use

This development integration runs locally: no Docker installation or remote Wrapper server is required. Apple Music uses a small isolated Linux environment managed through Lima alongside the normal Qrip backend.

1. Open Qrip, choose your language and select **Apple Music**. Existing Qobuz users can add it from **Settings → Account**.
2. Choose **Prepare / repair environment**. The wizard checks for a compatible runtime and shows its real status. If files are missing, use the native file pickers to import a compatible Qrip runtime bundle and the required **Apple Music 3.6.0-beta, build 1109** APK/APKM.
3. Once the environment reports ready, restore an existing sign-in or enter your Apple Account and password, then complete the verification requested by Apple. Phone accounts need the international country code without spaces.
4. Search or paste a link, check the Apple Music quality/FLAC settings if desired, and add a download. Later launches can restore the local session.

**Current limits:** local validation covers this Apple Silicon Mac; the Lima VZ route requires macOS 13+. A missing or incompatible runtime is reported as such; importing files alone is not treated as successful startup. A complete fresh-machine installer flow and Windows runtime support still require validation. This branch is not a promise that every published installer already supports Apple Music.

**Private components:** Apple libraries are extracted and verified locally from the installer supplied by the user. They are not included in this repository or public runtime bundles. Do not publish Apple installers, extracted Apple libraries, session state, credentials or private runtime images without the necessary rights. The open-source Wrapper code and third-party runtime components retain their own licenses and notices.

## Screenshots

![Qrip search results in Dark appearance](img/screenshot.png)

## Build from source

> Most users should just grab a packaged build from [Download](#download). This section is for running / packaging from source.

Requires Python 3.10+ and Node.js 20+. Building the backend needs FFmpeg and ffprobe; installed builds bundle both for audio verification, conversion and original-packet evidence. The Apple Music route additionally needs a compatible local Linux runtime.

Backend dependencies:

```bash
pip install -r python/requirements-build.txt
```

This installs the Qobuz backend dependencies and the pinned Gamdl Apple Music provider. For development, set `QRIP_PYTHON` to the Python interpreter where these dependencies are installed if the default development interpreter is not available.

Frontend dependencies:

```bash
npm install
```

Run in development (Electron + Vite + FastAPI):

```bash
npm run electron:dev
```

Install PyInstaller and build the standalone backend binary. `npm run build:backend` uses `scripts/build-backend.py`; the build includes FFmpeg from `QRIP_FFMPEG` or the build machine's `PATH`. Point `QRIP_FFMPEG` at a compatible FFmpeg executable when it is not on `PATH`. Native tools must match the target operating system and architecture.

```bash
pip install pyinstaller
npm run build:backend
```

Package the app (electron-builder — run on macOS for a `.dmg`, on Windows for an `.exe`):

```bash
npm run electron:build
```

The output is placed in the `release/` directory. The packaged desktop backend does not require users to install Python. Apple runtime resources are separate from the ordinary backend bundle: a public build must not silently bundle proprietary Apple libraries or a signed-in private VM image.

PyInstaller requires a native build on each platform. The [Build Installers workflow](.github/workflows/build.yml) runs when a `v*` tag is pushed or when triggered manually from the Actions tab. It runs the backend and Electron tests on each platform, builds the Apple Silicon `.dmg` on macOS and the `.exe` installer on Windows, and uploads the packages as GitHub Actions artifacts. The installers are added to GitHub Releases in a separate publishing step.

## Architecture

Qrip keeps the Electron UI, local business backend and provider engines separate:

```text
Electron desktop
├─ React + TypeScript: Login / Search / Downloads / Settings
└─ FastAPI child process: authenticated loopback HTTP API
   ├─ Shared serial queue, settings, naming and artwork
   ├─ Qobuz adapter → vendored streamrip → Qobuz
   └─ Apple Music adapter → Gamdl → Apple Music
      └─ Runtime manager → local Lima Linux VM → Wrapper
```

Highlights:

- **Desktop lifecycle**: Electron starts the standalone backend, provides native file dialogs, and passes a per-launch local API token through its narrow preload interface. The renderer never loads Python or accesses runtime credentials directly.
- **Qobuz token capture**: the OAuth window uses a fresh in-memory session every time. `webRequest` captures the `X-User-Auth-Token` header sent by the Qobuz player after sign-in. The locally modified vendored streamrip implementation is preserved.
- **Apple Music sidecar**: Wrapper runs inside the local Linux environment for Apple authentication and playback/decryption contexts. Gamdl runs in the host backend for media transfer and audio handling. The service binds only to loopback; it is not a hosted cloud backend.
- **Real progress and controls**: Qobuz progress polls the files written by the current task; the patched transfer callback handles pause/resume/cancel. Apple Music reports actual stream bytes and segment progress, stages and verifies output before atomic publication, and exposes the same queue controls. Unknown byte totals are not invented.
- **Serial downloads**: both adapters share one active queue item at a time. This preserves streamrip's module-level progress and cancellation assumptions while allowing tasks from both platforms to be queued together.
- **Owned runtime cleanup**: the runtime manager checks readiness and only stops VM/services it started; an already-running external local runtime remains caller-owned. Passwords and verification codes are not written to application logs or settings.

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

### Apple Music environment is not ready

Open the Apple Music sign-in/setup panel and choose **Prepare / repair environment**. Use **Import runtime bundle** and **Import Apple installer** when requested; the importer verifies the supported build and architecture. If the wizard still reports missing or unsupported components, the installation is not ready for Apple Music. Use **Export safe diagnostics** to save a sanitized report instead of copying account data or raw runtime files. The Qobuz account and workflow remain separate.

## Disclaimer

I will not be responsible for how you use Qrip. By using Qrip, you agree to the terms and conditions of the Qobuz's API.
