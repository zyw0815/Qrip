# 张峻豪 · Windows 定制分支

从公版 v1.3.1 分出，长期保留在 `junhao`，不合并回公版，不打标签或发布 Release。推送只触发 Windows 检查。维护者要求打包时，手动运行该分支的工作流，生成一个 Windows x64 安装包。

- 安装标识、图标、应用目录、账号和运行环境沿用 Qrip，覆盖安装。公版和定制版共用下载位置、音质和并行数。定制版的命名和外置封面选项写在同一份 `settings.toml` 的 `[junhao]` 中，避免公版解析新占位符。
- 默认淡绿，可选淡粉。搜索提供艺人、专辑、歌单；链接仍支持单曲。搜索和艺人列表按返回的厂牌名称过滤 `UME - Global Clearing House`；缺少厂牌时不猜测。专辑搜索对已加载的结果按发行日期排序。
- 艺人页的“本机发现”从首次完整读取作品列表开始，按平台、艺人和 Apple 商店地区区分，最多保留最近 64 份目录。这不是官方上架日期。首次访问时已有作品属同一批，按发行日排序；清除本机缓存后会重新记录。
- 专辑目录示例：`艺人/2026 - 太阳之子(4711448401668)【24bit／48kHz】`。Single、EP 在 UPC 后标注，显式内容在末尾加 Ⓔ。文件按 `01-04 湘女多情` 命名，多碟不另建目录。Apple Music 用已验证音质，Qobuz 用曲库规格。缺失的 UPC 不编造。
- 外置封面独立于内嵌封面。默认保留原图 `cover.jpg` 和以 UPC 命名的 1400 像素小图。原图不超过所选边长时只保存 UPC 图；没有有效 UPC 时只保存原图。
- Apple Music 的完整日期去掉时间，艺人排序沿用专辑艺术家文字，保留曲目 ID 并补专辑 ID。移除歌词、注释、曲名排序和作曲者排序。已有音频不会被批量改写。

## Windows edition

The long-lived `junhao` branch is based on v1.3.1. It shares the public installation identity, accounts and runtime. Pushes run Windows checks only; create an x64 installer by manual dispatch on request. Do not tag, publish or merge the customization into the public branches.

Mint and pink themes, artist-first search, release sorting, label filtering, disc-track filenames, original and UPC artwork, and localized Apple Music metadata are specific to this edition. Discovery order uses complete artist catalogs observed on this device, not historical store listing dates. Existing music is not rewritten.
