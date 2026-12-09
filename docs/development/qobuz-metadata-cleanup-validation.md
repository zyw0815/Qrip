# Qobuz output metadata cleanup — issue #130

## English

### Scope

Only files tagged through the explicit `source="qobuz"` download path change. The common metadata model and filename-template year stay intact. Apple Music uses its own writer; other streamrip sources and callers that omit the new optional source argument retain their existing behavior.

- FLAC: omit `ITUNESADVISORY`, `MEDIATYPE` and redundant `YEAR`; preserve the full `DATE`.
- MP3: omit the equivalent custom `TXXX` fields. Preserve the native ID3 date, including its existing year value.
- M4A: omit the Qobuz rating atom `rtng` and corresponding custom advisory/media-type/year fields. Preserve the native `©day` date.
- Remove these unwanted fields if the input file already contains them, rather than merely stopping new writes.
- Preserve all other tags, artwork and encoded audio. Internal explicit/content-rating and year data remain available; no scan or batch rewrite of an existing music library occurs.

### Observed validation

Baseline: `c686235`, before this change. The six existing metadata tests passed. Added regressions then failed on the old postprocessor's missing source routing and the unwanted fields in actual files.

Synthetic half-second sine-wave files were processed by the original and modified postprocessors in separate Python processes. Container read-back showed:

| Container | Removed from original output | Preserved date in this fixture |
| --- | --- | --- |
| FLAC | `ITUNESADVISORY`, `MEDIATYPE`, `YEAR` | `DATE=2014-11-18` |
| MP3 | `TXXX:ITUNESADVISORY`, `TXXX:MEDIATYPE` | Native ID3 date `2014` |
| M4A | `rtng`, custom `MEDIATYPE` | `©day=2014` |

All other tags matched the original output, one cover remained, encoded-packet SHA256 and decoded PCM SHA256 matched before/after tagging and across original/modified outputs. Further regressions cover inherited unwanted tags (including custom year/advisory aliases), a metadata-only repeat retaining its cover, a missing release date, internal metadata preservation, unscoped legacy callers and Apple Music's independent FLAC writer retaining its rating/media type/full date.

Local checks on macOS: **645 backend + 125 frontend + 77 Electron = 847 tests**, no skips; frontend and Electron compilation passed. These are real local container checks and synthetic audio fixtures, not a live Qobuz account download or a new Windows installer test. Date encoding outside the requested redundant fields is unchanged.

## 中文

### 修改范围

仅调整明确传入 `source="qobuz"` 的下载写入流程。共用元数据对象及文件命名模板中的年份照常保留。Apple Music 使用独立写入器；其他 streamrip 来源，以及省略新增可选来源参数的旧调用保持原行为。

- FLAC：不再写入 `ITUNESADVISORY`、`MEDIATYPE` 和重复的 `YEAR`，保留完整 `DATE`。
- MP3：删除对应的自定义 `TXXX` 字段，保留原生 ID3 日期及其原有年份值。
- M4A：删除 Qobuz 的分级原子 `rtng` 及对应的自定义分级／媒体类型／年份字段，保留原生 `©day` 日期。
- 输入文件已带有这些旧字段时也会清理，不只是停止新增。
- 其他标签、封面和编码音频均保留；内部内容分级和年份数据仍可使用，不扫描或批量改写用户已有音乐库。

### 实际验证

修改前基线为 `c686235`。原有六项元数据测试通过；新增回归在旧版复现来源未传递、实际文件仍含冗余标签。

使用半秒正弦波生成真实文件，在两个独立 Python 进程中分别运行原版和修改版后处理器，再打开容器读取标签：

| 容器 | 相比原版移除的字段 | 本测试保留的日期 |
| --- | --- | --- |
| FLAC | `ITUNESADVISORY`、`MEDIATYPE`、`YEAR` | `DATE=2014-11-18` |
| MP3 | `TXXX:ITUNESADVISORY`、`TXXX:MEDIATYPE` | 原生 ID3 日期 `2014` |
| M4A | `rtng`、自定义 `MEDIATYPE` | `©day=2014` |

其余全部标签与原版输出一致，封面保留一张。修改标签前后，以及原版／修改版之间，编码音频包和解码 PCM 的 SHA256 均相同。另覆盖输入自带旧字段（含自定义年份／分级别名）、只重写元数据时保留原封面、发行日期缺失、内部元数据不变、未指定来源的旧调用，以及 Apple Music 独立 FLAC 写入器仍保留分级、媒体类型和完整日期。

macOS 本地 **后端 645 + 前端 125 + Electron 77，共 847 项测试**通过，无跳过；前端和 Electron 编译通过。本轮使用实际容器与生成的测试音频，未进行真实 Qobuz 账号下载或新的 Windows 安装器测试。此次不调整三项冗余字段之外的日期编码方式。
