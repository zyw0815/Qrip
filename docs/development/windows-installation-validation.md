# Windows installation checks · Windows 安装验收（#160）

## 范围

首次安装默认使用当前用户的程序目录（通常为 `%LOCALAPPDATA%\Programs\Qrip`）。也可以输入其他本机磁盘上的空文件夹，例如 `D:\音乐 工具\Qrip`。界面中最终显示的路径就是安装位置。更新沿用已登记的目录；迁移时先卸载应用再重新选择目录。

选择目录只移动应用程序和随包资源。歌曲仍写入设置中的下载目录；账号配置、日志和 Qrip 专用运行环境仍使用当前用户的数据目录（默认 `%APPDATA%\Qrip`）。Windows 可选组件、WSL 及系统缓存不随应用迁移。**将应用装到其他磁盘不代表系统盘不再需要空间。**

旧安装程序会递归卸载整个应用目录。如果发现不属于新安装清单的文件，更新会停止。请先备份并移出个人文件，再检查剩余差异；不要直接用旧版卸载器删除混有个人文件的目录。新版卸载只删除随包文件和已空的程序子目录。

## 验收

- Windows 构建工作流只在全新的 GitHub 托管机器上运行 `scripts/test-windows-setup.py`：拒绝含现有文件的目录；验证默认目录、含中文与空格的自定义目录、原地覆盖更新和卸载；检查程序能以 Electron 的 Node 模式启动，用户文件和运行环境标记仍在。手动触发构建时，还会校验并安装正式版 1.3.4，验证混有个人文件时阻止升级，移出后能原地升级。它不验证实际登录、下载或图形界面。
- 在可回滚的 Windows 虚拟机中手动验收：取消安装，确认无新增应用或卸载记录；选择另一磁盘，在安装后从快捷方式启动并核对设置。尝试盘符根目录、系统目录、目录联接、无写入权限和空间不足的目标，确认不会移除已安装版本或改写已有文件。
- 另从干净的旧版升级，再用含个人文件的旧应用目录重复测试，分别确认正常复用与安全拦截。不得在真实用户资料上模拟故障。

## Scope and acceptance

The default is the current user's Programs folder, typically `%LOCALAPPDATA%\Programs\Qrip`. A fresh installation accepts a dedicated empty folder on another local drive. The wizard shows the final path. Updates reuse the recorded folder; uninstall first to relocate the application.

Only application files and shipped resources move. Music uses the configured download folder. Account settings, logs and the managed runtime stay in the user profile (normally `%APPDATA%\Qrip`). Windows features, WSL and system caches still require system-drive space.

Older uninstallers remove the entire application tree. An upgrade blocks if the legacy folder contains unrecognized entries. Back up and move personal files out before inspecting the remaining differences; never run a legacy uninstaller on a mixed-use directory. New uninstallers remove only shipped files and empty application directories.

The hosted Windows smoke test checks conflict refusal, default and Unicode/space paths, in-place update, removal, executable startup in Electron's Node mode and preservation of user files. Manual workflow runs also verify the v1.3.4 installer digest, reject upgrades over extra personal files and exercise a clean in-place upgrade. It does not verify GUI launch, authentication or downloads. In a disposable Windows VM, also check cancellation, a second drive, launch from shortcuts, root/system paths, junctions, denied writes, low disk space and upgrades from clean and mixed-use legacy installs. Never simulate failures against a real user profile.
