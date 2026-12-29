# M4A — 离线训练营“吐孢子分身”教学配方执行器（core）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 性质：**仅限 QiuQiuCleanE0（LDPlayer 9.1.40，1920×1080，运行态 19.7.3(83001217)）训练营/技战室“吐孢子分身”教学**的确定性离线宏/执行器；不是对局技巧，不改 `knowledge/techniques.yaml` 的 `verified` 状态，不访问真实设备/模拟器/ADB。
- 新增：`src/qiuqiu/skills/training_camp.py`、`tests/skills/test_training_camp_macro.py`；未修改既有 `safety.py`/`state_machine.py`/`spec.py` 语义，只复用 `StopLatch`。

## 1. 公开 API

### 配方与 profile 校验

- `TrainingRecipeError(ValueError)`：profile/recipe 缺证、字段缺失或不匹配时 fail-closed。
- `SporeSplitTutorialRecipe.from_profile(path=None)` / `load_training_recipe(path=None)`：
  - 默认读取 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`（M3F 已验证配方）。
  - 严格校验后得到不可变 recipe：
    - `profile_id`、`runtime_version == "19.7.3(83001217)"`、`screen_width/height == 1920/1080`。
    - 固定坐标：`aim_start=(960,777)`、`aim_end=(1382,777)`（必须水平向右）、`spit_point=(1700,970)`、`split_point=(1827,973)`。
    - 固定时序：`move_lead_ms=80`、`move_hold_ms=400`、`post_move_wait_ms=550`（实测范围 500–600ms 的中点，recipe 只允许该区间）、`spit_count=3`、`spit_down_ms=80`、`spit_gap_ms=80`、`post_spit_wait_ms=850`、`split_down_ms=80`、`rounds=3`。
  - 校验门禁（任一缺失/不匹配均 `TrainingRecipeError`）：
    - `scope` 含 `技战室` 且明确 `非匹配`、`非真实对局`；
    - `environment` 横屏 1920×1080 且 `verified_for_version` 含当前 runtime；
    - `video_to_input_mapping` 1:1、0 旋转、中心 `(960,540)` 且已验证；
    - `training_scene.scene_kind == "吐孢子分身教学"`、`tutorial_completed is True`、`verified_for_version`/`tutorial_completion_verified_for_version` 含 runtime、`target_text_observed` 含 `完成吐孢子分身3次` 与 `0/3→3/3`；
    - `controls` 的 `spit_button`/`split_button`/`joystick_horizontal_aim` 存在、`base_resolution=[1920,1080]`、`verified_for_version` 含 runtime、坐标匹配；
    - `timings.spit_tap_ms/split_tap_ms == 80`、`split_trigger == "release"`、`spit_verified`/`split_verified` 为真且各自 `*_verified_for_version` 含 runtime；
    - `tutorial_completion_recipe` 的 `evidence_level == "tested"`、`verified_for_version` 含 runtime，`round_sequence` 文本可解析出 `保持400ms`、`等待约0.50–0.60s`、`连续3次吐孢子`、`间隔80ms`、`后等待0.85s`、`DOWN 80ms → UP（抬起触发）`；`joystick_horizontal_aim.action_tested` 可解析出 `down 80ms`。

### 后端、步骤与结果模型

- `TrainingInputBackend`（Protocol）：坐标级 `down(pointer_id, x, y)`、`move(pointer_id, x, y)`、`up(pointer_id)`、`stop_all()`。
  - 说明：已验证配方以 1920×1080 原始像素触摸事件定义（含按住拖动 400ms/80ms 点击），现有高层 `skills.safety.InputBackend`（move_vector/split/spit_pulse…）无法表达这些坐标/时长，因此本模块注入坐标级后端；它仍是纯离线协议，fake backend 用于测试，未来由设备适配器实现。
- `TutorialStep`：`offset_ms`（相对本轮起点）、`action`（`down`/`move`/`up`）、`pointer_id`、`x`、`y`、`label`；校验屏幕边界、动作合法性与坐标/up 约束。
- `build_round_plan(recipe, pointer_id=1) -> tuple[TutorialStep, ...]`：生成一轮的确定性计划。
- `TutorialRoundResult`：`round_number`（1..3）、`round_start_ms`、`round_end_ms`、`first_spit_down_ms`、`split_up_ms`、`action_count`、`first_spit_to_split_up_ms` 属性，传给显式 verify hook。
- `TutorialEvent`：轨迹（wait/down/move/up/verify_start/verify_failed/verified/abort/TUTORIAL_DONE 等）。
- `TutorialState`：`IDLE` / `RUNNING` / `VERIFYING` / `TUTORIAL_DONE` / `ABORTED`。

### `SporeSplitTutorialMacro`

构造（全部注入，无真实设备/无真实 sleep）：

```python
SporeSplitTutorialMacro(
    *,
    recipe: SporeSplitTutorialRecipe,
    backend: TrainingInputBackend,
    clock: Callable[[], int],          # 毫秒
    wait_ms: Callable[[int], None],    # 非阻塞调度/测试时钟快进；不得由宏内部 time.sleep
    verify_hook: Callable[[TutorialRoundResult], bool],  # 必须显式提供
    timeout_ms: int,                   # 必须为正整数；总超时
    pointer_id: int = 1,
    on_event: Callable[[TutorialEvent], None] | None = None,
)
```

- `run() -> TutorialState`：执行 3 轮；仅在每轮 `verify_hook` 明确返回 `True` 后进入下一轮/完成；第 3 轮验证通过后才进入 `TUTORIAL_DONE` 并写入 `TUTORIAL_DONE` 轨迹事件。返回 `False` 立即 `ABORTED`（`VERIFICATION_FAILED`），不继续下一轮；返回非 bool 视为异常并释放。
- `stop(reason=AbortReason.CANCELLED, detail="") -> bool`：任意时刻抢占，调用 `StopLatch` → `backend.stop_all()`（幂等，重复 stop 不重复释放；`stop_all` 失败记录在 `stop_error`，后续 stop 可重试）；终态后不再产生任何输入。
- 属性：`state`、`abort_reason`、`abort_detail`、`stop_calls`、`stop_error`、`verify_calls`、`rounds_verified`、`trace`、`started_at_ms`、`deadline_at_ms`、`recipe`。
- `with` 上下文退出时若未终态则 `stop()` 释放输入。

## 2. 精确时序事件表（每轮，默认 `post_move_wait_ms=550`）

| offset(ms) | 事件 | pointer | 坐标 | label / 说明 |
|---:|---|---:|---|---|
| 0 | down | 1 | (960, 777) | `aim_start`：步骤1水平右移起点 |
| 80 | move | 1 | (1382, 777) | `aim_move`：80ms 后拖到终点（必须水平向右） |
| 480 | up | 1 | — | `aim_up`：MOVE 后保持 400ms 抬起 |
| 1030 | down | 1 | (1700, 970) | `spit_1_down`：UP 后等待 550ms（实测 500–600ms 范围中点） |
| 1110 | up | 1 | — | `spit_1_up`：DOWN 80ms |
| 1190 | down | 1 | (1700, 970) | `spit_2_down`：间隔 80ms |
| 1270 | up | 1 | — | `spit_2_up` |
| 1350 | down | 1 | (1700, 970) | `spit_3_down`：间隔 80ms |
| 1430 | up | 1 | — | `spit_3_up`（第 3 口后同样计 80ms gap，整段吐孢子 480ms ≈ 口述 0.48s） |
| 2360 | down | 1 | (1827, 973) | `split_down`：第 3 口后 80ms gap + 850ms 等待 → 分身按钮 DOWN 80ms |
| 2440 | up | 1 | — | `split_up`：抬起触发（`split_trigger=release`） |

- 单轮 11 个触摸事件、总长 **2440ms**；首口吐孢子 DOWN（1030）→ 分身 UP（2440）= **1410ms**，与 M3F 录像实测“吐孢子开始到分身约 1.43–1.44s”（含循环开销）一致。
- 3 轮连续（轮间无额外固定等待，verify hook 负责确认计数/过渡）：t=0 开始，轮 1 结束 2440ms，轮 2 结束 4880ms，轮 3 结束 7320ms；**每轮第一个触摸事件都是 `down (960,777) → move (1382,777) → up`**，成功后不会直接连吐/分身（M3F 实测未右移会被忽略）。
- `post_move_wait_ms` 默认 550ms（500–600ms 区间中点）；如未来需要固定 500 或 600ms，只能通过 `dataclasses.replace(recipe, post_move_wait_ms=500/600)` 在已验证区间内调整，`from_profile` 固定取中点。其余常量不可由调用方随意改动。

## 3. 状态机与安全语义

```text
IDLE ──run()──> RUNNING ──每轮计划完成──> VERIFYING
                  ▲                            │ verify_hook == True
                  └────────── 未满3轮 ─────────┤
                                               └─ 第3轮 True ──> TUTORIAL_DONE (explicit only)
任意非终态 ── stop / timeout / exception / verify False / non-bool ──> ABORTED + stop_all()
```

- **显式验证**：不凭“已发送”宣告完成；`verify_hook` 为必填参数。仅第 3 轮 hook 返回 `True` 才进入 `TUTORIAL_DONE` 并追加 `TUTORIAL_DONE` trace；`verify_hook` 返回 `False` → `ABORTED`（`AbortReason.VERIFICATION_FAILED`），返回非 bool → 异常释放；hook 抛异常 → 释放后重新抛出。
- **取消/stop**：运行前/等待中/动作间/验证前均可 `stop()`；通过共享 `StopLatch` 调用 `stop_all()` 恰好一次（除非 stop_all 失败后重试）；重复 `stop()` 幂等；终态后 `run()` 不再发任何输入。
- **异常释放**：后端 `down/move/up` 异常、wait 异常、verify 异常、clock/wait 合同异常（wait 提前返回导致时钟未到计划时刻）均进入 `ABORTED`、调用 `stop_all()` 后重新抛出原异常；`stop_all` 自身异常记录到 `stop_error` 不掩盖原异常。
- **超时**：`timeout_ms` 为总超时；每个事件/等待前后用注入 clock 检查 `elapsed > timeout_ms`，超时即 `ABORTED`（`AbortReason.TIMEOUT`）+ `stop_all()`，不再执行下一个事件/下一轮；clock 倒退视为异常。
- **等待函数**：宏内部不导入/调用 `time.sleep`；`wait_ms` 必须推进/提供等价时钟（测试用 fake clock 快进；未来运行时用非阻塞调度器），调用方需在返回到期后确保 clock 到达目标时刻，否则宏以异常 fail-closed。
- **无真实设备**：本模块不导入 `qiuqiu.device.*`、不启动 scrcpy/ADB/模拟器，不依赖截图/模型/APK；测试完全使用 fake backend/clock/wait/hook。

## 4. 边界的显式表达

- 命名/文档/校验共同标明：这是 “QiuQiuCleanE0 训练营技战室·吐孢子分身教学配方执行器”，不是对局宏。
- `from_profile` 强制 scope 含“技战室/非匹配/非真实对局”，并校验 runtime/坐标/verified；不匹配 profile、缺失 `tutorial_completed`、坐标或时序改动、verified 列表为空均直接拒绝，不构造 recipe。
- 本模块不读取/修改任何游戏设置，不更新 `knowledge/techniques.yaml` 或任何 `verified_for_version`；M3F profile 只读使用。
- 对局内禁止调用：未来设备适配层需在调用前再次通过训练场景/前台门禁（例如 `TrainingSceneGuard`）与显式授权；该适配不在本卡实现。

## 5. 测试结果

- `tests/skills/test_training_camp_macro.py`：**20 passed**，覆盖：
  - 真实 profile 加载与精确字段；单轮计划 11 步与 0→2440ms 全部 offset；
  - 3 轮连续事件精确顺序/间隔（33 个触摸事件、0/2440/4880 起始、7320ms 完成）；每轮重新水平右移；
  - `TUTORIAL_DONE` 仅由显式 verify hook 在第 3 轮确认后发出；verify False（任一轮）不继续下一轮；verify 非 bool/异常释放；
  - stop 运行前/等待中抢占释放、重复 stop 幂等、stop_all 失败记录与重试；
  - backend 异常、wait 异常释放且不继续；
  - 超时（轮内与轮间）中止且不继续下一轮；
  - 构造器缺 verify hook/非法 timeout/pointer_id 拒绝；
  - monkeypatch `time.sleep` 证明无真实 sleep；
  - profile 版本/坐标/verified/tutorial_completed/scope/时序文本等 20+ 变异拒绝；直接 recipe 非法值拒绝。
- ruff：`ruff check src tests tools` → All checks passed（最终全仓检查见提交前记录）。
- 未修改既有 `tests/` 语义（只新增本测试文件）。

## 6. 尚未接入 / 下一步

- **设备后端适配**：把 `TrainingInputBackend` 接到 `ScrcpyTouchController`/`device.calibration.PlanController`（`down/move/up` + `stop_all`→`release_all`/`close`），并在设备侧增加训练场景/前台 `TrainingSceneGuard` 与显式授权门禁（禁止在对局或未确认场景调用）。
- **真实 verify hook**：轮间等待“操作成功!/计数 1/3→2/3→3/3/训练完成”UI 变化，确认成功后再允许下一轮；当前测试用 fake hook/结果确认。不要凭动作已发送或固定时间猜完成。
- **运行时等待函数**：用非阻塞调度器/事件循环集成 `wait_ms`，保持 `stop`/超时抢占；实时视觉确认可接入 `ScreenStateProvider`（待设备/视觉任务卡）。
- **不修改**：现有 `state_machine.py` 语义、`safety.py`、知识 `verified` 状态、profile 文件；无对局宏、无设置自动修改。
- 下一阶段：在获得设备任务卡/授权后，用 M3F 已验证坐标在 QiuQiuCleanE0 训练营做只读回放回归（先 fake/回放测试，再受控设备验证），不在真实排位/对局调用。
