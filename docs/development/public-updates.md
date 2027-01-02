# Public desktop updates / 公版应用更新

## English

Only packaged, stable public builds on Apple Silicon and Windows x64 check for updates. Install the first version with the updater manually. Development, prerelease, experimental and profile-isolated builds do not poll. This feature does not ship on the custom branch.

### Publishing a stable release

1. Build on the native CI runners. Both platforms need Go (module in `updater/`); an ordinary frontend build does not. The desktop and the helper must contain the same public key from `config/update-public.pem`. Do not regenerate that key when building or upgrading.
2. Download and audit the final installers. Put **only the approved public artifacts** in a clean release directory and use the exact GitHub filenames `Qrip-1.4.0-arm64.dmg` and `Qrip.Setup.1.4.0.exe` (replace the example version). Prepare a short bilingual plain-text change summary outside that directory.
3. On the signing Mac, from the release checkout, run:

   ```bash
   node scripts/sign-update.cjs 1.4.0 /path/to/release /path/to/notes.txt
   ```

   The signer will not overwrite an existing manifest or sign a prerelease. It verifies its output against the committed public key. The Ed25519 private key stays outside the checkout at `~/.config/qrip-release/update-ed25519.pem`. Keep a protected offline backup. Never upload it to the repository, the release or build logs. Losing it requires a manually installed trust transition.
4. Include `Qrip-update.json` in the checksum list. Upload both installers, checksums and the manifest to the same draft release. Verify the filenames, hashes and tag `v1.4.0` before publishing it as Latest. Do not replace a signed build in place. A missing or invalid manifest never authorizes an install. CI's **verify_only** option runs packaging checks without retaining installers.

### Installation and recovery

The client checks the latest release's signed manifest via HTTPS, compares stable version numbers and derives the platform download URL from the signed version. It never runs a URL or command from the notes. Each package is verified before staging and again after exit. A paused task counts as busy. The backend reserves a short shutdown window only when idle; the desktop remains open if staging fails.

Windows uses the existing per-user NSIS registration and backs up the installed files and registration before applying the upgrade. macOS mounts the DMG read-only and exchanges the staged and installed app on the same volume. Run Qrip from an installed, writable location, not from the DMG. Update signatures verify the release, not Apple notarization or Windows publisher reputation. OS permission and security prompts still apply.

On first startup both the renderer and backend must acknowledge the update. A failed launch restores the old version when safe. If the new process is still running or restoration is blocked, the helper keeps the backup in a hidden `.qrip-update-*` folder alongside the installation rather than replacing a live app. Close Qrip before checking that backup or installing manually. Windows can also retain a `-failed` copy; inspect it for personal files. The updater never removes the account profile, the music library or the Apple Music environment.

Run `go test ./...` in `updater/` on each target. The macOS fixture uses a real DMG, separate from the installed app. The Windows NSIS integration test is restricted to the disposable hosted runner. Before enabling a production release, test a signed upgrade between two public builds in an isolated staging environment, including a failed launch and account/settings retention.

## 中文

只有 Mac Apple 芯片和 Windows x64 的公版正式安装包会自动检查更新。第一次需要手动安装带更新功能的版本。开发版、预发布版、实验版和隔离配置不会自动检查。定制分支不接入这套功能。

### 正式版发布步骤

1. 在两端原生 CI 上构建。打包需要 Go，模块在 `updater/`；日常前端开发不需要。主程序和更新助手使用同一个 `config/update-public.pem` 公钥，构建、升级时不要重新生成。
2. 下载并核验最终安装包。把**核验过的公版安装包**放在干净的发布目录，文件名必须与 GitHub 最终名称相同，例如 `Qrip-1.4.0-arm64.dmg` 和 `Qrip.Setup.1.4.0.exe`。版本号按实际填写。另存一份简短的双语纯文本更新说明。
3. 在保管签名密钥的 Mac 上，进入对应版本源码目录运行：

   ```bash
   node scripts/sign-update.cjs 1.4.0 /path/to/release /path/to/notes.txt
   ```

   工具拒绝覆盖已有清单、拒绝预发布版本，并用仓库公钥复核签名。Ed25519 私钥保存在仓库外的 `~/.config/qrip-release/update-ed25519.pem`，请安全离线备份，禁止上传到仓库、Release 或构建日志。丢失私钥后，用户需要手动安装更换公钥的版本。
4. 将 `Qrip-update.json` 纳入校验和清单。把两个安装包、校验和及签名清单一起上传到同一个 Release 草稿。核对文件名、哈希和标签（如 `v1.4.0`）再设为最新正式版。不要原地替换已签名的版本。缺少清单或验证失败时不会安装。CI 的 **verify_only** 选项只验证打包流程，不存放安装包。

### 安装与恢复

客户端通过 HTTPS 获取最新 Release 的签名清单，比较正式版版本号，根据签名中的版本确定本平台下载地址。更新说明只显示纯文本。安装包在准备安装前和退出应用后分别校验。暂停的任务也算未完成；后端确认空闲后才短暂锁定新任务。准备失败时不退出应用。

Windows 沿用原有用户级 NSIS 安装位置，升级前备份应用文件和注册信息。Mac 只读挂载 DMG，在同一磁盘上交换新旧应用。请从可写的安装目录启动，不要直接在 DMG 里运行。更新签名不等于 Apple 公证或 Windows 发行者认证，系统仍可能提示确认。

新版首次启动时，前端和后端都需要确认就绪。启动失败时，在可以安全替换的情况下恢复旧版。如果新版进程仍在运行或回退被阻止，助手会保留安装目录旁的隐藏备份 `.qrip-update-*`，不强行替换正在运行的程序。请退出 Qrip 后再检查备份或手动安装。Windows 还可能保留 `-failed` 副本，清理前先检查是否有个人文件。更新器不会清除账号配置、音乐库或 Apple Music 运行环境。

在两端的 `updater/` 下执行 `go test ./...`。Mac 测试使用独立的真实 DMG，Windows NSIS 集成测试只在一次性托管运行器执行。首次正式启用前，在隔离环境中用两个公版构建验证签名升级、启动失败回退和账号设置保留。
