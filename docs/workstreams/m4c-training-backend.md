# M4C — 训练营宏的设备后端适配器（离线代码）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：离线适配层。把 M4A 的坐标级 `TrainingInputBackend` 适配到注入的 `ScrcpyTouchController`/同协议控制器接口；**不导入或启动真实 ADB/scrcpy 会话、不开 socket、不启进程、不访问设备/模拟器**。
- 新增：`src/qiuqiu/device/training_backend.py`、`tests/device/test_training_backend.py`、本文件。未修改 `calibration.py`、`scrcpy_protocol.py`、`scrcpy.py`、`training_camp.py` 或任何 `knowledge/*.yaml`；未接入 `run()`/verify hook 到真实设备。

## 1. 公开接口

### `ScrcpyTrainingBackend`

实现 M4A 的 `qiuqiu.skills.training_camp.TrainingInputBackend`（`isinstance` 可检查）：

- `down(pointer_id, x, y)`、`move(pointer_id, x, y)`、`up(pointer_id)`、`stop_all()`。
- 构造：`ScrcpyTrainingBackend(controller, *, guard=None, frame_width=1920, frame_height=1080, screen_width=1920, screen_height=1080, quarter_turns_clockwise=0)`。
- `controller`：注入的控制器对象，需具备可调用的 `down(pointer_id, x, y)`、`move(pointer_id, x, y)`、`up(pointer_id)`（`TouchController` Protocol）；兼容 `ScrcpyTouchController`，测试用 `FakeTouchController` 或仅有这三个方法的最小对象。
- `guard`：可选 `Callable[[], None]`，例如设备侧包装的 `TrainingSceneGuard.assert_...`；每次 `down/move/up` 发送前调用。
- 只读属性：`viewport_mapping`、`active_pointer_ids`、`active_positions`、`last_cleanup_error`。
- 异常：
  - `TrainingBackendError(RuntimeError)`：几何/映射/指针/坐标/状态非法。
  - `TrainingBackendCleanupError(TrainingBackendError)`：清理时仍有指针释放失败；含 `failed_pointers`（`(pointer_id, exception)` 元组）与 `failed_pointer_ids`。

## 2. 映射与坐标前提（fail-closed）

仅接受已验证的 QiuQiuCleanE0 训练映射：

- `frame_width/height == 1920/1080`、`screen_width/height == 1920/1080`、`quarter_turns_clockwise == 0`（`bool` 亦拒绝）。
- 复用 `qiuqiu.device.calibration.ViewportMapping` 并验证 `(0,0)`、`(960,540)`、`(1919,1079)` 均为恒等映射；否则 `TrainingBackendError`。
- 若注入 controller 暴露 `screen_width/screen_height`，必须分别等于 `1920/1080`；不暴露（最小协议对象）则跳过该检查。
- controller 缺 `down/move/up` 或 guard 非可调用 → `TypeError`。
- 坐标必须是整数（拒绝 `bool`、`float`、字符串等），且 `0 <= x < 1920`、`0 <= y < 1080`；经 `ViewportMapping.frame_to_screen` 映射后再校验屏幕边界。任何不合法直接 `TrainingBackendError`，**不调用 guard、不向 controller 发送**。
- 指针须为非 `bool` 的非负整数且 `<= (1 << 63) - 1`；重复 `down`、未知指针 `move/up` 均 `TrainingBackendError`，不发送触摸、不改变状态。
- 当前适配器不读取 profile/版本文件；runtime/坐标/配方门禁仍由 M4A `SporeSplitTutorialRecipe.from_profile()` 在构造宏前强制，适配层只守 1920×1080/0 旋转身份映射。

## 3. guard 顺序与失败路径

每次 `down/move/up` 的顺序：

1. 校验 `pointer_id`、活动状态；`down/move` 校验/映射坐标。
2. 调用 `guard()`（若注入）。guard 抛错：被拒绝的触摸**不发送**；若已有活动触点则调用 `stop_all()` 释放，随后原样重抛 guard 异常（保持 traceback）。
3. 调用 controller 的对应方法；成功后更新 `_active`（`down` 记录按下位置、`move` 更新位置、`up` 移除）。
4. controller 方法抛错：先 `stop_all()` 清理全部已知指针，再原样重抛 controller 异常。若清理也失败，则通过 `add_note` 和异常上的 `cleanup_error` 属性附注 `TrainingBackendCleanupError`，并记录 `last_cleanup_error`；**原异常仍是抛出的异常**。清理不彻底时失败指针保留在 `_active` 供重试。
5. `stop_all()` 不调用 guard；无活动触点时直接返回（幂等）。

## 4. 活动触点与 `stop_all` 语义

- 适配器自有 `_active: dict[int, tuple[int, int]]`，按首次成功 `down` 顺序保存。
- `stop_all()`：逆序（LIFO）逐个调用 `controller.up(pointer_id)`；某个释放失败仍继续尝试其余已知指针，最后抛 `TrainingBackendCleanupError` 并仅保留失败指针（成功释放的移除）。全部成功则清空集合、清除 `last_cleanup_error` 并正常返回。
- 释放失败后可再次 `stop_all()` 重试，只对仍失败的指针发送 `up`；全部释放后再次 `stop_all()` 为空操作。
- 成功 `down` 之后 controller 异常（例如后续 `up` 失败）时，清理会再次尝试释放该 pointer；若 controller 为瞬时失败，清理成功且原异常重抛、活动集合清空；若持续失败，活动指针保留并上报 cleanup error。

## 5. 与 M4A 宏的集成（fake 驱动）

测试用真实 `SporeSplitTutorialRecipe.from_profile()`、`SporeSplitTutorialMacro`、`ScrcpyTrainingBackend` 与 fake controller/guard/clock/wait/verify hook 完整运行 3 轮：

- controller 共收到 **33** 个触摸动作，与 `build_round_plan` 每轮 11 个事件完全一致：
  `down(960,777)` → `move(1382,777)` → `up` → 3× `down(1700,970)/up` → `down(1827,973)` → `up`；每轮重新从 `(960,777)` 水平右移。
- guard 调用 **33** 次（每次触摸前一次）；结束 `controller.active == set()`、`backend.active_pointer_ids == ()`、`last_cleanup_error is None`；时钟 **7320ms**；`verify_hook` 3 次且 `TUTORIAL_DONE` 仅在第 3 轮显式返回 True 后发出；完成后额外 `stop_all()` 不产生重复释放。
- 中途 `stop()`（等待回调）→ 活动触点通过适配器 `stop_all()` 释放为 `up(1)`，宏 `ABORTED/CANCELLED`，不再发送后续动作。
- guard 在第 3 次触摸（aim `up`）拒绝 → 被拒绝的 `up` 不发送，清理 `up(1)` 释放活动指针，宏 `ABORTED` 并重抛 `TrainingGateError`，不继续后续动作。
- controller 在吐孢子 `down` 抛 `ScrcpyProtocolError` → 宏中止并重抛，后续无任何触摸。
- 所有测试 monkeypatch `subprocess.Popen/run`、`socket.socket/create_connection`、`AdbClient`、`ScrcpySession`、`ScrcpyTouchController.__init__` 为禁止调用，完整 3 轮运行通过，证明未启动真实 ADB/scrcpy 会话或网络。

## 6. 测试结果

- `.venv\Scripts\python.exe -m pytest tests\device\test_training_backend.py -q` → **55 passed**。
- 全仓 pytest 与 ruff 结果见提交前记录（提交后同步到 `ops/local/worker-report.md`）。

## 7. 为什么仍需设备任务卡才能 live 验证

本卡只完成离线适配与 fake 验证，**不能**据此宣称可对真实客户端安全执行：

- 未连接/启动任何模拟器或 ADB；未验证在真实 `ScrcpyTouchController` 的 socket 写失败、超时、断开时的具体 `ScrcpyProtocolError`/`CleanupError` 行为。
- 未接入真实 `TrainingSceneGuard`（前台/训练场景确认）与界面计数 verify hook；当前 guard 与 verify 均为注入的 fake。
- 未验证真实设备上的时序/事件循环调度（`wait_ms` 当前由调用方提供，测试用同步快进时钟）以及 scrcpy 控制 socket 的背压/延迟。
- 未做任何匹配或真实对局验证；此适配器仅服务于 QiuQiuCleanE0 训练营“吐孢子分身”教学配方（runtime `19.7.3(83001217)`）。
- 因此 live 集成（连接 scrcpy、注入真实 guard/verify hook、真实时钟与事件循环）必须在后续设备任务卡授权后单独实施与验证；在此之前保持离线/fake 边界。

## 8. 下一步

- 后续设备任务卡：在 QiuQiuCleanE0 上以只读/受控方式把 M4A 宏 + 本适配器接到真实 `ScrcpyTouchController`，先 dry-run/回放，再验证训练场景 guard 与界面 verify hook。
- 把 GUI/视觉计数确认与 `ScreenStateProvider` 接入 verify hook；不要凭动作已发送或固定时间猜完成。
- 保持 fail-closed：geometry/profile/guard/verify 缺失一律拒绝；无真实设备访问时仅跑 fake 测试。
