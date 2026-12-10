# Apple Music metadata robustness — issue #120 follow-up

## English

This records the earlier #120 behavior. For the later catalog-first text policy and live verification, see [issue #132 validation](apple-catalog-tags-validation.md).

### Source and behavior

This follows `b01b490` on the existing `yiwei-zhang/apple-quality-and-tagging` branch. Test version: `1.2.2-test.2`. The maintainer accepted the frontend on 2026-12-08 and approved merging into develop and removing the temporary tests. This is not a release or main merge.

- Preserve non-empty playback fields, including explicit `false` flags. Fill absent fields from the exact catalog song and its explicitly linked album. Do not search by name, substitute another version or invent missing information.
- Supported catalog fields: title, artist, album, album artist, song/album IDs, composer, ISRC, track/disc numbers, album track count, release date, genres, copyright, compilation and explicitness. Unknown optional values stay unset. Required title/artist/album and song identity remain checked.
- Resolve incomplete playback-tag structures as well as the identified Wrapper playback-metadata errors. Mismatched song IDs, authentication and unrelated worker failures remain errors.
- Reuse included album attributes first. Additional album lookup requires one unambiguous relationship and an exact response ID/type. Reuse successful results within the task, up to 128 albums; never merge another album merely because its name matches. Playlist naming/numbering preferences still apply after enrichment.
- Existing lyrics are kept. Recoverable lyrics/artwork/extra-album fetch or parse failures produce fixed notices rather than re-downloading the audio. Optional operations are time-bounded; invalid image bytes are rejected before tagging. An absent song cover can use its explicitly related album artwork.
- Optional handling surrounds fetch/parse only, never audio tag writes or publication. Authentication, cancellation, disk-full/permission errors, unexpected programming errors and audio-integrity failures still propagate. Full decoding, quality ceilings, FLAC CRC and PCM checks remain enabled.
- Routine enrichment and normal complete metadata do not show a notice. `lyrics_unavailable`, `artwork_unavailable` and `album_metadata_unavailable` are allowlisted and translated; only verified output files can display them. Raw URLs, bodies and exception messages are excluded.

### Verification

Before editing production code, the new helper regressions failed on `b01b490`. A separate copy of that original source, with the new generated-audio test only, also failed when lyrics/cover errors were injected. The updated pipeline passes that same test for ALAC and FLAC without a whole-track retry.

Local tests: **564 backend**, **105 frontend**, **65 Electron**, no skips. TypeScript/Vite and Electron builds passed. Tests cover preserving existing values/lyrics, safe catalog enrichment, album identity/ambiguity, album cache reuse, album-cover recovery, playlist overrides, invalid image data, timeout notices, authentication/cancellation propagation, and real tag-writer disk-full failure. Frontend rendering confirms no notice for a normal verified file and fixed translated notices without raw diagnostic text.

### Actual downloads

Each case used a real local native service and a separate output directory, with the maximum set to 24-bit / 192 kHz. Account regions were checked before transfer. Every case completed on **attempt 1**, passed full audio verification, and was reopened to inspect written tags.

| Region / track | Output | Optional failure injection | Result |
| --- | --- | --- | --- |
| US / `1568055177` Mirror Rouge | AAC 256 kbps / 44.1 kHz | None | Passed; recovered playback tags now also include album artist and track total |
| US / `1636809293` Lemonade | ALAC 24-bit / 48 kHz | None | Passed; recovered tags include album artist and track total |
| US / `1636809293` Lemonade | FLAC 24-bit / 48 kHz | Lyrics and artwork timeouts, lyrics advertised present for this controlled test | Passed; fixed notices retained, no whole-track retry, CRC/duration and PCM comparison passed |
| CN / `321101782` 地下铁 | ALAC 24-bit / 44.1 kHz | None | Passed with **no metadata notices**; existing playback tag values were preserved |

Lemonade's normal ALAC and failure-injected FLAC have the same decoded PCM SHA256: `66ef7034010c7bcc05f65a2a5d7cdb3ff0245af4dedb5ab1fecce8fe33edc33f`. The optional timeouts were deliberately injected, not observed Apple service failures. The US playback-tag `playback_failed` errors were observed live, as in the preceding validation.

[Safe result fields](evidence/apple-metadata-robustness-20261208.json) accompany this record. This is local macOS source-build verification, not Windows or a released-installer test. Private profiles, imported libraries and music files stay outside the repository. Source recovery uses the original-source archive and a reverse patch verified on an extra copy; do not reset accounts, settings or runtime distributions.

## 中文

本页记录此前 #120 的行为；后续文字标签优先使用曲库的规则及实测，见 [#132 验证记录](apple-catalog-tags-validation.md)。

### 源码与行为

在现有 `yiwei-zhang/apple-quality-and-tagging` 分支的 `b01b490` 上继续修改，测试版本为 `1.2.2-test.2`。维护者于 2026-12-08 确认前端测试通过，同意合入 develop 并清理临时测试。本轮不发布版本、不合入 main。

- 保留已有非空播放标签，包括明确的 `false` 标记。用准确的目录曲目及明确关联的专辑补空值，不按名称搜索替换版本，不编造缺失信息。
- 可补字段：标题、歌手、专辑、专辑歌手、曲目／专辑 ID、作曲者、ISRC、曲号／碟号、专辑总曲数、发行日期、流派、版权、合辑及分级标记。未知可选字段保持为空；标题／歌手／专辑和曲目身份仍要检查。
- 除已识别的 Wrapper 播放元数据错误外，也处理不完整的播放标签结构。曲目 ID 不符、认证错误和其他 worker 故障仍报错。
- 优先用已经包含的专辑数据。额外请求必须有唯一明确的关联，返回的专辑 ID 和类型必须匹配；同一任务最多缓存 128 个成功结果，不因专辑同名就混用数据。歌单命名和重新编号偏好仍在补全后生效。
- 保留现有歌词。歌词、封面和补充专辑信息的可恢复请求／解析错误只保留固定提示，不因此重新下载音频。可选操作限制耗时，图片无效时在标签写入前拒绝使用；曲目没有封面时可使用明确关联的专辑封面。
- 可选处理只包住获取／解析，不包住音频标签写入或最终文件发布。认证、取消、磁盘已满／权限错误、意外程序错误及音频完整性错误仍向上传递，完整解码、音质上限、FLAC CRC 和 PCM 检查继续执行。
- 常规补字段和正常完整元数据不显示提示。新增 `lyrics_unavailable`、`artwork_unavailable`、`album_metadata_unavailable` 白名单中英文提示，仅在已验证的输出文件上展示，不带原始链接、响应体或异常原文。

### 验证

修改业务代码前，新辅助函数回归在 `b01b490` 上失败；另在原版源码副本中只加入新生成音频测试，注入歌词／封面错误后同样失败。新流程用相同测试验证 ALAC 和 FLAC 均通过，且不发生整曲重试。

本地测试：**后端 564 项、前端 105 项、Electron 65 项**，均无跳过；TypeScript／Vite 和 Electron 构建通过。覆盖已有字段／歌词保留、目录补全、专辑身份与歧义、专辑缓存复用、专辑封面恢复、歌单覆盖、无效图片、超时提示、认证／取消传播和真实标签写入磁盘已满错误。前端渲染测试确认正常已验证文件不显示提示，异常提示有双语翻译且不输出诊断原文。

### 真实下载

各项通过真实本机原生服务下载到独立目录，上限均为 24-bit / 192 kHz；传输前检查账号地区。四项均**第一次尝试完成**，通过完整音频验证，并重新打开文件检查写入的标签。

| 地区／曲目 | 输出 | 注入的可选错误 | 结果 |
| --- | --- | --- | --- |
| 美区／`1568055177` Mirror Rouge | AAC 256 kbps / 44.1 kHz | 无 | 通过；播放标签恢复后补齐专辑歌手和专辑总曲数 |
| 美区／`1636809293` Lemonade | ALAC 24-bit / 48 kHz | 无 | 通过；恢复的标签包含专辑歌手和专辑总曲数 |
| 美区／`1636809293` Lemonade | FLAC 24-bit / 48 kHz | 歌词、封面超时；该可控测试将歌词标为存在 | 通过；保留固定提示、不整曲重试，CRC／时长和 PCM 比较通过 |
| 国区／`321101782` 地下铁 | ALAC 24-bit / 44.1 kHz | 无 | 通过，**没有元数据提示**，保留原有播放标签值 |

Lemonade 正常 ALAC 与注入可选错误后的 FLAC，解码 PCM SHA256 相同：`66ef7034010c7bcc05f65a2a5d7cdb3ff0245af4dedb5ab1fecce8fe33edc33f`。这两个超时由测试主动注入，不写成 Apple 线上故障；美区播放标签的 `playback_failed` 与上一轮相同，是实际接口返回。

[脱敏结果字段](evidence/apple-metadata-robustness-20261208.json)随记录保存。本轮为本地 macOS 源码验证，不作为 Windows 或正式安装包测试。私有账号配置、导入的库和测试音频保存在仓库以外。恢复源码可使用原始源码归档及已在额外副本验证的反向补丁，不重置账号、设置或运行环境发行版。
