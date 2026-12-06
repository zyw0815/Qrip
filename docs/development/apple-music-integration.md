# Apple Music integration / Apple Music 集成

## Current behavior / 当前行为（v1.2.0）

Apple Music is integrated into the shared desktop queue, settings and runtime lifecycle. It supports original ALAC/AAC in M4A and optional ALAC-to-FLAC conversion, with a quality ceiling rather than upsampling. See the [current build and architecture guide](building.md#media-sessions-and-completed-file-cleanup-v120) for quality selection, session recovery, cleanup and test scope; see the README for first-use steps.

Apple Music 已接入公共下载队列、设置及桌面运行环境管理，支持原始 ALAC/AAC 的 M4A 输出及可选的 ALAC 无损转 FLAC；音质选项是上限，不升采样。音源选择、会话恢复、文件清理及测试范围见[当前构建与架构指南](building.md#音频会话与完成文件清理v120)，首次使用步骤见 README。

## Historical integration record / 早期集成记录

The remainder records the pre-v1.1.0 experimental stage. Its plans, counts, lossless-only policy and deferred platform work describe that historical snapshot, not current support or release status. Later Mac/Windows installer records are linked from the current README.

以下保留 v1.1.0 前的实验记录。计划、测试数量、仅无损策略及延期平台工作均属于当时状态，不作为当前功能或发布结论；后续 Mac/Windows 安装包验证见当前 README 链接。

## 现象
Apple Music 无损后端已经单曲实测，但还在独立实验服务，未接入 Qrip 的登录、搜索、公共串行下载队列和设置。普通用户不能使用终端完成配置。

## 根因
现有界面、账号状态和队列默认只有 Qobuz；Apple Music 的 Linux 运行时、会话和 ALAC 输出需要接入相同的桌面生命周期，且不能破坏 streamrip 的串行状态与清理逻辑。

## 实现计划
1. 保留已验证的后端实验与原件，在现有实验分支迭代；不合并、不发版。
2. 增加平台账号、搜索/链接解析、专辑/歌单展开与逐曲下载；接入一个公共串行队列。
3. 接入音质上限、原生 ALAC 与可选 FLAC、公共目录/命名/封面设置与校验。
4. 增加桌面运行环境向导、状态/修复入口和会话恢复；全部界面跟随登录页语言选择。
5. 自动化回归、实际 Apple Music 下载与前端操作验证，最后启动界面等待维护者手测。

## 验收标准
- [ ] 使用者从安装到第一首下载全程不必打开终端；尚未完成的系统/分发前置条件必须直接展示，不能假装成功。
- [x] 登录页语言选择贯穿登录、运行环境向导、错误说明和主界面，中英一致。
- [x] Qobuz 原有功能回归通过，既有凭据/设置得到保留，平台账号分别管理。
- [x] Apple Music 单曲、专辑、歌单搜索/链接解析、分页、展开和单曲选择可用。
- [x] 两平台共用一个串行队列，来源标识不混淆；排队、进度、速度、暂停/继续、取消/清理、失败重试、完成清理可用。
- [x] Apple Music 只下载无损；选择的是最高音质上限，使用原始可用规格，不升采样，不降级 AAC。
- [x] Apple Music 可切换 ALAC/M4A 和 FLAC，PCM 不变；平台设置只在对应账号登录后显示。
- [x] 公共下载目录、目录/文件名模板、封面与标签尽量复用；安全覆盖、文件校验、错误重试有证据。
- [x] 运行时仅绑定本机，凭据不进日志/聊天；退出与重启有管理，缺依赖/系统不支持有可操作提示。
- [ ] 实际下载、解码验证、中英文界面和关键操作有记录；列出延期或未验证项，保留回滚方式。

## 平台与分发
当前只有本机 Apple Silicon/macOS Wrapper 路线实测。Windows/旧系统需要额外验证。Apple 专有运行库不得随公开工件擅自分发；先完成可验证的本地集成与明确的首次使用流程。

## 执行记录 / Execution record

- Issue: #101. Experimental branch: `yiwei-zhang/apple-music-lossless-backend`.
- Integration baseline: `51480db`. Existing Qobuz files and prior Apple experiment are preserved in a separate archive before integration.
- Language follows the login-page selection throughout the application, including native dialogs and runtime setup. English and Chinese strings remain paired.
- Provider-specific settings appear only for an authenticated provider. Shared destination/templates/artwork settings remain shared.
- Apple quality means a ceiling, not a promise that every recording has that format. Never upsample or fall back to lossy audio. ALAC is the default; FLAC conversion is optional.
- One serial queue remains authoritative for both providers. Preserve the vendored Qobuz patches and existing in-memory queue semantics.
- Development and verification are delegated by file ownership: provider engine, frontend, desktop/runtime, and integration/regression. No automatic merge, release, or issue closure.
- Public distribution of Apple proprietary inputs and Windows compatibility remain separate acceptance checks, not implied by a successful local test.


## Verification / 验证结果

- Baseline: 69 backend tests passed before integration. Current integrated suite: 148 backend tests, 17 desktop lifecycle tests, 19 frontend contract/render tests passed.
- Real catalog: song/album/playlist searches each returned 20 results; album expansion returned all 10 tracks; playlist pagination was exercised. Search/collection code uses the public SDK with same-origin cursor validation.
- Real media: 周杰伦《反方向的钟》 downloaded as original ALAC 16-bit/44.1 kHz and as FLAC; complete decoded PCM SHA256 matched `992d5888c900e8e2eddb29169ef0969e7db4f21e47fe7f6bd82f03fd7babb006`. The complete 10-track album also passed FLAC verification.
- Real Hi-Res: Eagles / Hotel California (635770202) downloaded as original 24-bit/192 kHz under the 192 kHz ceiling; under the 96 kHz ceiling it selected the available original 24-bit/48 kHz variant. Under the 16-bit/44.1 kHz ceiling it failed with `lossless_unavailable`, without resampling or AAC fallback.
- Real shared queue: the final frozen backend completed Apple Music first and Qobuz next, with at most one active item throughout. Both final audio files passed full decoding; Qobuz FLAC also passed the existing CRC verifier.
- Transfer controls: real bytes stopped while paused, resumed successfully, and album cancellation removed private partial files without damaging previous output. A queued successor completed afterward. Local fixtures cover corruption/retry, publication rollback, late cancel, immediate re-queue, repeated tracks and playlist metadata/folders.
- Native UI: language switching, saved-session restore, authenticated-provider settings, FLAC preview, album expansion, track enqueue animation/badge, pause/resume and actual-quality completion details were exercised through native computer use. An English generic error exposed by a malformed URL was fixed with prevalidation and stable localized codes.
- Fresh runtime: a fresh pinned Debian image plus non-secret runtime bundle and a locally supplied APKM were imported, automatically provisioned and started to a real native `logged_out` handshake. Stop/prepare/restart succeeded. No logged-in VM was cloned, and only owned runtime resources were stopped.
- Packaging checks include the native Gamdl module and bundled FFmpeg with a restricted PATH. Private preview packaging additionally checks dependency layout, signature, version and resource paths before handoff.

## Deferred / 暂未完成

- The full public install-to-first-download criterion remains open: shipping/downloading the supported host Lima runtime and non-secret base bundle, updates, and distribution/signing still need a release workflow. Importing files through the UI is implemented, but an ordinary clean computer has not been tested end-to-end as a public installer.
- Windows and older macOS versions have not been live-tested. The VZ route requires macOS 13+, but only this development host is verified.
- The actual short-playlist download was not exercised against Apple because no <=3-track public candidate was found; full album downloads are live-tested, while playlist transfer, tags, ordering, repeated entries and cleanup are covered by native offline fixtures.
- Source-specific missing credits, unavailable original variants and catalog differences are not fabricated. Qobuz-only lossy options do not create an Apple Music AAC fallback.
- No merge, tag, release or issue closure until maintainer manual acceptance.
