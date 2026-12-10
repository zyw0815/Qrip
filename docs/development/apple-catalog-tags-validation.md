# Apple Music catalog-first text tags — issue #132

## English

### Source and policy

Baseline: develop `8c97f2518ffd67b1b73bda1b7aa376ebb61702c0`. The old merger preserved non-empty playback text even when the same catalog song returned localized text. A real CN download of song `6833755454`, album `6833755453`, reproduced Chinese paths but English embedded tags.

`resolve_tags` now prefers valid catalog values for exactly six fields: **title, artist, album, album artist, composer and genre**. Each absent/invalid catalog field independently keeps its existing playback fallback. English catalog text stays English; this is not translation, a UI-language setting or a storefront change. Other existing playback fields, including dates, numbers, explicit `false`, lyrics and identifiers, keep their previous precedence; missing fields can still be enriched.

Catalog identity and the explicitly related album's ID/type are checked. Included album data is reused; a missing album can be fetched to obtain localized album text even when playback tags are complete. A partial included album falls back per field without requiring another optional request for each omitted attribute. Optional lookup failures preserve available catalog text plus playback fallbacks and produce only safe notices. Existing authentication, cancellation and unrelated-error boundaries remain intact. Playlist album/numbering overrides still run after tag resolution.

### Observed validation

- Original metadata suite: 15 passing tests. New regressions reproduced the old text-priority behavior before the production change.
- Final local checks: **659 backend + 125 frontend + 77 Electron = 861 tests**, zero skipped. Frontend build, Electron compilation and Node typecheck passed.
- Regressions cover all six fields, ALAC/AAC routing, per-field invalid/absent values, English originals, absent/partial albums, explicit album relationships, wrong song/album identities, lookup failures, auth/cancellation propagation, preserved non-text fields and playlist overrides.
- On macOS with the existing CN session, the unchanged downloader actually downloaded the affected live performance in all three formats below. Actual container tags were reopened and compared against the catalog, not inferred from filenames or UI messages.

| Output | Actual audio | Text read back |
| --- | --- | --- |
| ALAC M4A | 24-bit / 48 kHz | Catalog title, artist, album, album artist, composer and genres |
| FLAC | 24-bit / 48 kHz | Same catalog text |
| AAC M4A | AAC / 44.1 kHz | Same catalog text |

Artist and album artist: `那英 & 蔡健雅`; composer: `蔡健雅`; title: `Letting Go (我来, 因为你在 演唱会 Live Version)`; genres: `国语流行`, `音乐`, `国际流行`. Before merging, the native playback tags still contained `Na Ying & Tanya Chua`, `Tanya Chua` and `Mandopop`. Normal outputs had no metadata notices.

All outputs passed independent FFmpeg strict full-file decoding. The original English-tag ALAC and the modified ALAC had identical encoded audio packet SHA256. Original ALAC, modified ALAC and FLAC decoded to PCM SHA256 `e28a70acd7187195defa94f95e3a7db2176206da5e5a1477da2526cb3e068562` (signed 32-bit PCM hash). AAC is lossy and was not expected to match that PCM.

[Sanitized evidence](evidence/apple-catalog-tags-20261210.json) contains actual tags, audio hashes and source module hashes. This is live Mac source validation, not a new installer or native Windows test. Test configuration and audio are cleaned after verification; formal account/settings hashes are checked unchanged. Original source, forward/reverse patches, recovery verification and raw command logs are retained outside the repository.

## 中文

### 源码与规则

基线为 develop `8c97f2518ffd67b1b73bda1b7aa376ebb61702c0`。旧合并逻辑优先保留非空播放标签，即使同一首歌的曲库已有本地化文字也不替换。实际用国区歌曲 `6833755454`、专辑 `6833755453` 下载，复现中文文件名、英文内部标签。

`resolve_tags` 现在对六个字段优先采用有效曲库值：**歌名、艺人、专辑、专辑艺人、作曲、流派**。曲库某字段缺失或无效，就单独保留该字段的播放标签。英文曲库照用原文，不翻译、不绑定界面语言、不改账号地区。其余已有播放字段，包括日期、编号、明确的 `false` 标记、歌词及 ID，保留原有优先级；缺失时仍可补齐。

校验歌曲身份及明确关联专辑的 ID／类型。复用已包含的专辑数据；专辑数据缺失时，即使播放标签完整，也可读取明确关联专辑以取得本地化文字。已含部分专辑数据时逐字段回退，不为每个缺失属性额外强制请求。可选查询失败保留已有曲库文字及播放回退值，只产生安全提示。认证、取消及其他错误仍按原边界处理；歌单专辑名和编号偏好仍在标签解析后生效。

### 实际验证

- 修改前原有元数据测试 15 项通过；新增回归先在旧生产代码复现文字来源优先级问题。
- 最终本地 **后端 659 + 前端 125 + Electron 77，共 861 项测试**通过，无跳过；前端构建、Electron 编译、Node 类型检查通过。
- 覆盖六类文字、ALAC／AAC 路径、逐字段缺失／无效值、英文原文、专辑缺失／部分信息、明确关联、错误歌曲／专辑身份、可选查询失败、认证／取消传播、非文字字段保留及歌单覆盖。
- 在 macOS 使用已有国区会话，通过原下载器实际下载这首现场版的三种格式，再打开实际容器读取并对比标签，不以文件名或界面提示代替验证。

| 输出 | 实际音频 | 读回的文字 |
| --- | --- | --- |
| ALAC M4A | 24-bit / 48 kHz | 曲库歌名、艺人、专辑、专辑艺人、作曲及流派 |
| FLAC | 24-bit / 48 kHz | 同一套曲库文字 |
| AAC M4A | AAC / 44.1 kHz | 同一套曲库文字 |

艺人及专辑艺人为 `那英 & 蔡健雅`，作曲为 `蔡健雅`，歌名为 `Letting Go (我来, 因为你在 演唱会 Live Version)`，流派为 `国语流行`、`音乐`、`国际流行`。合并前记录的原生播放标签仍是 `Na Ying & Tanya Chua`、`Tanya Chua`、`Mandopop`。正常输出无元数据提示。

三份输出均通过独立 FFmpeg 严格完整解码。原英文标签 ALAC 与修改版 ALAC 的编码音频包 SHA256 相同。原 ALAC、修改版 ALAC 和 FLAC 的解码 PCM SHA256 均为 `e28a70acd7187195defa94f95e3a7db2176206da5e5a1477da2526cb3e068562`（有符号 32 位 PCM 哈希）。AAC 有损，不要求与无损 PCM 相同。

[脱敏证据](evidence/apple-catalog-tags-20261210.json)保存实际标签、音频哈希和源码模块哈希。本轮为 Mac 真实源码验证，不作为新安装包或 Windows 原生测试。验证后清理测试配置及音频，核对正式账号／设置哈希不变。原始源码、正反补丁、恢复验证和实际命令日志保存在仓库外。
