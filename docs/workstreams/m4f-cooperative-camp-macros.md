# M4F — 离线训练营合作四分宏：直线四分中合 + 四方四分中合

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：**仅限 QiuQiuCleanE0（LDPlayer 9.1.40，1920×1080，运行态 `19.7.3(83001217)`）训练营/技战室合作技巧教学**的确定性离线宏；不是对局技巧，不更新 `knowledge/techniques.yaml`，不访问设备/模拟器/ADB，不修改 M4A/M4C 既有语义。
- 新增：`src/qiuqiu/skills/cooperative_camp.py`、`tests/skills/test_cooperative_camp_macros.py`、本文件；未修改 `knowledge/*.yaml`、`training_camp.py`、`training_backend.py` 或共享文件。
- 配方来源：`knowledge/profiles/ldplayer-clean-19.7.3.yaml` 的 `training_tutorials_m3h.line_four_part` / `four_way_four_part`（均 `status: completed`、`evidence_level: tested`、`verified_for_version: ["19.7.3(83001217)"]`）与 `docs/workstreams/m3-device-training.md` M3H 节。

## 1. 公开 API

### 配方（不可变，严格校验）

- `CooperativeRecipeError(ValueError)`：profile/recipe 缺失、版本/坐标/时序/状态/verified 不匹配时 fail-closed。
- `LineFourPartRecipe.from_profile(path=None)`、`FourWayFourPartRecipe.from_profile(path=None)`、`load_cooperative_recipes(path=None) -> (line, four)`：
  - 默认读取 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`。
  - 严格校验：`runtime_version == "19.7.3(83001217)"`；`environment` 横屏 1920×1080 且 `verified_for_version` 含运行态；`video_to_input_mapping` 1:1、0 旋转、中心 `(960,540)` 且已验证；顶层 `scope` 含 技战室/非匹配/非真实对局；`training_tutorials_m3h.scope` 含 技战室/未匹配/未进真实对局/运行态。
  - **两个教学条目同时校验**（任一缺失会使加载失败）：`card_name`、`status == "completed"`、`evidence_level == "tested"`、`verified_for_version` 含运行态、`target_text_observed` 含 `完成<card>3次` 与 `0/3…3/3`、`completion_text_observed == "训练完成"`、`completion_badge_observed == card_name`、`tutorial_steps_observed` 三步。
  - 从 `controls` / `recipe_verified` 文本解析并与已验证常量逐项比对（坐标、按下时长、保持/等待时间、弧线点/步长、连点次数/间隔、方向文字等）；任何缺失、改写或越界均 `CooperativeRecipeError`。直接构造 recipe 也在 `__post_init__` 做同等校验；`FourWayFourPartRecipe.offset_settle_ms` 允许记录区间 `[350, 650]`，profile 加载取重置/过渡态推荐值 **650ms**。
- 配方字段（来自 M3H profile）：
  - 共用：`joystick_start=(500,800)`、`joystick_right=(620,800)`、`split_point=(1827,973)`、`stop_point=(320,880)`、`move_lead_ms=80`、`split_down_ms=80`、`stop_down_ms=60`、`split_click_count=8`、`split_gap_ms=170`、`rounds=3`。
  - `LineFourPartRecipe`：`starts=2`、`hold_ms=250`、`hold_after_split_ms=120`、`start_gap_ms=350`、`post_stop_wait_ms=350`。
  - `FourWayFourPartRecipe`：`arc_points=((610,840),(580,880),(540,905),(500,920))`、`offset_settle_ms=650`、`hold_before_rotate_ms=1200`、`arc_step_ms=50`、`pre_second_split_wait_ms=250`、`post_second_split_wait_ms=650`、`post_stop_wait_ms=400`。
- `CooperativeStep(offset_ms, action, pointer_id, x, y, label)`：轮内相对偏移（ms），`down/move/up`，坐标在 1920×1080 内。
- `build_line_round_plan(...)`、`build_four_way_round_plan(...)`、`build_round_plan(...)`：默认 `joystick_pointer_id=1`、`split_pointer_id=2`，可覆盖为非负且不同的指针 id；返回 28/29 个事件的不可变计划。
- `CooperativeRoundResult`：传给 verify hook 的轮结果，含 `tutorial_id`、`card_name`、`round_number`、`total_rounds`、`round_start_ms`、`round_end_ms`、`action_count`、`setup_split_down_ms`（两次起手/两次方向分裂的按下时刻，绝对时钟 ms）、`stop_tap_down_ms`、`stop_tap_up_ms`、`stream_first_down_ms`、`stream_last_up_ms`，以及属性 `round_duration_ms`、`stream_duration_ms`。

### 执行器

- `CooperativeCampMacro`（通用）、`LineFourPartMacro`（仅直线 recipe）、`FourWayFourPartMacro`（仅四方 recipe）：
  - 构造：`recipe`、`backend`（M4A `TrainingInputBackend`：`down/move/up/stop_all`）、`clock`、`wait_ms`、`verify_hook`、`timeout_ms`、可选 `joystick_pointer_id=1`、`split_pointer_id=2`、`on_event`。
  - `verify_hook` 必填可调用；`timeout_ms` 必须为正整数；backend 须实现 `down/move/up/stop_all`；不满足即拒绝。
  - 状态复用 `TutorialState`：`IDLE → RUNNING → VERIFYING → TUTORIAL_DONE | ABORTED`；复用 `AbortReason`、`StopLatch`、`TutorialEvent`。
  - 只读属性：`recipe`、`steps`、`state`、`abort_reason`、`abort_detail`、`stop_error`、`stop_calls`、`verify_calls`、`rounds_verified`、`trace`、`started_at_ms`、`deadline_at_ms`。
  - `run()` 仅可启动一次（终态再调用返回终态）；`stop(reason, detail)` 抢占并返回是否由活动变为中止；支持 `with` 上下文，未完成退出自动 `stop(CANCELLED, "context exit")`。
  - **无真实 `sleep`**：所有等待通过注入的 `wait_ms(delay_ms)`；`clock` 返回整数毫秒。

## 2. 精确事件时间线（每轮）

指针约定：指针 1 = 摇杆/停球（`down/move/up`），指针 2 = 分裂按钮 `(1827,973)`。时间均为相对本轮起点 `round_start_ms` 的毫秒偏移；同一时间戳按表中顺序发送。

### 2.1 直线四分中合（`line_four_part`）

每轮 28 个事件，总时长 **4000ms**；三次成功（verify 立即返回）三轮起点为 0/4000/8000，总时钟 12000ms。

| offset_ms | 指针 | 动作 | 坐标 | 标签/含义 |
|---|---|---|---|---|
| 0 | 1 | down | (500,800) | setup_start1_aim_down：第一次独立起手 |
| 80 | 1 | move | (620,800) | setup_start1_aim_move：水平右拖 |
| 330 | 2 | down | (1827,973) | setup_start1_split_down：指针1保持中按下分裂 |
| 410 | 2 | up | — | setup_start1_split_up（抬起触发分裂） |
| 530 | 1 | up | — | setup_start1_aim_up：指针1保持120ms后抬起 |
| 880 | 1 | down | (500,800) | setup_start2_aim_down：第二次独立起手（间隔350ms后） |
| 960 | 1 | move | (620,800) | setup_start2_aim_move |
| 1210 | 2 | down | (1827,973) | setup_start2_split_down |
| 1290 | 2 | up | — | setup_start2_split_up |
| 1410 | 1 | up | — | setup_start2_aim_up |
| 1760 | 1 | down | (320,880) | stop_down：轻点摇杆停球（不拖动） |
| 1820 | 1 | up | — | stop_up（60ms） |
| 2170 + 250·k（k=0…7） | 2 | down | (1827,973) | stream_{k+1}_split_down：不碰摇杆连点分裂 |
| 2250 + 250·k（k=0…7） | 2 | up | — | stream_{k+1}_split_up（DOWN 80ms，UP→下一 DOWN 间隔170ms） |

- 最后事件 `stream_8_split_up` 在 4000ms；该轮 `verify_hook(round_result)` 立即在 4000ms 调用。
- 每轮开头重新 `down(1,500,800)`；两次独立起手之间指针 1 已抬起；第 3 阶段全程不触碰指针 1。

### 2.2 四方四分中合（`four_way_four_part`）

每轮 29 个事件，总时长 **5430ms**；三次成功三轮起点 0/5430/10860，总时钟 16290ms。

| offset_ms | 指针 | 动作 | 坐标 | 标签/含义 |
|---|---|---|---|---|
| 0 | 1 | down | (500,800) | offset_down：右偏起手 |
| 80 | 1 | move | (620,800) | offset_move：水平向右（重置态等待 650ms） |
| 730 | 2 | down | (1827,973) | setup_split1_down：指针1保持中第一次分裂 |
| 810 | 2 | up | — | setup_split1_up |
| 2010 | 1 | move | (610,840) | arc_move_1：指针1保持 1200ms 后开始顺时针弧线 |
| 2060 | 1 | move | (580,880) | arc_move_2（每步 50ms） |
| 2110 | 1 | move | (540,905) | arc_move_3 |
| 2160 | 1 | move | (500,920) | arc_move_4（旋转 90° 到正下方） |
| 2410 | 2 | down | (1827,973) | setup_split2_down：等待 250ms 后第二次分裂 |
| 2490 | 2 | up | — | setup_split2_up |
| 3140 | 1 | up | — | aim_release：等待 650ms 后抬起摇杆指针 |
| 3140 | 1 | down | (320,880) | stop_down：随即停球轻点（同一时间戳，顺序先 up 后 down） |
| 3200 | 1 | up | — | stop_up（60ms） |
| 3600 + 250·k（k=0…7） | 2 | down | (1827,973) | stream_{k+1}_split_down：等待 400ms 后连点分裂 |
| 3680 + 250·k（k=0…7） | 2 | up | — | stream_{k+1}_split_up（DOWN 80ms，间隔170ms） |

- 最后事件 `stream_8_split_up` 在 5430ms；`verify_hook` 随后调用。
- 指针 1 从偏移 0 一直保持到 3140ms（跨越弧线 MOVE 与两次指针2分裂），随后释放并用同一指针 1 做停球轻点；偏移 3140 的 `up(1)` → `down(1,320,880)` 按计划顺序在同一毫秒发送，等待间隔为 0 时不会调用 `wait_ms(0)`。

### 2.3 与 profile 记录的对应说明

- **四方右偏稳定等待**：profile 记录“稳定等待 ≥0.35s（建议 0.6s）”，失败模式/成功轮记录重置态加到 **0.65s**；docs 给出区间 0.35–0.65s。recipe 采用 **650ms**；dataclass 允许 `[350,650]`，profile 加载固定取 650。
- **指针1释放时机**：profile 的 `recipe_verified` 未明确写出四方第二次分裂后何时抬起指针 1；success-run 证据文件名 `four_rd_after_split2.png` → `four_rd_released.png` 显示分裂结算后再释放，且“等待约0.65s → 形成四球方阵+步骤推进到停球”之后是停球轻点。本实现将释放定在 0.65s 等待结束时、停球点击之前（同为 3140ms，先 up 后 down），让同一指针 1 完成停球轻点。
- **连点间隔**：`间隔170ms` 按“UP→下一 DOWN”解释，单次周期 `80+170=250ms`；8 次动作从首次 DOWN 到末次 UP 为 **1830ms**。profile 的“整段约2.5s / 约2.5–3s 内出现操作成功”包含游戏结算/识别延迟；宏不额外盲等，改由显式 `verify_hook` 确认。
- **轮间过渡**：profile 记录成功后约 3s 自动出现“第2次/第3次训练开始”。宏**不内置固定轮间等待**；`verify_hook` 必须负责等待/观察真实“操作成功！”与计数，并在需要时等到下一轮就绪后再返回 `True`；未确认前不得返回 `True`，否则下一轮起手可能与过渡态重叠。历史验证还表明轮间/重置态需重新完成起手，宏每轮均按同一完整计划重新起手。

## 3. 多指生命周期与停止/失败路径

- **多指**：直线每个起手中指针 1 保持 `(620,800)` 时指针 2 在 `(1827,973)` 完成 80ms down/up，指针 1 在指针 2 抬起后 120ms 才抬起；四方的指针 1 持续保持（(620,800)→(610,840)→(580,880)→(540,905)→(500,920)）跨越两次指针 2 分裂。每轮结束前所有指针均已抬起（测试逐事件校验活动集合；M4C `ScrcpyTrainingBackend` fake-controller 集成验证 active 清空）。
- **stop 抢占**：`stop()` 可在运行前、等待中、按住中（指针 1 和/或指针 2 活动）、事件间、verify hook 内调用；`_abort` 记录 `AbortReason` 并立即通过共享 `StopLatch` 调用 `backend.stop_all()` 释放全部活动触点；StopLatch 成功后重复 stop 不再调用 backend；若 `stop_all` 抛错则记录 `stop_error`，下一次 stop 重试。
- **异常**：backend `down/move/up` 异常、`wait_ms` 异常、`wait_ms` 提前返回（时钟未到目标）、时钟倒退、verify hook 异常、verify 返回非 `bool`（抛 `TypeError`）均在 `run()` 中转为 `ABORTED`/`AbortReason.EXCEPTION`、记录 `abort_detail`，释放全部触点并重抛原异常（非 bool/异常路径），不继续下一轮。`on_event`/clock 返回非法类型同样 fail-closed。
- **超时**：每次等待/事件前后检查 `elapsed > timeout_ms`；超时 `ABORTED`/`AbortReason.TIMEOUT`、释放全部活动触点、不继续后续事件或下一轮；verify hook 推进时钟越过超时也按超时中止。
- **verify 语义**：每轮末显式调用 `verify_hook(round_result)`；`True` 才 `rounds_verified += 1` 并允许下一轮；`False` 记录 `verify_failed` 后 `ABORTED`/`VERIFICATION_FAILED`（不抛异常），不继续；仅第 3 轮 verify 返回 `True` 且最终 `stop_all()` 成功时才置 `TUTORIAL_DONE` 并发一条 `TUTORIAL_DONE` trace；完成阶段 `stop_all()` 失败则中止且不宣称完成。发送动作本身从不视为完成。
- **上下文管理**：`with` 退出时未终态则 `stop(CANCELLED, "context exit")`；终态退出不重复 stop。

## 4. 测试结果

- `.venv\Scripts\python.exe -m pytest tests\skills\test_cooperative_camp_macros.py` → **162 passed**。
- 全仓：`.venv\Scripts\python.exe -m pytest --tb=short` → **684 passed, 2 skipped**；`.venv\Scripts\ruff.exe check src tests tools` → **All checks passed!**。
- 覆盖：
  - 两套配方从真实 profile 加载的精确字段、三层 verified/status/scope 校验与 47 项 profile 变异 fail-closed（版本、screen、orientation、mapping、scope、status、verified、evidence_level、card_name、target/completion/badge/steps、坐标、各种时长/次数/方向文本、controls 变更）。
  - 直接构造非法字段拒绝；`offset_settle_ms` 350–650 接受，349/651 拒绝；缺失/损坏 profile 拒绝。
  - 精确事件时间线（直线 28 事件/4000ms；四方 29 事件/5430ms，含相同时间戳 `up(1)→down(1,320,880)` 顺序与等待序列精确相等）；多指生命周期逐事件活动集合。
  - 三轮完整运行：直线 84 次 backend 调用、四方 87 次；`verify_hook` 结果字段（起手分裂时刻、停球、8 连点首末、round_start/end、action_count）；`TUTORIAL_DONE` 时间戳与 detail；每轮重新起手；完成后重复 run 无副作用。
  - verify False（第 1/2/3 轮）不继续、非 bool 类型错误、hook 异常、hook 内 stop、hook 推进时钟超时。
  - stop 运行前/按住中（双指针）/等待中/四方针弧保持中/上下文退出/重复幂等/stop_all 失败重试/完成时 stop_all 失败不 DONE。
  - backend 异常（直线分裂 down、四方弧线 move）、wait 异常、wait 提前返回、时钟倒退、超时（第 1 轮按住中、轮间进入下一轮后）均清理并 ABORTED。
  - 构造参数校验；M4C `ScrcpyTrainingBackend` + fake controller 完整驱动两套三轮（84/87 次 controller 调用、guard 84/87 次、active 清空）；guard 拒绝、controller 异常、双指针 stop 经适配器逆序释放；monkeypatch 禁止 `subprocess`/`socket`/`AdbClient`/`ScrcpySession`/`ScrcpyTouchController.__init__`/`time.sleep` 后完整运行通过。

## 5. 边界与 live 验证前置条件

- 本卡仅离线实现 + fake backend/clock/wait/verify + M4C fake controller 验证；**未连接设备/模拟器/ADB、未启动 scrcpy、未运行真实对局**。
- `CooperativeCampMacro` 只接受上述两个已验证 recipe；其他合作技巧（八分中合/三角侧合/旋转合球等，M3I 带锁或未校准）不会执行；任何未验证坐标/时序/技巧不做。
- 不修改 `knowledge/*.yaml` 或 `techniques.yaml`（这仍是训练营教学配方，不是对局技巧验证）。
- live 验证前置条件（需后续设备任务卡）：
  1. 在 QiuQiuCleanE0 当前运行态 `19.7.3(83001217)` 重新只读确认两个教学仍为 `completed` 且配方/坐标未漂移；
  2. 接入真实 `ScrcpyTouchController`（经 M4C 适配器）并注入真实 `TrainingSceneGuard`（前台/训练场景确认），验证多指按住/抬起在真实控制通道上的顺序、socket 写失败/超时/断连清理；
  3. 实现真实 verify hook：通过画面/OCR/状态确认“操作成功！”/计数 `1/3→2/3→3/3`，并在轮间等待“第N次训练开始/步骤1就绪”，不凭动作已发送或固定时长宣称成功；失败/方向错误（“分身方向错误/角度错误”）必须返回 False 并停手；
  4. 使用非阻塞调度器/事件循环承载 `wait_ms` 并验证真实触点到画面延迟、时序抖动、首分裂偶发漏点与过渡态；发现漏点/错误角度时按安全策略中止，不自动重试；
  5. 只在训练营教学场景运行，禁止匹配/真实对局；动态停球/惯性、摇杆死区/曲线等仍未校准，不作为对局依据。
