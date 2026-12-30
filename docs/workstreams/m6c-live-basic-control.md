# M6C — 真实对局基础移动/停止受控试跑（HUD 门禁）

## 1. 结果摘要（诚实 blocked）

- 日期：2026-12-30（周三）12:55–13:01 +08:00；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `5307506`。
- 设备：独占 `QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 1920×1080 横屏 / root 关闭）；ADB `emulator-5556`；scrcpy `3.3.4`；base APK `19.6.0(1960)`；游戏内运行态沿用同一 clean E0 的 `19.7.3(83001217)`（M6A 已核对；本轮未重开账号页，未碰手机或第三方模块）。
- **状态：`blocked_no_match_entry`。** 两次预检等待（20s、30s）内均未出现 `IN_MATCH_HUD`；`极限大逃杀` 队列停在 **44/100 → 43/100** 未填满，最终回到大厅。**未进入真实对局，未发送任何 down/move/up；基础移动/停止试跑 0 次**，无位移/存活/结算数据。
- 输入安全：本卡控制运行器只在门禁稳定放行后才武装输入；两轮均在预检阶段退出，运行器 `commands=[]`、`backend_commands=[]`、`attempts=[]`。每轮仍执行 `stop_all`（1 次），无活动触点。菜单点击共 8 次（4 + 4，仅大厅/模式/入场前），输入锁后 0 次。
- 未更新 profile 的动作/坐标/时序字段：本轮没有实际执行任何移动或停止，避免把未验证动作写成 verified。原有 training profile 未被覆盖。

## 2. 当前模式检查与选择

- 目标 `巨星大逃杀`：
  - 入口存在：模式选择中的“巨行星大逃杀”推荐卡可进入标题为“巨星大逃杀”的大厅（与 M6A 一致）。
  - `百人竞技` 开放时段原文（M6A 12:06 实测）：`每日18-次日1点开放；周末、节假日12-次日1点开放`。本轮开始时为周三 12:56，不在开放时段，未尝试绕过。
  - `经典` 在 M6A 已约 60s 排队超时；本轮未重复该队列，直接选择当前可进入的真实模式。
- 选择 `全部玩法 → 极限大逃杀`（大厅副标题 `迷雾危机`）。大厅原文仍为 `目前为单人模式，双人模式请组队后开始`、`进入双人逃杀匹配`（未勾选）、`开始逃生`。12:56:43.636 点击“开始逃生”。
- 排队界面显示 `极限大逃杀 44/100`（随后降到 43/100）；多次截图确认未达到 100/100，也未切换到 HUD/加载入场。约 2 分钟后队列结束并回到大厅（13:00:59 截图已是主大厅）。

## 3. 运行器与安全门设计

新增设备侧代码：

- `src/qiuqiu/device/real_match_control.py`
  - `BasicControlConfig`：指针对 `pointer_id=0`，仅允许安全区 `x 350–1450 / y 350–850` 内的 `(960,777)→(1200,777)`，`hold_ms=300`、最多 3 次、`post_attempt_observe_ms=600`、门禁新鲜度 500ms/置信度 0.60；配置拒绝起始/终点落在右下动作按钮区域、相同点、超过 3 次或 hold 超出 300–500ms。
  - `run_basic_control`：预检只读等待 **连续 2 个新鲜高置信 `IN_MATCH_HUD` 样本**；武装后每次 `down`、`move`、`stop_all` 触发前的 `up` 都必须再次通过门禁；hold 期间每 60ms 复查；每次释放后观察 600ms；任一 `blocked/结算/加载/unknown/stale/low-confidence/异常` 立即停止后续输入并 `stop_all`；`finally` 兜底释放。
  - 每次动作前记录门禁 `allowed/state/confidence/reason/timestamp/frame_age/age_at_check` 与动作时间；`visible_change_threshold=0.05`：首轮移动若画面变化低于阈值（M6A 静态对帧基线 ≤0.0039），在安全释放后直接停止，不再盲试第 2/3 次。
  - `ScrcpyBasicTouchBackend` 只暴露 `down/move/up/stop_all`，无 split/spit/merge/attack/button 方法；`stop_all` 委托 `release_all` 并记录释放的 pointer ids。
- `tools/device_probe/real_match_basic_control.py`
  - `ScrcpySession(video=True, control=True)`；`ScrcpyTouchController` 仅由上面的四类动作包装器调用。
  - M3K/M3J 只负责视频包/config/keyframe/PTS/解码；页面分类使用快速 **UNKNOWN** stub，绝不用作 HUD 许可。HUD 许可只来自 M6B `MatchStateGate.evaluate_frame(frame_bgr, timestamp_ms=pts_ms, now_ms=aligned_clock)` 显式时间戳路径；绝不把 M3J `unknown_state` 当 HUD。
  - 总是取最新的已解码帧（排空 socket 中待读包后检查）；记录 `m3j_page_gate_used_as_hud=false`、每帧 gate 评估、H.264 与 `control_ready.json`。
- 无设备测试：`tests/device/test_real_match_control.py` 新增 **27 passed**；`tests/device` 总计 **171 passed**；ruff 全通过。覆盖：
  - 连续两次新鲜 HUD 才武装；
  - 输入前/移动前/hold/释放前任一门禁 blocked → 不发送后续输入并 `stop_all`；
  - 结算覆盖/加载/未知/超时/门禁异常/后端异常 → 中止且清理；
  - 无可见位移（低于阈值）只做一次后停止；
  - 配置拒绝按钮区/超限/非法置信度；
  - 仅 `down/move/up/stop_all` 动作集合，无按钮动作；
  - `check_fresh_hud_result` 的 stale/future/low-confidence/inconsistent 拒绝；`playfield_change_ratio`；scrcpy 包装器清理。

## 4. 两轮真实设备预检结果

| 轮次 | 运行器 ready → 结果 | 预检窗口 | 视频证据 | 门禁状态 | 控制命令 | stop_all/清理 | 排队画面 |
| --- | --- | ---: | --- | --- | --- | --- | --- |
| run1 | 12:56:34.645 → 12:56:55 | 20s | 572 包 = 1 config + 571 帧，571 帧含 BGR；0 read error | `unknown=52`（low confidence / no frame）；`loading_or_menu=44`（not_in_match_hud）；**HUD=0** | `commands=[]`，`attempts=[]` | 1 次 `stop_all`；active=[]；controller/session closed；cleanup_error=null | 12:56:55 `44/100，00:11` |
| run2 | 12:58:42.261 → 12:59:13 | 30s | 873 包 = 1 config + 872 帧，872 帧含 BGR；0 read error | `unknown=30`（low confidence / no frame）；`loading_or_menu=115`（not_in_match_hud）；**HUD=0** | `commands=[]`，`attempts=[]` | 1 次 `stop_all`；active=[]；controller/session closed；cleanup_error=null | 12:59:13 `43/100，00:26`；13:00:42 仍 `43/100` |

- 两轮 `status` 均为 `aborted_preflight_timeout`，`abort_code=preflight_timeout`，`abort_reason=no fresh high-confidence IN_MATCH_HUD before input`。
- 所有门禁检查只记录到 `unknown` / `loading_or_menu`，没有一次 `IN_MATCH_HUD`；M3K/M3J 所有帧的页面 reason 为 `unknown_state`（故意 stub），未被当作 HUD。
- 输入审计：两个菜单审计目录分别 4 次点击，共 8 次；输入锁后 0 次；锁定后再次调用 `menu-tap` 被拒绝（exit 2，`inputs_locked`）。scrcpy 控制 socket 两轮均打开以准备受控移动，但两轮均 0 条 `down/move/up`、0 次释放。
- 最终队列状态：12:58:46 点击开始，13:00:42 仍为 `43/100`，13:00:59 已返回大厅；没有真实对局、没有 HUD、没有移动输入。

## 5. 未完成项与卡点

- **卡点：真实模式匹配未成局。** 周三 12:56–13:00 的 `极限大逃杀` 队列仅 43–44/100，持续约 2 分钟未填满；M6B 正确将绿色匹配界面判为 `LOADING_OR_MENU`，预检因此按设计超时退出。
- 因为未入场，本轮没有可报告的移动位移、停止效果、存活/结算或门禁→动作延迟；`blocked_summary.json` 明确记录 `movement_attempts=0`、`down/move/up=0/0/0`、`split/spit/merge/attack=0/0/0/0`。
- 未以未经验证的动作/坐标更新 profile；配方中的 `(960,777)→(1200,777)` 只是本轮候选，未执行过，`verified_for_version` 保持空。
- 未尝试其他可能不兼容 M6B HUD 基线的模式，避免将门禁未标定的画面当作可控制状态；未连续盲试。`巨星大逃杀` 百人竞技需 18:00 后或周末/节假日 12:00 后；`经典` 在 M6A 已排队超时。

## 6. 原始证据索引（ignored，不提交）

- 两轮控制运行器：`artifacts/m6c/run1/`、`artifacts/m6c/run2/`：
  - `control_ready.json`、`control_report.json`、`live.h264`、`frame_gate_evals.jsonl`
  - `after_control.png`、`frames/blocked_preflight_loading_or_menu.png`
- 菜单/锁定审计：`artifacts/m6c/menu_inputs.jsonl`、`artifacts/m6c/input_lock.json`、`artifacts/m6c/lock_guard_check.json`；`artifacts/m6c/attempt2_menu/menu_inputs.jsonl`、`input_lock.json`、`lock_guard_check.json`。
- 队列/大厅截图（忽略原始截图，不提交媒体）：`artifacts/m6c/00_start.png`、`03_extreme_lobby.png`、`05_after_start.png`、`06_current_after_timeout.png`、`08_after_queue_timeout.png`、`09_after_attempt2_timeout.png`、`10_after_attempt2_queue_timeout.png`、`11_queue_check.png`、`12_final_queue_block.png`。
- 汇总：`artifacts/m6c/blocked_summary.json`。
- 模拟器已 `ldconsole quit --name QiuQiuCleanE0` 关闭；`runninglist` 空、ADB 仅剩手机、无 scrcpy 残留。未提交 APK/模型/原始媒体/个人数据。

## 7. 下一步

- 在目标/可用真实模式确有足够玩家或开放时段（如 18:00 后的 `巨星大逃杀` 百人竞技，或 `极限大逃杀` 队列达到 100/100）再执行同一 HUD-gated runner；本轮代码与 27 项 fake 测试已就绪，可直接复用。
- 若要启用 M6C 移动/停止，必须由 lead 确认真实帧 HUD 门禁通过后再执行；不得因本轮 blocked 放宽 500ms/0.60 gate 或伪造位移/存活数据。
