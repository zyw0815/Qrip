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
python -m unittest discover -s python -p "test_*.py"
npm run test:electron
node --test src/tests/frontend.test.cjs
npm run build
```

Real FFmpeg/ffprobe must be available for the audio fixtures. CI requires the pinned tools and does not accept skipped audio tests. Keep tests isolated with `QRIP_DATA_DIR` and `QRIP_ELECTRON_USER_DATA`; restore preferences changed by live testing.

### Packaging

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

Runtime inputs are fixed in `scripts/macos-runtime-pins.json` and `scripts/windows-runtime-pins.json`. The Mac stage assembles a pristine Debian image, reviewed ARM64 programs/public roots and fixed upstream Android system files, then checks the exact existing profile. Windows independently fetches its fixed WSL image, x64 programs, Android files and portable audio tools. Package gates reject missing, altered, wrong-architecture or private inputs.

Optional Mac maintainer overrides are `QRIP_APPLE_RUNTIME_BUNDLE`, or both `QRIP_APPLE_RUNTIME_BUNDLE_URL` and `QRIP_APPLE_RUNTIME_BUNDLE_SHA256`. All pass the same component gate. `QRIP_LIMA_ARCHIVE` and `QRIP_LIMA_SOURCE` may reuse verified local inputs; Lima source must be the clean pinned revision. End users need none of these variables.

Never include an Apple APK/APKM, extracted Apple library, account/session file, used VM disk or music in public build inputs. The runtime component licenses, actual worker source patch and provenance ship with the app. See [Mac native inputs](../../vendor/macos-native/README.md), [Windows native inputs](../../vendor/windows-native/README.md) and the platform validation records linked from the README.

### Architecture

```text
Electron main → React renderer → authenticated FastAPI loopback API
                                  ├─ Qobuz → vendored streamrip
                                  └─ Apple Music → Gamdl + local Wrapper
                                                         ├─ Mac: Lima
                                                         └─ Windows: dedicated WSL2
```

One serial queue preserves streamrip's module-level progress/cancellation assumptions. Keep the locally modified vendored streamrip; do not replace it with upstream. Runtime cleanup must verify ownership and never stop a user-owned external service or unrelated VM/distribution. Passwords, verification codes and signed media URLs must not enter logs or commits.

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
python -m unittest discover -s python -p "test_*.py"
npm run test:electron
node --test src/tests/frontend.test.cjs
npm run build
```

音频夹具需要真实 FFmpeg/ffprobe。CI 要求固定工具，不接受跳过音频测试。使用 `QRIP_DATA_DIR` 和 `QRIP_ELECTRON_USER_DATA` 隔离配置，真实测试结束后恢复改过的偏好。

### 打包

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

运行输入固定在 `scripts/macos-runtime-pins.json` 和 `scripts/windows-runtime-pins.json`。Mac 组装原始 Debian 镜像、审核过的 ARM64 程序/公开根证书和固定上游 Android 系统文件，再按既有完整 profile 校验。Windows 独立获取固定的 WSL 镜像、x64 程序、Android 文件和可移植音频工具。缺失、被修改、架构不符或夹带私有内容都会让打包检查失败。

Mac 维护者可选用 `QRIP_APPLE_RUNTIME_BUNDLE`，或同时提供 `QRIP_APPLE_RUNTIME_BUNDLE_URL` 与 `QRIP_APPLE_RUNTIME_BUNDLE_SHA256` 覆盖输入，仍需通过同样的逐组件检查。`QRIP_LIMA_ARCHIVE`、`QRIP_LIMA_SOURCE` 可复用校验过的本机资源，Lima 源码必须是固定且干净的 revision。普通用户不需要这些变量。

公开构建输入不得包含 Apple APK/APKM、提取库、账号/会话文件、运行过的 VM 磁盘或音乐。组件许可证、实际 worker 源码补丁和来源说明随应用提供。参见 [Mac 原生输入](../../vendor/macos-native/README.md)、[Windows 原生输入](../../vendor/windows-native/README.md) 及 README 中链接的平台验收记录。

### 架构

```text
Electron 主进程 → React 界面 → 带认证的 FastAPI 本机接口
                                ├─ Qobuz → 仓库内 streamrip
                                └─ Apple Music → Gamdl + 本机 Wrapper
                                                        ├─ Mac：Lima
                                                        └─ Windows：专用 WSL2
```

共用串行队列是 streamrip 模块级进度和取消状态的前提。保留仓库内 streamrip 的本地修改，不直接替换为上游版本。环境清理必须核对归属，不停止用户自己启动的外部服务或无关 VM/发行版。密码、验证码和带签名的媒体 URL 不得进入日志或提交。
