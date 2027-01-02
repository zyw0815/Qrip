[中文](README.md) | **English**

<div align="center">

<img src="img/icon.png" alt="Qrip" width="160" />

**张峻豪 · A custom Windows edition of Qrip for Qobuz and Apple Music.**

[![CI](https://github.com/zyw0815/Qrip/actions/workflows/build.yml/badge.svg?branch=junhao)](https://github.com/zyw0815/Qrip/actions/workflows/build.yml)
[![license](https://img.shields.io/badge/license-GPL--3.0-blue)](#license)

[Download](#download) · [Features](#features) · [Screenshot](#screenshot) · [Getting started](#getting-started) · [Community](#community-and-feedback) · [Development](#development)

</div>

## Download

Ask the maintainer for the custom Windows x64 installer (`.exe`). See the [edition notes](docs/junhao.md#windows-edition) for differences. GitHub Releases lists only public builds. Both editions share an installation identity, so installing either one replaces the other.

| Service | Windows x64 |
| --- | --- |
| Qobuz | Windows 10 or later |
| Apple Music | Windows 10 version 2004 or later, or Windows 11, with virtualization enabled and WSL2 support |

> **New in 1.3.5:** Choose the program folder on first install, reuse an existing environment and edit the current naming template without extra spaces around separators. See the [1.3.5 notes](docs/releases/v1.3.5.md#whats-new) and [Windows support notes](docs/development/windows10-experimental.md).

## Features

- **Two services, one app** — separate Qobuz and Apple Music accounts, with shared search, downloads and settings.
- **Search or paste a link** — search artists by default, or switch to albums or playlists. Paste a direct link for individual tracks. Clipboard download reads the clipboard only when clicked and adds the link to the queue.
- **Artist releases** — choose Artists in search, then browse albums and singles / EPs by newest or oldest release date. Select individual releases or all results in the current filter and download the selection. Batch submission waits for the complete release list; releases already queued are skipped.
- **Custom naming** — customize both folder and file templates with artist, album, year, bit depth and sample rate. In filenames, `{track}` uses at least two digits (`01`, `10`, `100`); use `{track:03d}` for alphabetical sorting of 100+ tracks. Sample rates appear as `44.1`, `48`, `192`, etc. Presets use ASCII `-`; only exact legacy presets are migrated, leaving custom text and existing files unchanged. Qobuz quality fields use catalog specifications; Apple Music uses verified download specifications.
- **Download queue controls** — stop or start active and queued downloads, or retry failed tasks at their original quality. **Delete all** cancels unfinished downloads and removes failed tasks and their incomplete files. Completed audio and its history are kept. These controls cover both artist selections and individual downloads.
- **Original audio quality** — up to 24-bit / 192 kHz where available. The quality setting is a ceiling, not an upsampling target. Apple Music prefers ALAC, with optional lossless FLAC conversion, and uses original AAC/M4A if no ALAC fits the limit. AAC can also be selected as the ceiling; download failures never trigger an AAC downgrade.
- **Quality information** — Qobuz specifications and identifiable Apple Music AAC badges appear from catalog data. Apple Music's highest-quality lookup reads ALAC initialization parameters without downloading the full song; unavailable parameters remain unconfirmed rather than inferred from group names.
- **Parallel downloads** — Qobuz and Apple Music share a selectable limit of 1–5 tracks (default: 1). Tracks within one album or playlist can overlap; collection queue items remain sequential. Saving a higher limit opens slots immediately; lowering it lets tracks already started finish before admitting more.
- **Failure history** — View, copy or clear the last 32 redacted summaries in Downloads. Each includes elapsed time, parallelism and up to eight recent errors. Clearing history leaves music and current failed tasks untouched.
- **Download controls and verification** — progress, speed, pause/resume, cancel and retry, with per-file verification. Network failures do not automatically lower audio quality. If the same Qobuz FLAC source cuts off early three times, Qrip may ask if you want to retry just that track at the next available lower quality. Your global setting stays the same.
- **Apple Music tags** — prefer catalog text and the primary album genre, using playback metadata to fill gaps. Keep song and album IDs and omit lyrics, comments, title sort and composer sort fields.
- **Album organization** — use the selected edition’s release year and retain individual song dates. All discs share a folder. The default filename starts with a two-digit disc and track number, e.g. `01-04 湘女多情`. Existing files are not renamed.
- **External artwork** — save the original as `cover.jpg` and a smaller image named after the UPC. Images within the size limit need only the UPC file. Without a valid UPC, only the original is saved. Embedded artwork is configured separately.
- **English, Chinese and themes** — choose Mint (default) or Pink. Both support system, light and dark appearance.

## Screenshot

This public-edition screenshot illustrates the layout. The custom edition uses the name 张峻豪 and Mint or Pink themes.

![Qrip public-edition search](img/screenshot.png)

## Getting started

On a new Windows installation, you can choose an empty folder on another local drive. Upgrades reuse the existing location. This moves only the program. Accounts and runtime data stay in your user profile. Choose a separate music folder in Settings. [Installation and removal](docs/development/windows-installation-validation.md)

The folder and file name editors start with the current template. Separators insert exactly the character shown. Use **␣** to add a space.

### Qobuz

Sign in to your Qobuz account, then search or paste a Qobuz link. Choose a download folder and quality limit in **Settings** if needed. Access depends on your account and the service's catalog. On later launches, Qrip checks the saved sign-in and retries temporary network failures a limited number of times in the background. You can also restore it manually. Token sign-in requires the numeric user ID for the same Qobuz account.

### Apple Music

1. Choose **Apple Music**. On Windows, follow **Prepare** to install or repair required Windows components; approve UAC and restart/reopen Qrip if requested. Hardware virtualization must be enabled.
2. Choose **Open Apple Music download page** and download the specified **3.6.0-beta (build 1109)** APK/APKM from [APKMirror](https://www.apkmirror.com/apk/apple/apple-music/apple-music-3-6-0-beta-release/apple-music-3-6-0-beta-4-android-apk-download/) in your own browser. Return to Qrip, choose **Import Apple installer**, then **Continue preparing environment** after verification. Downloads are not imported automatically; an already imported installer does not need downloading again.
3. Once the environment is ready, sign in with an active Apple Music subscription and complete verification. Phone accounts need the country code, such as `+86`, without spaces.
4. Search or paste an Apple Music link and download. In Settings, choose a quality ceiling or enable **Convert Apple Music downloads to FLAC** for ALAC. Selecting AAC turns off and disables FLAC conversion; original AAC stays in M4A.
5. Later launches restore the saved session. After temporary startup or connection failures, Qrip keeps retrying in the background with a cooldown. You can also choose **Restore saved sign-in** without entering your account again. If Apple explicitly requires fresh verification, follow the sign-in prompt.

Windows uses WSL2 with Ubuntu. Images are fetched on first creation, with resumable downloads, automatic failover and verified manual import. Working installations are reused even when a newer image is available. Qobuz alone needs no Apple Music setup. Apple installers are not bundled or mirrored; the guided third-party download may require manual interaction. Runtime/session data stays on your computer. Do not share Apple packages, extracted libraries or account/session files.

## Community and feedback

Join the Qrip QQ group **1018919154** to discuss usage, ask questions, report bugs and suggest features. Scan the QR code below with QQ, or search for the group number in QQ.

When reporting a problem, include your Qrip version, operating system, steps to reproduce and an error screenshot or safe diagnostic report. You can also [open a GitHub issue](https://github.com/zyw0815/Qrip/issues) for tracking. Do not share passwords, verification codes or account/session files.

Choose **Settings → Environment → Export safe diagnostics** to save `Qrip-diagnostics.json`. It includes the app version, backend status and available music service diagnostics, even if you only use Qobuz. The file stays on your device. Review it before sharing.

<img src="img/qq-group.png" alt="Qrip QQ community group QR code — group 1018919154" width="320" />

## Development

Electron + React/TypeScript + FastAPI. Qobuz uses the locally modified vendored **streamrip**; Apple Music uses **Gamdl + Wrapper**. Both services share one serial download queue.

See the [build and architecture guide](docs/development/building.md) for setup and tests. Pushes to `junhao` run Windows checks only. The maintainer starts the branch workflow manually when an installer is requested. See the [edition notes](docs/junhao.md#windows-edition) and [Windows packaging checks](docs/development/windows-ci-packaging-validation.md).

Build configuration lives in `config/`, with all three test layers in `tests/`; run `npm test`. See the [repository layout](docs/development/building.md#repository-layout).

## Troubleshooting

- **Installer page will not open**: downloads use your own browser and network settings. Try another browser or check your network/proxy, then return to Qrip and **Import Apple installer**. Getting the installer does not require running Qrip as administrator.
- **Windows environment not ready:** use **Recheck environment** or explicitly authorize component repair. Installation selects a compatible stable WSL version and keeps an existing working one. Slow checks run in the background. If repair finishes but WSL still does not respond, save your work and restart Windows before retrying; export safe diagnostics if it persists. Existing data is preserved when safe recovery cannot be established.
- **Runtime component download failed:** Retry or select **Download in browser**. Do not run the downloaded file. Choose **Import and verify file** in Qrip, then continue setup. If Windows explicitly requests the WSL optional feature, Qrip asks to enable just that feature. If Windows cannot recognize a required feature, repair or update Windows using an official Microsoft image first.
- **Saved Apple Music sign-in has not returned:** allow the scheduled retry or choose **Restore saved sign-in**; do not enter your account again first. If it keeps happening, export safe diagnostics before retrying manually so the automatic restoration failure can be investigated.
- **The Qobuz window closed but sign-in failed:** open the error details to see whether the network, account or playback check failed. For a playback check returning 403, try playing a full track in the official app with the same account. Export safe diagnostics and share `Qrip-Qobuz-diagnostics.json`, not a token or raw logs.
- **Apple Music sign-in fails:** expand the details to distinguish native authentication, verification and session validation. For connection errors, choose **Check sign-in connection** to compare this computer and the running environment, then export safe diagnostics. The check sends no account, password or verification code. If phone sign-in fails, try the associated email address.
- **Repeated Apple Music errors:** If two consecutive tracks fail with 502 or 504 on the same local service operation, Qrip keeps completed tracks and pauses upcoming Apple Music tasks. Retry one task first, then select **Resume affected tasks**. If the local service is already signed in, choose **Reconnect existing account** without signing out.
- **Apple Music session expired / service busy:** restore saved sign-in directly in Settings when requested; busy reads wait automatically. Export diagnostics if it recurs: busy and session events survive reopening.
- **Apple Music path too long on Windows:** Qrip shortens long artist, album and song names first. If the path still does not fit, choose a shorter download folder (such as `D:\Qrip`) or simplify the naming template.
- **Download fails:** expand the failed track and choose **Copy safe error report**. It includes the failed step, source/file specifications and available request service, operation, HTTP status and local-service error codes. Send the report with your app version when [opening an issue](https://github.com/zyw0815/Qrip/issues).
- **Files remain after clearing downloads:** expand the retained record's reason, close apps using the files or check permissions, then retry. Modified/replaced files and other files in shared folders are preserved. Uncheck **Delete files too** to remove only the record; the configured download root is never removed.
- **System security prompt:** Windows installers are unsigned. Confirm the source with the maintainer and review system prompts. If the backend is quarantined, check the security software report instead of disabling protection globally.

See [Acknowledgments](docs/ACKNOWLEDGMENTS.md) for upstream project credits.

## License


Qrip is released under the [GNU General Public License v3.0](LICENSE).

Qrip vendors the [streamrip](https://github.com/nathom/streamrip) core library (in `streamrip/`), which is also GPL-3.0 licensed — see `streamrip/LICENSE`.

Apple Music support is built on [Gamdl](https://github.com/glomatico/gamdl) and [Wrapper v2](https://github.com/glomatico/wrapper-v2), with Qrip providing the desktop integration and local runtime management.

## Disclaimer

I will not be responsible for how you use Qrip. By using Qrip, you agree to the terms and conditions of the Qobuz's API.
