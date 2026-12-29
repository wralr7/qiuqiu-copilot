# M4A — 离线训练营宏：把已验证的“吐孢子分身”配方编成可取消执行器

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进至最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB**。只改分配路径与 `docs/workstreams/m4-core-training-macro.md`、相关测试；不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`AGENTS.md`、`STATE.md`、`knowledge/profiles/ldplayer-clean-19.7.3.yaml`（M3F 配方）、`src/qiuqiu/skills/{safety,state_machine,spec}.py`、`src/qiuqiu/device/calibration.py`（只读接口）、`docs/workstreams/m3-device-training.md` M3F。

## 目标

实现**仅限训练营教学**的确定性宏（不是对局技巧，不改变 `techniques.yaml` 的 `verified` 状态）：

1. 新增 `src/qiuqiu/skills/training_camp.py`：
   - 定义 `SporeSplitTutorialRecipe`（或等价）与从 profile 读取/校验的构造器；必须固定/校验 `runtime_version == "19.7.3(83001217)"`、`tutorial_completed: true`、对应坐标与 `verified_for_version`，缺失或不匹配时 fail-closed。
   - 实现 `SporeSplitTutorialMacro`（纯状态机/计划执行器，不依赖真实设备）：按已实测配方生成动作计划：
     `horizontal move (960,777)→(1382,777) hold 400ms → wait 0.50–0.60s → 3× spit at (1700,970) [80ms down,80ms gap] → wait 0.85s → split at (1827,973) [80ms down,up]`；
     成功后下一轮必须重新水平右移；支持 3 轮完成后发出 `TUTORIAL_DONE` 判定（仅由显式 verify hook / fake 结果确认，不凭“已发送”宣称完成）。
   - 注入 `InputBackend`/时钟/等待函数；取消/异常/超时/停止必须调用 `stop_all()`（复用 `StopLatch` 或同语义），无真实 `sleep`（测试时钟可快进），不得卡住事件循环；不执行任何未验证动作。
   - 明确边界：这是“QiuQiuCleanE0 训练营吐孢子分身配方执行器”，仅用于后续设备集成/回放测试；严禁在真实对局或未匹配 profile 调用（用类型/命名/文档/校验表达）。
2. 测试 `tests/skills/test_training_camp_macro.py`：精确事件顺序与间隔（用 fake clock/backend）、三轮调用每次重新右移、取消/stop 抢占释放、异常释放、profile 版本/坐标/verified 缺失拒绝、超时/外部失败不继续下一轮。保持现有 358+ 测试通过。
3. `docs/workstreams/m4-core-training-macro.md`：API、时序事件表、边界、测试结果、下一步（接设备后端/运行时）。不修改 `knowledge/*.yaml`、不改现有 `state_machine.py` 语义（如需小修说明理由与兼容性）。

## 验收

- fake backend 上可重放精确的三轮配方，所有安全/取消/版本门禁有测试；无真实设备访问、无对局宏；全仓 pytest/ruff 通过，本地提交汇报。

