# M4C — 训练营宏的设备后端适配器（离线代码）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB**；只写代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/skills/training_camp.py`、`src/qiuqiu/device/calibration.py`、`src/qiuqiu/device/scrcpy_protocol.py`、`src/qiuqiu/device/scrcpy.py`、`docs/workstreams/m4-core-training-macro.md`、`docs/workstreams/m3-device-training.md`。

## 目标

1. 新增 `src/qiuqiu/device/training_backend.py`（或等价独立文件，不改已有语义）：
   - `ScrcpyTrainingBackend` 实现 M4A 的坐标级 `TrainingInputBackend`（`down(pointer_id,x,y)`、`move`、`up`、`stop_all`），委托给注入的 `ScrcpyTouchController` 或同协议接口；不要导入/启动真实 ADB/scrcpy，不写真实设备代码路径。
   - 每次触摸前可注入 `guard: Callable[[], None]`（例如设备侧的 `TrainingSceneGuard.assert_...`）；guard 抛错即不发送，若已有活动触点则 `stop_all()` 清理并重抛。
   - 维护本后端活动触点集合，处理重复 down/up、未知指针、控制器异常；`stop_all` 幂等、必须在底层异常时仍尝试释放全部已知指针（能报告 cleanup error），成功时所有集合清空。
   - 坐标转换/校验复用现有 `calibration` 的映射接口；明确 1920×1080/0 旋转前提与 fail-closed。
   - 不把 `run()`/verify hook 接到真实设备；只提供适配层。
2. 测试 `tests/device/test_training_backend.py`（fake touch controller/guard）：精确 down/move/up 调用参数、guard 拒绝不发送、异常后清理与重抛、重复/未知指针、stop_all 幂等及底层失败上报、坐标非法拒绝；确保未触发 ADB/网络/真实文件。保持全仓 394+ 测试通过。
3. 更新 `docs/workstreams/m4c-training-backend.md`：接口、映射、失败路径、为何仍需设备任务才能 live 验证。不要改 `knowledge/*.yaml`、不生成对局宏。

## 验收

- 适配器在 fake controller 上可完整驱动 M4A 计划，安全门/清理路径充分；无真实设备访问；pytest/ruff 通过，本地提交汇报。

