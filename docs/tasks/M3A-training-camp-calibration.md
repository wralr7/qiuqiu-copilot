# M3A — 训练营基础操作与输入标定（独占干净模拟器）

工作树：`D:\QiuQiuCopilot-wt-device`（lead 已快进到 M2 最终 main），分支 `feat/m2-device`。你独占 `QiuQiuCleanE0` 模拟器与当前 USB 手机；**不要操作手机上的 LSPosed/第三方模块**。只允许进入训练营/技战室做基础操作标定，**不得开始匹配或进入真实对局**。不改共享文件（AGENTS/README/STATE/pyproject/共享 `__init__.py`）；完成后写本 worktree 的 `ops/local/worker-report.md`、本地提交并汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/research/e0-client-19.6-clean.md`、`docs/research/techniques-basics.md`、`docs/research/validation-plan.md` 的 E3/E4、`docs/workstreams/m2-device.md`、现有 `src/qiuqiu/device/*`。

## 目标

1. 用 `D:\mygam\LDPlayer9\ldconsole.exe launch --name QiuQiuCleanE0` 启动干净实例，等待 `adb devices -l`（本次可能是 `emulator-5556`）；确认前台为 `com.ztgame.bob`、运行态版本仍为热更后的 `19.7.3(83001217)`。不要复用旧 `leidian0`，不改手机模块。
2. 仅通过大厅/菜单进入 **训练营/技战室** 或可用的新手教学/自由练习页；不要点“开始比赛/立即开局/立即参与”等匹配入口。若教学会自动注入手势，先记录并避开或在非自动阶段测试；若无法安全进入可操作的基础练习，记录具体 UI/原因。
3. 在训练营环境用现有 `ScrcpySession` / `ScrcpyTouchController` 做基础输入标定，目标是建立可复现的 **设备输入配置候选**：
   - 方向：游戏横屏后视频帧尺寸/朝向、scrcpy 坐标与截图/输入坐标映射；无 root 的摇杆按下滑动是否产生持续位移。
   - 停球：轻点屏幕回中/停球是否可观察（截图/位置变化），不要假设一次就成功。
   - 分身：默认 `抬起分身` 设置下，定位分身按钮（归一化坐标/像素候选），一次真实触发并观察球数变化；记录操作阶段和证据图（只放 ignored artifacts）。
   - 吐球：定位吐球/孢子按钮，测试单次点按与短按（例如 80–150ms）是否出现孢子或可见体重/球体变化；若失败，记录候选位置与观察，不硬写“已校准”。
   - 所有注入都必须经过安全门：仅 `com.ztgame.bob` 前台、明确处于训练营、结束/异常逆序抬起全部触点。测试后停止注入并关闭模拟器（或记录保持打开是否有必要）。
4. 产物：
   - 在 `knowledge/profiles/ldplayer-clean-19.7.3.yaml` 写候选配置：`base_apk`、`runtime_version`、分辨率/密度/朝向、`evidence_level`、每项坐标/时序的 `verified_for_version`（只写实际验证通过的 runtime 版本）、未验证项保持空；不要写猜测坐标。
   - 代码：在现有 `src/qiuqiu/device/` 与 `tools/device_probe/` 增加可复现的离线映射/标定辅助（纯函数优先，坐标归一化、旋转映射、触点计划校验），测试放 `tests/device/test_training_calibration.py`；不要破坏既有 30 项测试。
   - `docs/workstreams/m3-device-training.md`：步骤、命令、截图索引（脱敏）、实测结果、失败与限制、是否达到基础操作门禁。
5. 不提交 APK、原始截图、个人昵称/UID、设备序列号/日志；原始证据只放本 worktree ignored `artifacts/`。

## 验收

- 有实际训练营界面/操作证据，且没有进入匹配/对局；没有修改手机注入层。
- 至少报告每个基础输入的真实结果（成功或有证据的失败），不是只编译/猜坐标。
- 坐标/时序带 runtime 版本与置信；安全门/释放清理有测试；既有测试+新增测试通过，ruff 通过。
- 本地提交并汇报 commit、已验证/未验证项、模拟器当前状态与下一步。

