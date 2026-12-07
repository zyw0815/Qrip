# Post-authentication session validation — issue #122

Developed on `yiwei-zhang/installer-recovery`. The maintainer accepted the reporting user's recovery on 2026-12-07 and approved merging to `develop` and closing #122. This is not a main merge or release.

## Feedback and source trace

The 08a55c5 diagnostic build reported an otherwise ready Windows x64 runtime and manual login failure `HTTP 502 / session_validation_failed`. The pinned Wrapper source emits that code **after** `AuthenticateFlow` returned its successful response type, while validating the storefront, signed API-token response, device GUID or music-token response. The local daemon maps native errors to 502; that number is not Apple's upstream HTTP status.

The initial report did not identify which validation operation failed. A working official application/web login does not exercise the same native token endpoints. Reinstalling WSL, removing the guest or repeatedly re-entering the password is not a targeted remedy.

## Change

- Rebuild only the Windows Android x86_64 worker from Wrapper `c87379dc611e48d92d7dbd55d70ec337b0b12dab`, plus the checked-in `vendor/windows-native/session-validation.patch`. Daemon, launcher, CA and macOS native assets retain their previous bytes.
- Fixed validation codes identify storefront/GUID absence, API-token versus music-token requests, missing responses, missing/invalid bodies, non-object JSON and missing tokens. No URL, response text, account, credential, code, GUID or token value is returned.
- Retry only the API-token **GET**, once after 500 ms, for native request failure or missing response. Do not retry authentication, 2FA, malformed bodies, missing tokens or the music-token POST. Persistent failure still fails normally; it cannot produce a false authenticated state.
- Classify legacy `session_validation_failed` as post-authentication validation too. Show translated substep/reason when available; keep the fixed service code and explicitly label local HTTP status. Backend, renderer and Electron independently filter the report.
- During normal owned Windows preparation, compare the actual guest worker hash to the bundled pin. A healthy old worker cannot short-circuit the upgrade. Verify the full install payload before stopping the owned service, install public resources while preserving account `data/`, then require a native handshake. Do not reimport/unregister the guest, change shared WSL defaults, or restart the whole WSL system. If an existing worker is waiting for verification, defer the update until that continuation finishes.

## Rebuild and distribution

`scripts/build-windows-native-worker.sh` describes the isolated rebuild from a pristine source checkout, fixed NDK r23b and locally supplied, profile-verified x86_64 libc++. That link-time library is dynamically referenced, not embedded or distributed. The public archive contains the new worker, original daemon/launcher/CA, source patch, licenses and build provenance only. Project/dependency/NDK paths are mapped before compilation; debug sections are stripped.

The runtime downloader uses a fixed source commit and archive SHA256/size. Staging checks each allowlisted file and architecture, and rejects extras. The existing Windows NSIS CI audits the actual installed payload and its frozen backend.

## Verification and acceptance

Local native tests cover response bounds/JSON categories, one-shot GET recovery, persistent failure, no POST replay and no authentication replay. Python lifecycle tests cover replacing a healthy old worker, current-build no-op, ownership rejection and preserving a pending 2FA continuation. Frontend/Electron tests cover both languages, detailed validation export and rejection of untrusted fields. Both native CI platforms passed backend 461, desktop 66 and frontend 104 tests, with no skips, at `c1c55c6`; the actual Windows NSIS payload was also audited. [CI evidence](https://github.com/zyw0815/Qrip/actions/runs/47776857021).

The initial local tests used controlled failures, separate from the later reporting-user feedback. The normal upgrade test package `Qrip-Windows-Login-Test-1.2.1-c1c55c6.zip` included a Chinese TXT guide. Its returned diagnostic narrowed the failure to `session_validation_music_token_missing`: the music-token response did not contain a valid token.

The user then reported that the official Windows Apple Music application could not play subscription music either. After restarting that application, official playback recovered; retrying Qrip sign-in succeeded and the supplied screenshot showed a download in progress. The account used a one-month trial. This sequence does not establish whether an entitlement/session refresh or a transient service recovery caused the change, and it is not a completed audio-integrity download test. On 2026-12-07, the maintainer accepted this result and requested merging the existing diagnostic/recovery improvements and closing #122. Do not require the official client to remain running or recommend deleting account data based on this single recovery report.

## Recovery

The #122 follow-up commits are `63e85c6`, `0fd5bdd` and `c1c55c6`; revert them in reverse order for source rollback, or revert the develop merge with its first parent to remove the entire merged recovery branch. Old native input remains reachable at the previous immutable pin. Public-resource repair can reinstall a chosen known-good worker without removing account data. Do not delete user settings, private libraries, sessions or the WSL distribution as a diagnostic shortcut.
