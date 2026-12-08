# Native window drag region — issue #124

## English

Base: `db3395c` (develop). Test version: `1.2.2-test.3`; Electron `31.3.1`.

The macOS window uses `titleBarStyle: hiddenInset`, while the original renderer has no `app-region: drag` region. Add one fixed 32-pixel strip outside the account/startup screen branches. Keep overlapping language controls above it with `no-drag`; the main header starts below the strip. The component mounts only in Electron on macOS. Windows keeps its native titlebar and browser pages render no strip.

### Checks

- Before implementation, the two new frontend regressions failed (105 passed / 2 failed). After implementation: **564 backend, 107 frontend, 65 Electron tests passed**, with no skips; frontend and Electron builds passed.
- Rendering tests cover macOS-only mounting and decorative markup. Source checks cover one shared mount across startup/login/main branches, fixed positioning and interactive exclusions. These checks do not simulate native window movement.
- An isolated Electron window loads the actual compiled application and backend on port 8096. Native DevTools inspection found one 32-pixel `drag` region. Startup language controls switch both languages; the login token field accepts and clears dummy text without submission. Native resize changed bounds from `960×680` to `935×665`.
- Synthetic top-edge drags produced no move event in either original or modified builds; the modified build logged `Window move completed without beginning`. **The maintainer confirmed top-edge dragging works and approved merging on 2026-12-08.** During manual testing, 27 native move events were recorded, including bounds `(492, 100, 935, 665)` and `(137, 101, 935, 665)`. Main-screen native dragging and Windows native behavior have not been separately tested.
- Production settings hashes match the initial snapshot. A source patch applies and reverses successfully on an extra original-source copy, restoring all original file hashes. The maintainer approved merging into develop, closing issue #124 and removing the temporary tests.

[Safe verification fields and source hashes](evidence/window-drag-20261208.json). Local original-source archive, patch and command outputs are retained outside the repository. Source recovery uses `git apply --reverse --check <patch>` followed by `git apply --reverse <patch>` on the matching modified source; this does not reset accounts or settings.

Electron's [custom-window interaction guide](https://www.electronjs.org/docs/latest/tutorial/custom-window-interactions) documents `app-region: drag` and `no-drag` for interactive exclusions.

## 中文

基线：develop 的 `db3395c`。测试版本：`1.2.2-test.3`；Electron `31.3.1`。

macOS 窗口使用 `titleBarStyle: hiddenInset`，原前端却没有 `app-region: drag` 区域。新增固定的 32 像素顶部拖拽带，放在账号／启动页面分支外。重叠的语言按钮提高层级并设置 `no-drag`；主页面顶栏从拖拽带下方开始。组件仅在 macOS Electron 内挂载，Windows 使用系统标题栏，普通浏览器不渲染拖拽带。

### 检查

- 修改前两项新增前端回归失败（105 通过／2 失败）。修改后：**后端 564、前端 107、Electron 65 项通过**，无跳过；前端和 Electron 构建通过。
- 渲染测试覆盖仅在 macOS 挂载和装饰性标记；源码检查覆盖启动／登录／主界面共用一个拖拽带、固定位置和交互控件排除。这些测试不模拟系统窗口移动。
- 独立 Electron 窗口加载实际编译后的应用，后端使用 8096 端口。通过原生开发者工具检查到一个 32 像素的 `drag` 区域。启动页可切换中英文；登录页令牌框可输入、清空测试文字，未提交登录。原生缩放将窗口从 `960×680` 改为 `935×665`。
- 自动拖动在原版和修改版均未产生移动事件；修改版记录 `Window move completed without beginning`。**维护者于 2026-12-08 确认顶部拖动正常，同意合并。** 手动测试期间记录到 27 次原生移动事件，包含窗口坐标 `(492, 100, 935, 665)` 和 `(137, 101, 935, 665)`；主界面实际拖动与 Windows 原生行为尚未单独测试。
- 正式配置文件哈希与初始快照一致。在额外原版源码副本上验证补丁正向及反向应用，原文件哈希全部恢复。维护者同意合入 develop、关闭 #124 并清理临时测试。

[脱敏验证字段和源码哈希](evidence/window-drag-20261208.json)。原始源码归档、补丁和命令输出保存在仓库外。恢复时，在匹配的修改版源码上先运行 `git apply --reverse --check <patch>`，再运行 `git apply --reverse <patch>`；不重置账号和设置。

Electron 的[自定义窗口交互文档](https://www.electronjs.org/docs/latest/tutorial/custom-window-interactions)说明了 `app-region: drag` 及交互控件的 `no-drag` 排除方式。
