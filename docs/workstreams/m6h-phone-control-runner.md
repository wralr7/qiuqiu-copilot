# M6H — 手机 2712×1220 HUD 门禁基础控制 runner（离线适配）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`1be93ba`。
- 范围：**离线**代码、测试、文档；**未访问设备/手机/ADB/网络、未启动真实 scrcpy、未调用 LLM、未发送任何真实输入**；未提交原图/视频/模型/个人标识。
- 新增：`src/qiuqiu/device/phone_match_control.py`、`tests/device/test_phone_match_control.py`（40 项）、本文件。未改 M6B/M6G/M6C/M3 代码或门禁、`knowledge/*.yaml`、共享文件、设备 CLI 或语音代码。
- 依据：M6C 的 1920×1080 HUD-gated 基础移动/停止语义；M6F 物理手机 `巨星大逃杀·经典` 几何（有效画面 `2712×1220`/`ROTATION_90`，scrcpy 3.3.4 原帧 `2712×1224` 上下各 2 行 padding）；M6G 手机 `PhoneMatchStateClassifier`/`PhoneMatchStateGate`。

## 1. 定位与安全边界

本模块是**手机基础移动/停止的离线安全 runner**，只允许注入的触摸后端上的单个 pointer 0 `down` / `move` / `up` 与 `stop_all`：

- 不定义、不调用、不暴露任何 split / spit / feed / attack / 动作按钮 / 菜单点击 / 键盘或第二指针；`PhoneTouchBackend` 协议只有 `down`、`move`、`up`、`stop_all`。
- 每次输入（`before_down`、`before_move`、hold 中轮询、`before_up`、释放后观察）都必须经过手机 `PhoneMatchStateGate` 的新鲜高置信 `IN_MATCH_HUD` 检查；任何 blocked（结算/覆盖、加载/菜单、unknown、stale、future、低置信、重复时间戳、时间戳回退、时钟回退、几何不支持等）或异常立即 `stop_all` 并中止，不发送后续输入。
- 不依赖 M3J/M3C 页面分类器认 HUD；不缓存旧 HUD 状态；gate 源必须使用显式帧时间戳与本地 `now_ms`。
- 不导入/调用设备、ADB、scrcpy、socket、subprocess、网络、LLM、`av`/`cv2` 或动作执行器；测试用 fake frame provider/controller；真实设备接入留给后续设备任务卡。
- `allowed=True`/report 只是只读门禁结果与控制审计，不是对未验证真实位移或技巧的认可。

## 2. 手机坐标与安全区

- 有效屏幕：`2712×1220`（`PHONE_WIDTH=2712`、`PHONE_HEIGHT=1220`）；scrcpy 原帧 `2712×1224` 由 M6G gate 显式裁剪 `[2,1222)`（`PHONE_VIDEO_HEIGHT=1224`）。
- 默认移动建议（由归一化约 `(0.50,0.72)→(0.68,0.72)` 换算并显式固定为像素常量）：
  - `PHONE_MOVE_START_NORM = (0.50, 0.72)`、`PHONE_MOVE_END_NORM = (0.68, 0.72)`
  - `DEFAULT_START_XY = (1356, 878)`、`DEFAULT_END_XY = (1844, 878)`
  - `DEFAULT_SAFE_REGION = (600, 2000, 450, 890)`（`x_min,x_max,y_min,y_max`）
- 禁用触摸区（配置校验/默认安全区避让，`x0..x1, y0..y1`）：
  - 左上护盾/麦克风/音频：`(0, 500, 0, 420)`；
  - 右上小地图/剩余人数：`(2100, 2712, 0, 620)`；
  - 右下动作按钮区：`(1800, 2712, 900, 1220)`。
- `safe_region` 必须完全在屏幕内且不与上述禁用区相交；`start_xy`/`end_xy` 必须为整型二元组、位于 `safe_region` 内、避开禁用区且两点不同；`pointer_id` 必须为 `0`（拒绝 1..9/bool/非 int）。**不复用未验证的模拟器 1920×1080 坐标**（如 `(960,777)→(1200,777)`），不静默缩放帧或坐标。

## 3. API 与配置

### 3.1 `PhoneBasicControlConfig`（frozen dataclass）

| 字段 | 默认 | 校验 |
|---|---:|---|
| `pointer_id` | 0 | 必须精确 int 0（仅 pointer 0） |
| `start_xy` / `end_xy` | `(1356,878)` / `(1844,878)` | 安全区内、避开 HUD/按钮、不同点 |
| `hold_ms` | 300 | int `[300, 500]` |
| `max_attempts` | 3 | int `[1, 3]` |
| `gate_poll_ms` | 60 | int `[20, 200]` |
| `post_attempt_observe_ms` | 600 | int `[100, 2000]` |
| `post_attempt_poll_ms` | 100 | int `[20, 500]` 且 `<= post_attempt_observe_ms` |
| `preflight_timeout_ms` | 20000 | int `[100, 30000]` |
| `preflight_poll_ms` | 100 | int `[20, 500]` |
| `preflight_stable_samples` | 2 | int `[1, 5]` |
| `gate_timeout_s` | 0.15 | 有限数 `[0.02, 1.0]` |
| `max_age_ms` | 500 | int `[1, 500]` |
| `min_confidence` | 0.60 | 有限数 `[0.60, 1.0]` |
| `visible_change_threshold` | 0.20 | 有限数 `[0, 1]`（见 §5 标定） |
| `safe_region` | `(600,2000,450,890)` | 四个 int、屏幕内、避开禁用区 |

非法配置抛 `PhoneBasicControlConfigError(ValueError)`；bool/NaN/Inf/字符串/越界/缺字段/非元组/pointer 非 0 均拒绝。

### 3.2 Gate 检查/来源

- `PhoneHudGateCheck`：`allowed/state/confidence/reason/timestamp_ms/frame_age_ms/checked_at_ms/age_at_check_ms/evidence/frame_geometry`；`frame_bgr` 仅保存供 change metric 使用，`to_dict()` 不包含原图/路径。
- `check_phone_fresh_hud_result(result, *, now_ms, max_age_ms, min_confidence, frame_bgr=None, frame_geometry=None, diagnostic_observation=None)`：对 M6G `PhoneMatchGateResult` 二次复核：
  - `now_ms` 非法 → `invalid_now_ms`；非 `PhoneMatchGateResult` → `invalid_gate_result`；
  - `allowed!=True` → 以 `result.reason.value` blocked（可带 diagnostic observation 的 state/conf/evidence）；
  - `allowed=True` 但 state/reason 非 `IN_MATCH_HUD`/`OK`、observation 非 `PhoneMatchStateObservation`、observation state/reason 不一致、observation timestamp/confidence 与 result 不一致 → `gate_result_inconsistent` / `invalid_gate_observation`；
  - timestamp/`frame_age_ms` 非法/负 → `invalid_gate_timestamp`；confidence `< min_confidence` → `low_confidence`；frame_age 或当前 age `<0` → `future`、`>max_age_ms` → `stale`；
  - 仅当全部通过才返回 `allowed=True, state="in_match_hud", reason="ok"` 且 age/frame_age 均在 `[0,max_age_ms]`。
- `PhoneFrameSample(frame_bgr, timestamp_ms, now_ms)` + `PhoneFrameProvider.latest_frame(phase, timeout_s)`（设备线提供最新帧/显式时间戳/本地 now）。
- `PhoneMatchStateGateSource(gate: PhoneMatchStateGate, frame_provider)`：
  - `latest(phase, timeout_s)` 调用 provider 取 `PhoneFrameSample`；
  - 原始 `2712×1224` → `gate.evaluate_video_frame`（gate 显式裁剪 `[2,1222)`）；有效 `2712×1220` → `gate.evaluate_frame`；其他/非法 → gate fail-closed（blocked）；
  - 经 `check_phone_fresh_hud_result` 复核并返回 `PhoneHudGateCheck`（含 `frame_geometry`：`raw_2712x1224` / `effective_2712x1220` / `invalid_or_unsupported`）；
  - provider 返回非 `PhoneFrameSample` → blocked `invalid_frame_sample`；provider 异常向上传播，runner 捕获后先清理再重抛。

### 3.3 触摸接口

- `PhoneTouchBackend` Protocol：`down(pointer_id,x,y)`、`move(pointer_id,x,y)`、`up(pointer_id)`、`stop_all()`；没有其他动作方法。
- `ScrcpyPhoneTouchBackend(controller)`：仅委托 `down/move/up/release_all`（`stop_all` → `release_all`）；强制 pointer 0；记录 `commands`（方法/坐标/ok/error）、`stop_all_calls`、`released_pointer_ids`、`cleanup_errors`、`active_pointer_ids`。
  - `stop_all` 幂等：成功清理后直到下一次 touch 前再次调用不重复 `release_all`；`down/move/up` 使其重新变为需要清理；
  - `release_all` 失败会记录错误并重抛，**保留 active/已触碰状态且 `_stopped=False`**，调用方可安全重试 `stop_all`；成功后清空 active/记录 released。单指针下不存在多指释放逆序问题；不使用额外 `up` 代替 release_all。

## 4. Runner 执行序列与失败/清理语义

`run_phone_basic_control(*, gate_source, backend, config=None, clock_s, sleep_s, frame_observer=None, change_metric=phone_playfield_change_ratio)`（clock/sleep 必须可注入，无真实 sleep）：

1. **Preflight（只读）**：要求 `preflight_stable_samples` 次连续新鲜高置信 HUD 检查；两次采样间按 `preflight_poll_ms` sleep 并由时钟 deadline 限制。任何 blocked check（result/overlay/loading/unknown/stale/future/低置信/重复/回退/异常等）**立即**中止（`gate_blocked`），不等待、不发送输入；允许采样但未在 deadline 内凑齐连续样本 → `preflight_timeout`。
2. **每次尝试（最多 `max_attempts`=3）**：
   - `before_down` gate → `down(0, start_x, start_y)`；
   - `before_move` gate → `move(0, end_x, end_y)`；
   - hold：循环 `sleep(min(gate_poll_ms, remaining))`，在 `hold_ms` 内每次等待后 gate 检查 `attempt_n_hold`；到点后 `before_up` gate；
   - `up(0)`；
   - 计算 `visible_change_before_up`（before_down 帧 vs before_up 帧）与 `visible_change_after_release`（before_down 帧 vs 首个 post_release 帧；释放后按 `post_attempt_poll_ms` 轮询到 `post_attempt_observe_ms`，每轮均需 gate，任何 blocked 同样中止）；
   - 若 `max(change_before_up, change_after_release) < visible_change_threshold` → `stopped_no_visible_displacement` 停止后续尝试；否则进入下一次尝试，最多 3 次后 `completed_max_attempts`。
3. **任何 gate blocked**（preflight/attempt 任意阶段）：不再发送后续 down/move/up，`finally` 调用一次 `backend.stop_all()`，报告 `status="aborted_gate_blocked"`、`abort_code="gate_blocked"`、`blocked_gate`（state/reason/confidence/timestamp/frame_age/evidence/geometry，无原图）、`commands`/`gate_checks`/`attempts`/`completed_attempts` 等。
4. **异常与重抛**：
   - `gate_source.latest` 抛异常、backend `down/move/up` 抛异常、或意外 `BaseException`：先记录 fail-closed 状态并在 `finally` 执行 `stop_all`（成功清理后才重抛原异常对象，保留异常类型/消息；尽力附加 `phone_control_report` 属性供审计）；
   - **cleanup (`stop_all`) 失败**：无论之前是正常完成、gate blocked 还是已有异常，一律抛 `PhoneControlCleanupError`，带 `.report`（`status="aborted_cleanup_error"`、保留原 `abort_code`/`abort_reason`/`blocked_gate`/commands/attempts）、`.cleanup_error`、`.primary_error`（若存在原异常）；`__cause__` 为 cleanup 异常。若原 backend 错误尚未解决，`primary_error` 保留原异常（测试覆盖）。
   - 结构化 gate blocked / preflight timeout / no displacement / max attempts 若 cleanup 成功则返回报告 dict，不抛异常。
5. **报告**：`status`、`abort_code`、`abort_reason`、`blocked_gate`、`completed_attempts`、`max_attempts`、`attempts`（down/move/up 时间、hold、visible change）、`commands`（仅 down/move/up）、`gate_checks`（phase/elapsed + check to_dict）、`stop_all_calls`、`cleanup_error`、`error_count`、`config`、`screen_width=2712`、`screen_height=1220`、`raw_video_height=1224`、起止单调秒/elapsed。无 `frame_bgr`、无原图/路径/UID/昵称。

## 5. 手机 playfield change metric 与标定

`phone_playfield_change_ratio(before, after)`：

- 接受原始 `2712×1224`（先裁剪 rows `[2,1222)`）或有效 `2712×1220` uint8 BGR；其他形状/dtype/None → `0.0`（fail-closed，停止继续）。
- 手机安全 crop：`PHONE_CHANGE_CROP_NORM=(0.20,0.72,0.25,0.70)` → 像素 `(x0,x1,y0,y1)=(542,1952,305,854)`，避开左上护盾/麦克风、右上小地图/剩余人数、右下动作按钮、左下摇杆区域。
- `stride=4` 采样，`max(|ΔBGR|) > 20` 像素占比；与 M6C 同公式但使用手机显式 crop，不依赖 M6D 1920 crop。

在 ignored M6F 真实 HUD（2649 帧、零对局输入）上的实测基线：

| 对比间隔 | p50 | p90 | p95 | p99 | mean | >0.05 比例 | >0.10 比例 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 相邻帧（~33ms） | 0.0045 | 0.0331 | 0.0495 | 0.0658 | 0.0116 | 4.87% | 0.08% |
| 间隔 10 帧（~0.33s） | 0.035 | 0.159 | 0.300 | 0.510 | 0.069 | 41.15% | 21.18% |

- 结论：100 人经典局即使零输入，其他玩家/动画/覆盖层也会让中央 playfield 出现明显像素变化；**change 不能证明角色真实位移**，也不是移动成功标准。
- 默认 `visible_change_threshold=0.20`（高于相邻基线 p95、接近 lag10 的 p90）仅为更保守的“是否继续下一次尝试”门；真实移动下是否超过/能否区分尚待设备实测，可能误停或受背景动画干扰；不通过放宽阈值/造假位移来掩盖。

## 6. 与 M6C / M6G 关系及未接入项

- **M6G**：直接复用 `PhoneMatchStateGate`（`evaluate_video_frame` 裁剪原帧或 `evaluate_frame` 裁剪后帧）；其 fresh/stale/future/重复/回退/时钟回退/unsupported/low/unknown/not_hud 规则保持 fail-closed；`PhoneMatchStateGateSource` 仅附加显式 timestamp/now 采样、结果复核与 geometry 标注；不修改 M6G 规则或缓存旧 observation。
- **M6C**：沿用 pointer0-only `down/move/up/stop_all` 结构与报告/轮询思路；差异：手机 `2712×1220`/原帧 `2712×1224` 坐标与安全区、M6G 手机 gate、preflight 任何 blocked 立即中止（不等待）、异常清理后重抛、`PhoneControlCleanupError` 保留报告/原异常、手机 crop change metric、默认阈值 0.20（不是 emulator 静态 0.05）。
- **未改/未接入**：不修改 M6C 1920×1080 runner/CLI、M6B/M6G 分类器及门禁、M3J/M3K/M6C 设备控制路径、语音/WorldSnapshot；本卡没有真实手机 scrcpy/ADB/触摸测试，也未新增设备 CLI。

## 7. 失败路径速查

| 情况 | 行为 |
|---|---|
| preflight 连续 HUD 样本不足但持续 allowed 到 deadline | `aborted_preflight_timeout`，无 touch，stop_all |
| preflight 任何 blocked（result/loading/unknown/stale/future/低/重复/回退/几何/异常） | `aborted_gate_blocked`/异常重抛，无 touch，stop_all |
| 任一 attempt `before_down` blocked | 无 touch，stop_all，`aborted_gate_blocked` |
| `before_move` blocked（down 已发） | 不再 move/up，stop_all 清理，`aborted_gate_blocked` |
| hold 中 blocked | 立即 stop_all，不 waiting 到 hold 结束、不常规 up |
| `before_up` blocked | 不常规 up，stop_all 清理 |
| `post_release` blocked | 不再进入下一 attempt，stop_all |
| gate source/backend/observer 异常 | 先 stop_all 再重抛原异常（附尽力 report 属性） |
| `stop_all` 失败 | 抛 `PhoneControlCleanupError`（`report`/`cleanup_error`/`primary_error`，`from` cleanup 异常） |
| 无可见位移（max change < 阈值） | 完成当前 attempt 后停止，`stopped_no_visible_displacement`，stop_all |
| 3 次均完成且有变化 | `completed_max_attempts`，stop_all，总共 9 个 down/move/up 命令 |

## 8. 测试

`tests/device/test_phone_match_control.py` **40 项**（本机约 1.1s）：配置默认/边界/非法值/安全区与禁用区、默认坐标与 change crop 避让、3 次成功 pointer0 序列与 9 命令、preflight 连续样本/第二轮 blocked/超时、result/overlay/loading/unknown/no_rule/stale/future/low_confidence/duplicate_timestamp/timestamp_regression/clock_regression/unsupported_frame_geometry/gate_result_inconsistent 全部不发送 touch 且 stop_all、before_move/hold/before_up/post_release 中断、gate/backend/observer 异常重抛与清理、cleanup 失败报告与 primary error 保留、`check_phone_fresh_hud_result` 各失败分支、真实 `PhoneMatchStateGateSource`（raw/effective 裁剪、result/queue/blank/unsupported、stale/future/duplicate/regression/clock regression、低置信、invalid sample/provider 异常）、runner+真实 gate 合成帧端到端、hold 中真实 result 帧中止、`ScrcpyPhoneTouchBackend` pointer0 限制/幂等/失败重试、change ratio raw padding/crop/fail-closed、AST 无设备网络动作导入（无 split/spit/feed/attack）、阻断 socket/subprocess/time.sleep 仍运行、报告脱敏可序列化。

## 9. 仍待设备实测（另行任务卡）

- **真实 scrcpy 触摸坐标映射未验证**：M6F 只验证 ADB 截图/输入逻辑坐标 `2712×1220` 1:1；scrcpy 控制协议在手机横屏下的坐标缩放/偏移/旋转与 touch 协议尚未实测，`ScrcpyPhoneTouchBackend` 仅离线 wrapper，未连接真实 controller。须先在只读/受控任务中验证 `(x,y)` 映射与多指协议（即便只用 pointer 0），不得直接把本模块坐标当设备已校准。
- 实时 `PhoneFrameProvider` 尚未实现/接入：需在设备任务中从 scrcpy 视频流提供最新原始 `2712×1224` 帧与严格单调显式 PTS/本地对齐 now，验证 `evaluate_video_frame` 裁剪、新鲜度、处理延迟与重复/回退/异常全部 blocked。
- 真实位移/惯性/停止响应、`visible_change_threshold=0.20` 对真实 300ms 移动的响应、危险区/复活/掉线等 HUD 变体下的 gate 稳定性均未在真机控制中验证；M6F 对局内 0 输入。
- 任何真实手机受控移动前须保留 stop-all/release、每次动作前与 hold 中新鲜 HUD 复查、未知/低置信/非 HUD/时钟异常立即停手；禁止盲发 split/spit/feed/attack。须先完成坐标/触摸映射与只读实时门禁冒烟，再按受控实验单次验证可见位移。
