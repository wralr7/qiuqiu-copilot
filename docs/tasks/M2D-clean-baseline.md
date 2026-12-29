# M2D — 干净 Android 基线上的 E0 复测

工作树：`D:\QiuQiuCopilot-wt-device`（先由 lead 快进到最新 main），分支 `feat/m2-device`。你继续独占手机与模拟器访问权；**不得停用/卸载手机上的 LSPosed、洛刃、LockBall 等模块或修改其设置**，也不得把当前被污染的手机当作官方基线。不要编辑共享文件或主工作区；完成后写本 worktree 的 `ops/local/worker-report.md`、提交分支并向监工汇报。

## 背景

M2A 已把官方 scrcpy 3.3.4 设备探针并入主线，并证明非游戏页的多指/帧流可用；但手机游戏进程被第三方 `洛刃` 悬浮菜单和 LSPosed 模块污染，E0 无法签收，四类模式标签未观测。详见 `docs/research/e0-client-19.6.md`、`docs/workstreams/m2-device.md`。

## 目标

1. **准备一个干净 Android 环境**：优先在已安装的 `D:\mygam\LDPlayer9` 上用 `ldconsole.exe` 创建全新实例（不要复用带未知模块的旧实例）；确认无 root 注入、无 LSPosed/第三方修改菜单。若新建失败，记录可复现错误后再尝试其他已有干净 Android 运行环境；不要花无限时间，卡住就报告具体命令与错误。
2. **安装正版 19.6.0 游戏**：优先从当前手机已安装的 `com.ztgame.bob` 用 `pm path` + `adb pull` 取出安装包（只读手机，不碰模块/数据），或使用来源可验证的官方 19.6.0 同签名 APK。保存到 ignored `ops/local/apk/`，不提交 APK；记录包名、versionName/versionCode、签名证书摘要。若多 split/安装失败，如实报告。
3. **E0 干净盘点**：仅在大厅、模式选择、规则说明、官方设置页做导航，不进入匹配/对局、不发送对局输入。确认 `巨星大逃杀` / `巨行星逃杀` / `巨行星模式` / `团战巨行星` 在当前客户端的真实标签、入口、开放状态和可见规则；采集脱敏文字和必要截图（原图仅放 ignored artifacts）。无法进入的页面记录 `unknown`，不得外推。
4. **更新交付**：新增 `docs/research/e0-client-19.6-clean.md`；在 `knowledge/profiles/e0-candidates.yaml` 中新增独立的 `clean_emulator_baseline` 段，或新增 `e0-clean-candidates.yaml`（避免覆盖已确认的污染记录）；更新 `docs/workstreams/m2-device.md` 的 M2D 结果、序列号匿名化、模拟器版本/分辨率、APK 来源与安装验证。只有实际看到的版本/标签/规则才写 `verified_for_version`，坐标仍不猜测。
5. 如果 LDPlayer 实例可用，记录后续标准启动/ADB 端口/关闭方式，方便 M3 训练场标定复用。不要提交任何账号昵称、UID、设备序列号、原始截图、APK 或日志。

## 验收

- 有干净环境创建/验证证据；能明确说明它是否真的无第三方注入。
- E0-clean 只写实际观察到的菜单/规则；对仍未见的模式保持 `unknown`。
- 游戏 19.6.0 身份/签名可核验，未提交私密或大文件。
- 不改主工作区、不修改或停用手机注入模块、不对任何匹配/对局输入；测试/检查通过后本地提交并汇报。

