# Apple Music quality and metadata validation — issue #120

## English

### Scope and source

- Branch: `yiwei-zhang/apple-quality-and-tagging`, based on `develop` at `5a41ab022d31a584e39f6198decb550f3211e442`.
- Test version: `1.2.2-test.1`; Gamdl: `4.1.3`.
- The later `1.2.2-test.2` field-enrichment and optional-resource follow-up is recorded separately in [metadata robustness validation](apple-metadata-robustness-validation.md).
- The maintainer accepted #120 on 2026-12-08 and approved the develop merge and temporary-test cleanup. These results are macOS source-build tests, not Windows or released-installer acceptance.

### Reproduced quality failure

For tracks `321101782`, `321101787` and `321101812`, the HLS group name says `audio-alac-stereo-44100-16`, but the original initialization segment's ALAC decoder configuration says **24-bit / 44.1 kHz**. The difference exists before transfer, remuxing or FLAC conversion.

The original `develop` implementation was run for `321101782`, once through its original `_download_song` path. The actual downloaded ALAC was 24-bit / 44.1 kHz, within the selected 24-bit / 192 kHz ceiling, but exact comparison against the group-name hint failed with `quality_mismatch`. This was one original attempt, not the outer queue's three retries.

### Changes

- Query the bounded HLS initialization segment and parse the ALAC decoder configuration. Do not advertise a group-name guess as a confirmed maximum. Report partial/unknown results when initialization data is unavailable.
- Use confirmed source parameters for selection and verification. A confirmed decoder-header/file mismatch still fails. When only an unverified manifest hint differs, accept the original file only after full decoding, duration and integrity checks and only within the selected ceiling. Do not resample to force a match.
- Distinguish `quality_limit_exceeded` from `quality_mismatch`; avoid repeating a deterministic ceiling failure three times.
- Recover optional tags from the matching catalog song only for the identified Wrapper playback-metadata failures. Keep a fixed metadata notice on the verified output. Do not hide authentication, media transfer, licensing, decoding, conversion or unrelated metadata failures.
- Initialization reads are HTTPS-only, capped at 1 MiB, time-bounded, and made without ambient authorization headers or cookies. Signed URLs, raw responses and exception strings are not added to notices.

### Actual CN-account downloads

Each case used a separate test output directory and the real local native service. The user's settings were not used as writable test configuration.

| Track | Ceiling | Output | Query | Result |
| --- | --- | --- | --- | --- |
| `321101782` 地下铁 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz, initialization | Passed |
| `321101787` 喜欢原谅别人 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz, initialization | Passed |
| `321101812` 不能平凡 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz, initialization | Passed |
| `321101782` 地下铁 | 24-bit / 192 kHz | FLAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz, initialization | Passed; CRC/duration checks and PCM comparison |
| `321101782` 地下铁 | AAC | AAC 256 kbps / 44.1 kHz, M4A | Not queried in this case | Passed; a persisted FLAC preference was ignored for AAC |

The ALAC and FLAC outputs for `321101782` have the same decoded PCM SHA256: `1fa29f0993faca45cabe11e00eb1b1ce139fad2ba2761873555ba26a721d9132`.

### US-account playback-metadata cases

The maintainer personally signed into an isolated runtime; the API confirmed storefront `us`. Both tracks reproduced local HTTP 502, `wrapper_playback / playback_failed`, using the original Gamdl tag resolver. This was a live tag lookup, not a complete original-version download. The status belongs to the local Wrapper response, not Apple's upstream HTTP status.

| Track | Ceiling | Actual output | Result |
| --- | --- | --- | --- |
| `1568055177` Mirror Rouge (feat. Liyuu) | 24-bit / 192 kHz | AAC 256 kbps / 44.1 kHz, M4A | Passed; matching catalog tags recovered after the real playback-metadata failure |
| `1636809293` Lemonade | 24-bit / 192 kHz | ALAC 24-bit / 48 kHz | Passed; matching catalog tags recovered after the real playback-metadata failure |
| `1636809293` Lemonade | 24-bit / 192 kHz, FLAC enabled | FLAC 24-bit / 48 kHz | Passed; tags, CRC/duration and decoded PCM comparison checked |

Each output was fully decoded and verified, and read back with Mutagen to check its written title, artist, album and exact song ID. All three outputs retain `catalog_tags_fallback` and the fixed, sanitized original playback diagnostic. Lemonade's ALAC and FLAC decoded PCM SHA256 is `66ef7034010c7bcc05f65a2a5d7cdb3ff0245af4dedb5ab1fecce8fe33edc33f`.

Mirror Rouge's current US catalog and discovered eligible streams offered AAC only, so the ALAC ceiling correctly selected original AAC. Lemonade's first quality query remained unknown; a subsequent direct bounded initialization read and a complete quality-query retry confirmed 24-bit / 48 kHz. Unavailable reads are not reported as a guessed maximum.

Controlled tests separately cover catalog identity checks, warning privacy, authentication rejection, cancellation, the actual quality ceiling, confirmed-header mismatches and truncated audio. They are recorded separately from these live downloads. The native playback endpoint still rejects these metadata requests; the recovery removes that optional metadata dependency rather than claiming to repair Apple's native playback response.

The current local regression run passed **542 backend**, **105 frontend** and **65 Electron** tests, with no skips. TypeScript/Vite and Electron compilation also passed.

[Safe result fields and PCM hashes](evidence/apple-quality-and-metadata-20261208.json) are checked in separately from private test files.

### Re-run and recovery

With the project's Python dependencies and FFmpeg/FFprobe available:

```sh
python -m unittest discover -s python -p 'test*.py'
node --test src/tests/frontend.test.cjs
npm run test:electron
npm run build
```

Test media, initialization bytes, imported private libraries and account profiles stay outside the repository and are not distributed. For source rollback, revert this issue's commits in reverse order; do not remove accounts, settings or runtime distributions.

## 中文

### 范围和源码

- 分支：`yiwei-zhang/apple-quality-and-tagging`，从 `develop` 的 `5a41ab022d31a584e39f6198decb550f3211e442` 开始修改。
- 测试版本：`1.2.2-test.1`；Gamdl：`4.1.3`。
- 后续 `1.2.2-test.2` 的逐字段补全和可选资源处理单独记录于[元数据健壮性验证](apple-metadata-robustness-validation.md)。
- 维护者于 2026-12-08 确认 #120 通过，同意合入 develop 并清理临时测试。本记录是 macOS 源码运行结果，不作为 Windows 或正式安装包验收。

### 已复现的音质失败

`321101782`、`321101787`、`321101812` 的 HLS 分组名为 `audio-alac-stereo-44100-16`，但原始初始化段中的 ALAC 解码配置是 **24-bit / 44.1 kHz**。差异在传输、重新封装和 FLAC 转换之前就存在。

用原 `develop` 的 `_download_song` 实际下载 `321101782` 一次，文件是 24-bit / 44.1 kHz，低于设置的 24-bit / 192 kHz 上限，却因为与分组名推断值不完全相同而报 `quality_mismatch`。这里运行的是原版单次下载，不是外层队列的三次重试。

### 修改

- 读取大小和耗时受限的 HLS 初始化段，解析 ALAC 解码配置。分组名的推测值不再作为已确认的最高规格；初始化信息读不到时显示部分结果或未知。
- 用确认后的音源参数选择和校验文件。实际文件与已确认的解码头不一致时仍然失败；只有未经确认的清单提示不同，且原始音频完整解码、时长和完整性检查都通过，并未超过设置上限时才接受。不重采样来强行匹配。
- 分开显示 `quality_limit_exceeded` 与 `quality_mismatch`；确定超过上限时不再重复下载三次。
- 仅针对已识别的 Wrapper 播放元数据失败，从同一曲目的目录数据补标签，在验证通过的文件上保留固定提示。账号认证、音频传输、许可、解码、转换及其他元数据错误照常失败。
- 初始化请求仅使用 HTTPS，大小最多 1 MiB，并限制耗时，不携带客户端已有的认证头或 Cookie。提示不含签名链接、原始响应或异常原文。

### 国区账号实际下载

各项使用独立测试目录及真实本机原生服务。测试参数单独传入，不通过修改用户设置进行测试。

| 曲目 | 设置上限 | 输出 | 查询 | 结果 |
| --- | --- | --- | --- | --- |
| `321101782` 地下铁 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz，初始化信息 | 通过 |
| `321101787` 喜欢原谅别人 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz，初始化信息 | 通过 |
| `321101812` 不能平凡 | 24-bit / 192 kHz | ALAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz，初始化信息 | 通过 |
| `321101782` 地下铁 | 24-bit / 192 kHz | FLAC 24-bit / 44.1 kHz | 24-bit / 44.1 kHz，初始化信息 | 通过 CRC／时长检查及 PCM 比较 |
| `321101782` 地下铁 | AAC | AAC 256 kbps / 44.1 kHz，M4A | 此项未查询 | 通过；AAC 忽略保留的 FLAC 转换偏好 |

`321101782` 的 ALAC 与 FLAC 解码后 PCM SHA256 相同：`1fa29f0993faca45cabe11e00eb1b1ce139fad2ba2761873555ba26a721d9132`。

### 美区账号播放元数据案例

维护者在独立运行环境自行登录，API 确认地区为 `us`。两首歌使用原 Gamdl 标签解析器，均实际复现本地 HTTP 502、`wrapper_playback / playback_failed`。这里复现的是原标签请求，不是原版完整下载。HTTP 状态属于本机 Wrapper，不是 Apple 上游响应。

| 曲目 | 设置上限 | 实际输出 | 结果 |
| --- | --- | --- | --- |
| `1568055177` Mirror Rouge (feat. Liyuu) | 24-bit / 192 kHz | AAC 256 kbps / 44.1 kHz，M4A | 通过；真实播放元数据失败后从同一曲目目录补标签 |
| `1636809293` Lemonade | 24-bit / 192 kHz | ALAC 24-bit / 48 kHz | 通过；真实播放元数据失败后从同一曲目目录补标签 |
| `1636809293` Lemonade | 24-bit / 192 kHz，开启 FLAC | FLAC 24-bit / 48 kHz | 标签、CRC／时长和解码 PCM 比较通过 |

各输出均完整解码并验证，再用 Mutagen 重新打开检查写入的标题、歌手、专辑和准确曲目 ID。三个文件都保留 `catalog_tags_fallback` 提示及固定字段的原始播放错误诊断。Lemonade 的 ALAC 与 FLAC 解码后 PCM SHA256 为 `66ef7034010c7bcc05f65a2a5d7cdb3ff0245af4dedb5ab1fecce8fe33edc33f`。

Mirror Rouge 当前美区目录和发现的可用音源仅提供 AAC，所以在 ALAC 上限下正确下载原始 AAC。Lemonade 第一次音质查询为未知，后续直接读取大小受限的初始化信息及重新完整查询，均确认是 24-bit / 48 kHz；读取失败时不猜定最高规格。

可控测试另外覆盖目录曲目身份检查、提示脱敏、认证错误、取消、实际音质上限、已确认解码头不一致及截断音频，与真实下载分别记录。原生播放接口仍拒绝这两个元数据请求；本轮通过去掉可选标签对该接口的依赖来恢复下载，不将其描述为修复了 Apple 原生播放响应。

当前本地回归通过：**后端 542 项、前端 105 项、Electron 65 项**，均无跳过。TypeScript／Vite 与 Electron 编译通过。

[脱敏结果字段及 PCM 校验值](evidence/apple-quality-and-metadata-20261208.json)随源码记录，私有测试文件单独保留。

### 重跑和恢复

安装项目 Python 依赖并准备 FFmpeg／FFprobe 后运行：

```sh
python -m unittest discover -s python -p 'test*.py'
node --test src/tests/frontend.test.cjs
npm run test:electron
npm run build
```

测试音频、初始化字节、导入的私有库和账号配置保存在仓库以外，不随源码分发。需要回退源码时，按相反顺序 revert 本 issue 的提交，不删除账号、设置或运行环境发行版。
