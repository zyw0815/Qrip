[Back to README](../README.en.md) · [中文](troubleshooting.zh-CN.md)

# Troubleshooting

## Setup and runtime

- **Installer page will not open**: downloads use your own browser and network settings. Try another browser or check your network/proxy, then return to Qrip and **Import Apple installer**. Getting the installer does not require running Qrip as administrator.

- **Windows environment not ready:** use **Recheck environment** or explicitly authorize component repair. Installation selects a compatible stable WSL version and keeps an existing working one. Slow checks run in the background. If repair finishes but WSL still does not respond, save your work and restart Windows before retrying; export safe diagnostics if it persists. Existing data is preserved when safe recovery cannot be established.

- **Runtime component download failed:** Retry or select **Download in browser**. Do not run the downloaded file. Choose **Import and verify file** in Qrip, then continue setup. If Windows explicitly requests the WSL optional feature, Qrip asks to enable just that feature. If Windows cannot recognize a required feature, repair or update Windows using an official Microsoft image first.

- **Apple Music startup stalls on Mac:** initial setup can take up to 20 minutes. Open **Manage Apple Music environment** from the startup screen to check progress, stop preparation or export diagnostics. Qrip first restarts the managed environment and checks it again. If a specific local fault persists and all safety checks pass, Qrip tries one reinstall in place. After stopping preparation, you can also select **Check whether replacement is available**. Reinstallation removes the old environment and its saved Apple Music sign-in. Sign in again afterward; downloaded music, settings and Qobuz are kept.

- **System security prompt:** Mac builds use an ad-hoc signature rather than notarization; Windows installers are unsigned. Use a trusted download and review the OS prompt; if the backend is quarantined, check the security software's report rather than disabling protection globally.

## Sign-in and recovery

- **Saved Apple Music sign-in has not returned:** allow the scheduled retry or choose **Restore saved sign-in**; do not enter your account again first. If it keeps happening, export safe diagnostics before retrying manually so the automatic restoration failure can be investigated.

- **The Qobuz window closed but sign-in failed:** open the error details to see whether the network, account or playback check failed. For a playback check returning 403, try playing a full track in the official app with the same account. Export safe diagnostics and share `Qrip-Qobuz-diagnostics.json`, not a token or raw logs.

- **Apple Music sign-in fails:** expand the details to distinguish native authentication, verification and session validation. For connection errors, choose **Check sign-in connection** to compare this computer and the running environment, then export safe diagnostics. The check sends no account, password or verification code. If phone sign-in fails, try the associated email address.

- **Apple Music session expired / service busy:** restore saved sign-in directly in Settings when requested; busy reads wait automatically. Export diagnostics if it recurs: busy and session events survive reopening.

## Downloads and files

- **Repeated Apple Music errors:** If two consecutive tracks fail with 502 or 504 on the same local service operation, Qrip keeps completed tracks and pauses upcoming Apple Music tasks. Retry one task first, then select **Resume affected tasks**. If the local service is already signed in, choose **Reconnect existing account** without signing out.

- **Apple Music path too long on Windows:** Qrip shortens long artist, album and song names first. If the path still does not fit, choose a shorter download folder (such as `D:\Qrip`) or simplify the naming template.

- **Download fails:** expand the failed track and choose **Copy safe error report**. It includes the failed step, source/file specifications and available request service, operation, HTTP status and local-service error codes. Send the report with your app version when [opening an issue](https://github.com/zyw0815/Qrip/issues).

- **Files remain after clearing downloads:** expand the retained record's reason, close apps using the files or check permissions, then retry. Modified/replaced files and other files in shared folders are preserved. Uncheck **Delete files too** to remove only the record; the configured download root is never removed.

## App updates

**No update prompt:** Install 1.4.0 manually if you are upgrading from 1.3.5 or earlier. Use Settings → About to check again or turn off startup checks. Finish or cancel paused tasks and wait for sign-in or setup to finish. If installation fails, quit Qrip and see [update recovery](development/public-updates.md#english).
