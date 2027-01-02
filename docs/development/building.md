# Build and architecture guide / 构建与架构指南

## English

### Development

Use Node.js 20+ and Python 3.11 (the CI version), plus FFmpeg/ffprobe for local audio tests. Installed apps bundle their backend and audio tools; these are developer requirements only.

```bash
git clone --branch develop https://github.com/zyw0815/Qrip.git
cd Qrip
npm ci
python -m pip install -r python/requirements-build.txt pyinstaller
```

Set `QRIP_PYTHON` to that Python interpreter before starting Electron; otherwise development mode uses the maintainer's local interpreter path.

```bash
# macOS / Linux shell
export QRIP_PYTHON="$(command -v python)"
npm run electron:dev
```

```powershell
# Windows PowerShell
$env:QRIP_PYTHON = (Get-Command python).Source
npm run electron:dev
```

A virtual environment is recommended. `npm run dev` starts Vite only, without desktop IPC; `python python/server.py` starts the backend alone. `QRIP_DEV=1` bypasses authentication for development and must not be used for real authentication or installer acceptance.

### Tests

```bash
npm run test:backend
npm run test:electron
npm run test:frontend
npm run build
```

Real FFmpeg/ffprobe must be available for the audio fixtures. CI requires the pinned tools and does not accept skipped audio tests. Keep tests isolated with `QRIP_DATA_DIR` and `QRIP_ELECTRON_USER_DATA`; restore preferences changed by live testing.

### Packaging

Both native builds need Go 1.24+ for the public updater. Follow [the release signing checklist](public-updates.md#english) after auditing the artifacts.

Build natively on each platform; PyInstaller does not cross-compile. Mac runtime preparation needs Apple Silicon, Xcode command-line tools, Git and a Go launcher; the host Lima launcher uses the pinned Go 1.26.8 toolchain.

macOS:

```bash
bash scripts/build-macos-audio-tools.sh
export QRIP_FFMPEG="$PWD/python/dist/audio-tools/ffmpeg"
export QRIP_FFPROBE="$PWD/python/dist/audio-tools/ffprobe"
npm run build:backend
npm run electron:build
```

Windows PowerShell:

```powershell
python scripts/fetch-windows-audio-tools.py
$env:QRIP_FFMPEG = "$PWD/python/dist/audio-tools/windows/ffmpeg.exe"
$env:QRIP_FFPROBE = "$PWD/python/dist/audio-tools/windows/ffprobe.exe"
npm run build:backend
npm run electron:build
```

`electron:build` prepares the platform's public Apple runtime, builds the renderer and creates an installer under `release/`. The [workflow](../../.github/workflows/build.yml) runs on `v*` tags or manual dispatch; it builds both native platforms and uploads artifacts. Publishing a Release is a separate maintainer-approved step.

The Mac build ships Lima and the reviewed boot files, not the Debian disk. Windows ships its reviewed bootstrap assets, not the WSL MSI or Ubuntu image. Never include an initialized guest. The staging gates still check the exact files, architecture, hashes and notices in the respective profiles.

On a missing component only, packaged apps request [the compatibility index](../../config/runtime-catalog-v1.json) over authenticated HTTPS from the official main branch (raw, then the GitHub API). Source checkouts can opt in with \`QRIP_RUNTIME_CATALOG_ONLINE=1\`. Add immutable stable versions with the target, minimum OS build (macOS major or Windows build), protocol range, exact size and SHA-256 after native validation. Retain earlier rows for interrupted installs. URLs are generated locally for Debian 13 arm64, Ubuntu 24.04 x64 and WSL 3.x x64, never taken from the index. A missing or invalid index cannot supply new pins. The installed baseline remains usable; Windows also checks the Microsoft signature before and after elevation.

Optional Mac maintainer overrides are `QRIP_APPLE_RUNTIME_BUNDLE`, or both `QRIP_APPLE_RUNTIME_BUNDLE_URL` and `QRIP_APPLE_RUNTIME_BUNDLE_SHA256`. All pass the same component gate. `QRIP_LIMA_ARCHIVE` and `QRIP_LIMA_SOURCE` may reuse verified local inputs; Lima source must be the clean pinned revision. End users need none of these variables.

Never include an Apple APK/APKM, extracted Apple library, account/session file, used VM disk or music in public build inputs. The runtime component licenses, actual worker source patch and provenance ship with the app. See [Mac native inputs](../../vendor/macos-native/README.md), [Windows native inputs](../../vendor/windows-native/README.md) and the platform validation records linked from the README.

### Repository layout

```text
config/             Vite, PostCSS, Tailwind and Node-side TypeScript configuration
src/                React renderer source
python/             FastAPI backend source and Python dependency lists
electron/           Electron main/preload source and IPC sanitizers
tests/              backend/, frontend/ and electron/ regressions
scripts/            Build, test, staging and audit entry points
docs/               Development guides, validation records and acknowledgments
img/                README images and application icon
streamrip/          Vendored streamrip with Qrip patches; keep these changes
vendor/             Reviewed native inputs, licenses and provenance
experiments/        Explicit experimental build/acceptance configuration
```

Root `package.json`, lockfile, `index.html`, primary `tsconfig.json`, READMEs and LICENSE are intentional entry points. Keep the primary TypeScript config at root for editor discovery. Movable tool configuration lives in `config/`; all npm/Vite commands name that configuration explicitly. The PostCSS/Tailwind source scan is relative to its configuration, not the invoking shell.

`dist/`, `dist-electron/`, `python/build/`, `python/dist/` and `release/` are generated, ignored outputs. A clean checkout does not contain compiled Electron files: run `npm run build:electron` before `electron .`, or use `npm run electron:dev` / `npm run electron:build`, which build them automatically. Do not commit generated JavaScript. `npm test` runs all three test layers; the backend runner adds the actual backend/root import paths and fails if discovery finds no tests. Historical validation commands and hashes describe their original source versions and are not rewritten during a move.

### Architecture

```text
Electron main → React renderer → authenticated FastAPI loopback API
                                  ├─ Qobuz → vendored streamrip
                                  └─ Apple Music → Gamdl + local Wrapper
                                                         ├─ Mac: Lima
                                                         └─ Windows: dedicated WSL2
```

One serial queue preserves streamrip's module-level progress/cancellation assumptions. Keep the locally modified vendored streamrip; do not replace it with upstream. Runtime cleanup must verify ownership and never stop a user-owned external service or unrelated VM/distribution. Passwords, verification codes and signed media URLs must not enter logs or commits.

### Media, sessions and completed-file cleanup (v1.2.0)

- Apple Music quality is a ceiling: prefer an original ALAC variant within the limit, otherwise use a confirmed original AAC source. Explicit AAC selection stays AAC-only and disables FLAC conversion; AAC is never converted to FLAC. Download/network/license/integrity errors do not authorize an AAC downgrade. Quality badges can use explicit catalog traits without probing every search result; exact collection lookup remains manual.
- Startup shares one saved-session restoration task. Recognized temporary runtime/network failures retry at 2, 5 and 10 seconds, with at most four attempts, a 45-second attempt timeout and a 180-second overall deadline. Permanent authentication errors stop; manual login/restore and explicit logout supersede automatic recovery.
- Completion snapshots record file identity, canonical path and a private SHA256. Cleanup removes only owned, unchanged files inside the original root and rechecks their content hash even when metadata matches: Windows ctime is creation time, not a reliable change counter. Missing hashes keep the record for review. Active downloads, replaced/edited files, symlinks and user content stay protected. File/directory failures return structured reasons and retain completion records for retry. Only empty owned collection ancestors are pruned, never the download root.
- Local pre-release regression: 429 backend, 92 frontend and 48 desktop tests passed. macOS real Qobuz/Apple Music downloads exercised strict decoding, chmod-only cleanup, a real permission failure, retained-record UI and successful retry. Native Windows file-lock behavior still needs a Windows host; offline fault tests do not replace that check.

## 中文

### 开发环境

使用 Node.js 20+、Python 3.11（与 CI 一致），本机音频测试还需要 FFmpeg/ffprobe。安装版已内置后端和音频工具，普通用户不用准备这些开发依赖。

```bash
git clone --branch develop https://github.com/zyw0815/Qrip.git
cd Qrip
npm ci
python -m pip install -r python/requirements-build.txt pyinstaller
```

启动 Electron 前，将 `QRIP_PYTHON` 指向安装依赖的解释器；否则开发模式会使用维护者本机的解释器路径。

```bash
# macOS / Linux shell
export QRIP_PYTHON="$(command -v python)"
npm run electron:dev
```

```powershell
# Windows PowerShell
$env:QRIP_PYTHON = (Get-Command python).Source
npm run electron:dev
```

建议使用虚拟环境。`npm run dev` 只启动 Vite，没有桌面 IPC；`python python/server.py` 单独启动后端。`QRIP_DEV=1` 会跳过认证，仅供开发，不用于真实认证或安装包验收。

### 测试

```bash
npm run test:backend
npm run test:electron
npm run test:frontend
npm run build
```

音频夹具需要真实 FFmpeg/ffprobe。CI 要求固定工具，不接受跳过音频测试。使用 `QRIP_DATA_DIR` 和 `QRIP_ELECTRON_USER_DATA` 隔离配置，真实测试结束后恢复改过的偏好。

### 打包

公版更新助手在两个平台都需要 Go 1.24 以上版本。安装包验收后，请按[发布签名清单](public-updates.md#中文)操作。

每个平台都需本机构建，PyInstaller 不支持交叉编译。Mac 运行资源准备需要 Apple 芯片、Xcode 命令行工具、Git 和 Go launcher；Lima 宿主启动器使用固定的 Go 1.26.8 工具链。

macOS：

```bash
bash scripts/build-macos-audio-tools.sh
export QRIP_FFMPEG="$PWD/python/dist/audio-tools/ffmpeg"
export QRIP_FFPROBE="$PWD/python/dist/audio-tools/ffprobe"
npm run build:backend
npm run electron:build
```

Windows PowerShell：

```powershell
python scripts/fetch-windows-audio-tools.py
$env:QRIP_FFMPEG = "$PWD/python/dist/audio-tools/windows/ffmpeg.exe"
$env:QRIP_FFPROBE = "$PWD/python/dist/audio-tools/windows/ffprobe.exe"
npm run build:backend
npm run electron:build
```

`electron:build` 会准备当前平台的公开 Apple 运行资源、构建前端，并将安装包放到 `release/`。[工作流](../../.github/workflows/build.yml) 通过 `v*` 标签或手动触发，分别在两个原生平台构建并上传产物；发布 Release 是单独由维护者批准的步骤。

Mac 安装包保留 Lima 和经过校验的启动文件，不含 Debian 磁盘；Windows 保留引导文件，不内置 WSL 安装器或 Ubuntu 镜像。打包时仍按各平台的文件清单、架构、哈希及许可声明逐项检查，禁止带入已使用的虚拟机。

只有缺少组件时，安装版才通过 HTTPS 向官方 main 分支读取[兼容清单](../../config/runtime-catalog-v1.json)，先用原始文件，再尝试 GitHub API。源码运行时可设 \`QRIP_RUNTIME_CATALOG_ONLINE=1\` 验证。原生验收后再追加稳定版本，填写平台、架构、最低系统版本（macOS 主版本或 Windows 构建号）、协议范围、大小及 SHA-256；保留历史记录供中断安装使用。下载地址由程序按 Debian 13 arm64、Ubuntu 24.04 x64 和 WSL 3.x x64 的官方规则生成，不采用清单中的任意链接。清单不可用时只使用内置的已审核版本；Windows 提权前后均复核微软签名。

Mac 维护者可选用 `QRIP_APPLE_RUNTIME_BUNDLE`，或同时提供 `QRIP_APPLE_RUNTIME_BUNDLE_URL` 与 `QRIP_APPLE_RUNTIME_BUNDLE_SHA256` 覆盖输入，仍需通过同样的逐组件检查。`QRIP_LIMA_ARCHIVE`、`QRIP_LIMA_SOURCE` 可复用校验过的本机资源，Lima 源码必须是固定且干净的 revision。普通用户不需要这些变量。

公开构建输入不得包含 Apple APK/APKM、提取库、账号/会话文件、运行过的 VM 磁盘或音乐。组件许可证、实际 worker 源码补丁和来源说明随应用提供。参见 [Mac 原生输入](../../vendor/macos-native/README.md)、[Windows 原生输入](../../vendor/windows-native/README.md) 及 README 中链接的平台验收记录。

### 仓库目录

```text
config/             Vite、PostCSS、Tailwind 与 Node 侧 TypeScript 配置
src/                React 界面源码
python/             FastAPI 后端源码与 Python 依赖清单
electron/           Electron 主进程／preload 源码与 IPC 字段校验
tests/              backend/、frontend/、electron/ 三层回归测试
scripts/            构建、测试、资源准备与审计入口
docs/               开发指南、验证记录和鸣谢
img/                README 图片与应用图标
streamrip/          带 Qrip 本地补丁的 vendored streamrip，需保留修改
vendor/             已审核的原生输入、许可证与构建来源
experiments/        明确标注的实验构建／验收配置
```

根目录的 `package.json`、锁文件、`index.html`、主 `tsconfig.json`、中英文 README 和 LICENSE 是必要入口。主 TypeScript 配置保留在根目录供编辑器自动发现，其余可移动的工具配置集中在 `config/`；npm／Vite 命令显式指定配置，PostCSS／Tailwind 的源码扫描也按配置位置解析，不依赖启动命令所在目录。

`dist/`、`dist-electron/`、`python/build/`、`python/dist/` 和 `release/` 都是已忽略的构建输出。干净检出不带已编译的 Electron 文件：直接运行 `electron .` 前需先执行 `npm run build:electron`，也可用会自动编译的 `npm run electron:dev`／`npm run electron:build`。不提交生成的 JavaScript。`npm test` 执行三层测试；后端测试入口配置实际后端／根目录导入路径，未发现测试时会失败。历史验证中的命令和哈希对应当时源码，迁移时不改写。

### 架构

```text
Electron 主进程 → React 界面 → 带认证的 FastAPI 本机接口
                                ├─ Qobuz → 仓库内 streamrip
                                └─ Apple Music → Gamdl + 本机 Wrapper
                                                        ├─ Mac：Lima
                                                        └─ Windows：专用 WSL2
```

共用串行队列是 streamrip 模块级进度和取消状态的前提。保留仓库内 streamrip 的本地修改，不直接替换为上游版本。环境清理必须核对归属，不停止用户自己启动的外部服务或无关 VM/发行版。密码、验证码和带签名的媒体 URL 不得进入日志或提交。

### 音频、会话与完成文件清理（v1.2.0）

- Apple Music 音质表示上限：优先选择不超限的原始 ALAC，否则使用已确认的原始 AAC。主动选择 AAC 时仅下载 AAC，并禁用 FLAC 转换；AAC 不会转成 FLAC。下载、网络、授权或完整性错误不会授权降为 AAC。明确的曲库标识可直接用于音质徽标，不逐个探测整页搜索结果；精确的专辑/歌单查询仍需手动点击。
- 启动共用一个已保存会话恢复任务。可识别的临时环境/网络故障按 2、5、10 秒间隔重试，最多四次，每次限时 45 秒，总限时 180 秒。永久认证错误停止重试；手动登录/恢复和明确退出登录会取代自动恢复。
- 完成快照记录文件身份、真实路径及私有 SHA256。仅删除原根目录内归属本任务、内容未变的文件；元数据相同时也重新核对内容哈希，因为 Windows 的 ctime 是创建时间，不能可靠反映修改。缺少哈希时保留记录供检查。保护活动下载、被替换/编辑的文件、符号链接和用户其他内容。文件/目录删除失败返回结构化原因并保留完成记录供重试；仅清理所属集合的空目录，不删除下载根目录。
- 本机发布前回归：后端 429、前端 92、桌面 48 项通过。macOS 两平台真实下载覆盖严格解码、仅 chmod 变化的清理、真实权限失败、保留记录界面及重试成功。Windows 原生文件占用行为仍需 Windows 主机验证，离线故障测试不能替代这一步。
