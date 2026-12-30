# M3Q — 真实只读流 → WorldSnapshot 观察原型（零控制）

## 范围与环境

- 日期：2026-12-30；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `22e216c`。
- 设备：`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 1920×1080 横屏 / root 关闭）；ADB `emulator-5556`；scrcpy `3.3.4`。`dumpsys package` 只读观察 base `19.6.0(1960)`；clean E0 此前记录运行态热更 `19.7.3(83001217)`，本轮未通过 UI 重读。
- **全程只读视频**：`ScrcpySession(video=True, control=False)`；`control_socket_present=false`、`touch_input_sent=0`、`read_only_video=true`。无 `ScrcpyTouchController`、无 `input`/按键、未匹配、未进真实对局、未操作手机或手机模块。
- 仅用 `ldconsole` 启动模拟器、`am start` 启动游戏并等待当前大厅；未发送任何导航触点。
- 实机运行后 `ldconsole quit --name QiuQiuCleanE0`；`runninglist` 为空，`adb devices -l` 仅剩手机，无 `scrcpy` 残留进程。
- **未修改 core**：`src/qiuqiu/vision/live_state.py`、`screen_state.py`、`scrcpy_adapter.py`、`snapshot_adapter.py`、`world/models.py`、共享 `__init__.py`/`STATE.md` 均未改；仍使用 M3M 的 500 ms / 0.60 门禁。

## 1. 实现与接口

仅在只读探针层接入，不改变 M3J/M3K/M3M 语义：

```python
run_vision_probe(
    video_socket,
    *,
    adapter,
    aligned_clock,
    snapshot_adapter: VisionSnapshotAdapter | None = None,
    ...
) -> dict
```

- 未传 `snapshot_adapter` 时完全保持 M3O 行为，报告 `snapshot={"enabled": false}`。
- CLI `tools/device_probe/vision_live_probe.py` 在 M3O 只读探针中注入：

```python
snapshot_adapter = VisionSnapshotAdapter(max_age_ms=500, min_confidence=0.60)
```

  - 不传 `profile`/`expected_profile`：`require_profile=False`，`mode="unknown"`，`game_profile=None`。
  - 报告标记 `milestone="M3Q"`；`phase="M3L"` 仅为兼容既有字段保留。
  - `--latest-only` 继续复用 M3O 的最新帧调度；本轮实机使用该模式。

### 逐帧映射流程

- **config 包**：不生成 `WorldSnapshot`（config 的 PTS 不属于帧时间线；仍由 M3J/M3K 缓存 SPS/PPS）。
- **非 config 帧**（每个帧包一次，共 `frame_packets` 次）：
  1. `now_ms = ceil(aligned_clock())`；若时钟读取异常，回退 `ceil(live_result.now_ms)`，再回退 `0`。`aligned_clock` 仍是将本地单调时钟映射到 PTS 域的仅向前校准时钟。
  2. 选择 M3M 输入：
     - 有 `LiveVisionFrameResult` → 原样传入（包括 accepted、skipped、unknown、low_confidence、stale、future、geometry/decode 等全部结果）；M3M 自行校验 `accepted/reason/pts/now_ms/frame_age_ms/observation` 一致性并门禁。
     - 无 `LiveVisionFrameResult`，但探针 outcome 已 `accepted=True` 且未被调度跳过、且有 `ScreenObservation` → 传入该观察，由 M3M 再次执行页面/置信度/时间门禁。
     - 其余（outcome 被拒绝、调度跳过、adapter 异常、无观察）→ 构造同帧时间戳的 `ScreenObservation(UNKNOWN, UNKNOWN, confidence=0.0)`，证据含 `reason=adapter_rejected`、`outcome_reason`、`scheduler_skipped`，再交给 M3M。探针不会把被拒绝的 outcome 直接当作可信观察。
  3. 调用 `VisionSnapshotAdapter.observe(source, now_ms=snapshot_now_ms)`；捕获异常为 `snapshot_adapter_exception`，计入 `snapshot.error_count`/`fail_closed_violations`，最终 `status=blocked` 并加入 `snapshot_integration_failure`。
  4. 每帧记录 `snapshot` 摘要（见 §2）；逐项校验 accepted 必须为已知状态+新鲜+无实体，rejected 必须为 `UNKNOWN + stale=True + confidence=0 + entities=[]`；违规计入 `fail_closed_violations`。
- **旧状态不回退**：M3M 不缓存观察/快照；探针额外统计 `rejected_after_accepted` 与 `rejected_after_accepted_fail_closed`。accept 之后再出现任何拒绝时，拒绝快照必须为 `UNKNOWN + stale=True`，否则计入 `fail_closed_violations`。
- **调度跳过**：`scheduler_skipped=True` 的帧仍经 M3J 以 `unknown_state` 拒绝；探针检查其 snapshot 绝不能被接受（`scheduler_skipped_snapshot_accepted` 必须为 0）。

## 2. 字段映射

### accepted 帧 → `WorldSnapshot`

| 字段 | 值 | 证据 |
| --- | --- | --- |
| `timestamp_ms` | `round(source pts_ms/observation.timestamp_ms)`，整数毫秒 | M3M `observation_to_world_snapshot` |
| `ui_state` | 已知页面映射：`lobby→LOBBY`，`modes/rules/settings/training_tab→MENU` | 来自 M3J observation |
| `mode` | `"unknown"`（未提供已验证 profile，不猜模式） | M3M |
| `game_profile` | `None` | M3M |
| `entities` | `[]` | M3M；视觉 baseline 无实体检测 |
| `confidence` | 来自 observation 的置信度（`>=0.60`） | M3J/M3M |
| `provider` | `StateProviderKind.VISION`（摘要 `"vision"`） | M3M |
| `provider_verified` | `False` | M3M |
| `stale` | `False` | M3M |
| 复核 | `is_stale(now_ms, 500) == False`、`is_fresh(now_ms, 500) == True` | 探针逐帧复核并记录 |

### skipped / rejected / unknown / 异常帧 → fail-closed

凡 M3J/M3M 拒绝（`unknown_state`、`low_confidence`、`frame_stale`、`future_pts`、geometry/rotation、decode/decoder、PTS/clock、profile 等），M3M 返回：

- `accepted=False`，并带明确 `reason`（如 `unknown_state`/`stale`/`future`/`geometry`/`low_confidence` 等）与 `detail`；
- `timestamp_ms` 尽量来自源帧时间戳，源非法时回退合法 `now_ms`，否则 `0`；
- `ui_state=UNKNOWN`、`mode="unknown"`、`game_profile=None`、`entities=[]`、`confidence=0.0`、`provider=VISION`、`provider_verified=False`、`stale=True`；
- `is_stale(now_ms, 500) == True`、`is_fresh(now_ms, 500) == False`；
- 不复用、不回填上一帧已知状态。

### 每帧 `snapshot` 摘要字段

`accepted`、`reason`、`detail`、`timestamp_ms`、`ui_state`、`mode`、`game_profile_present`、`entity_count`、`entities_empty`、`confidence`、`provider`、`provider_verified`、`stale`、`is_stale_at_max_age`、`is_fresh_at_max_age`、`now_ms`、`snapshot_generation_ms`，以及关联字段 `index`、`scheduler_skipped`、`scheduler_skip_reason`、`live_accepted`、`outcome_reason`。

顶层 `snapshot` 含 `enabled/config/counts/reason_counts/ui_state_counts/accepted_ui_state_counts/provider_counts/provider_verified_counts/stale_counts/mode_counts/entities_nonempty_count/entities_max/game_profile_present_count/timestamp_ms/accepted_timestamp_ms/snapshot_age_ms/accepted_snapshot_age_ms/generation_ms/last_snapshot/last_accepted_snapshot`。

## 3. 实机结果（`artifacts/m3q/live_snapshot_probe.json`，ignored）

命令参数：`--duration-s 12 --hard-timeout-s 20 --min-packets 150 --min-frames 30 --latest-only`。

- 运行：**12.067 s**，`status=ok`，`blocked_reasons=[]`，`stop_reason=duration_and_targets_reached`，目标达到。
- 流：`1920×1080 h264`；**358 包 = 1 config + 1 keyframe + 357 帧包**；357 帧全部解码；adapter rejected 0、协议/解码/时钟错误 0；PTS 严格递增（重复 0、回退 0）。
- 调度/分类：真实分类器调用 **158** 次，accepted **158**（全部 `lobby`）；scheduler skipped **199**（全部 `drained-older`）→ M3J `reason="unknown_state"`；`frame_stale=0`、`future_pts=0`。
- 快照总览：

| 项目 | 结果 |
| --- | ---: |
| `frames_expected` / `snapshots_total` | 357 / 357 |
| snapshot accepted / rejected / missing | **158 / 199 / 0** |
| `reason_counts` | `{"ok":158,"unknown_state":199}` |
| `ui_state_counts` | `{"lobby":158,"unknown":199}` |
| `accepted_ui_state_counts` | `{"lobby":158}` |
| `provider_counts` | `{"vision":357}` |
| `provider_verified_counts` | `{"false":357}` |
| `stale_counts` | `{"false":158,"true":199}` |
| `mode_counts` | `{"unknown":357}` |
| `entities_nonempty_count` / `entities_max` | 0 / 0 |
| `game_profile_present_count` | 0 |
| `scheduler_skipped_snapshot_accepted` | 0 |
| `live_accepted_but_snapshot_rejected` | 0 |
| `rejected_after_accepted` / `..._fail_closed` | 199 / 199 |
| `fail_closed_violations` / `error_count` | 0 / 0 |

- 快照时延（ms，count/min/p50/p95/max）：
  - `snapshot_age_ms`（全部）：357 / **11.0 / 70.0 / 120.2 / 141.0**（`now_ms - snapshot.timestamp_ms`，在 M3M 调用时测量）
  - `accepted_snapshot_age_ms`：158 / **45.0 / 83.5 / 125.0 / 141.0**
  - `generation_ms`（M3M `observe` 调用开销）：357 / **0.042 / 0.071 / 0.122 / 0.215**
- 上游参照（同次运行）：解码帧 `frame_age` 全部 p50 **40.320** / p95 **89.301** / max 107.889 ms；accepted `frame_age` p50 **24.594** / p95 **50.823** / max 62.784 ms；真实分类器 p50 52.716 / p95 79.545 ms。快照年龄高于 M3J `frame_age` 是因为快照在分类完成后用新的 `ceil(now_ms)` 计算，包含分类耗时与整数取整，并非额外放宽门禁。
- 末尾：index 358 为 `accepted=True, reason=ok, ui_state=lobby, confidence=0.907, stale=False, entities=[]`；`last_snapshot` 与 `last_accepted_snapshot` 一致。
- 安全/清理：`control_socket_present=false`、`touch_input_sent=0`、`read_only_video=true`；`adapter_closed=true`、`adapter_close_error=null`、`session_cleanup={"closed":true,"error":null}`。`QiuQiuCleanE0` 已退出，`runninglist` 空、ADB 仅手机、无 scrcpy。

## 4. 无设备测试

- `tests/device/test_vision_live_probe.py` 新增 7 个测试用例：
  1. accepted `LiveVisionFrameResult` 经探针→M3M 输出无实体 `lobby` 快照，逐项验证 `timestamp/mode/game_profile/entities/provider/provider_verified/stale/is_stale/is_fresh/generation` 与统计、清理；无 entities/uid/cells/coordinates 字段。
  2. `LatestFrameAdapter` 调度跳过帧 → M3J `unknown_state` → M3M `UNKNOWN+stale`，`scheduler_skipped_snapshot_accepted=0`，不泄漏旧状态。
  3. accepted 后紧跟 rejected 的序列 → 第二次为 `UNKNOWN+stale`，`rejected_after_accepted=1`/`..._fail_closed=1`，`last_snapshot` 为 unknown，`last_accepted_snapshot` 仍为 lobby（仅留作对照，不作为最新状态复用）。
  4. 直接构造 stale/future/geometry 拒绝帧 → M3M 分别映射为 `stale`/`future`/`geometry` 的 `UNKNOWN+stale` 快照（3 个参数化用例）。
  5. snapshot adapter 抛异常 → 每帧记录 `snapshot_adapter_exception`、计入 violations/error，报告 `blocked` 且包含 `snapshot_integration_failure`，adapter 仍被关闭。
- 既有 M3O 统计断言保持通过；未改动 `counts` 字段集合（新增统计放在顶层 `snapshot`）。

## 5. 限制与未证

- **仍为页面级 smoke**：只有 `lobby/menu` 页面状态；无实体、球体、队友/敌人/刺球/豆子、UID、坐标、血量、HUD、模式或 profile 判断；`entities=[]`、`mode="unknown"` 是契约而非检测结论。
- 仅只读大厅单次 12s 运行；未验证长时间运行、断流/解码错误恢复、重连、多个 keyframe 或异常流。
- 未接控制、语音、宏、匹配或真实对局；未操作手机或手机模块；没有任何触摸/控制 socket。
- 未测量相机采集→编码器的绝对延迟；`now_ms` 是按 12 字节头到达时刻与 PTS 的最小偏移校准的探针时钟，快照年龄也不等于端到端延迟。
- base APK 只读版本为 `19.6.0(1960)`；运行态热更 `19.7.3(83001217)` 未在本轮 UI 重读。
- `rejected_after_accepted` 统计的是“至少出现过一次 accepted 之后的所有 rejected”，不要求紧邻上一帧 accepted；本运行 199 帧全部满足 `UNKNOWN+stale`。

## 6. 校验与产物

- `pytest tests/device -o addopts="" -q`：**144 passed**（M3O 137 + M3Q 7）。
- `pytest tests/vision -o addopts="" -q`：**219 passed**（M3M core 未改）。
- `ruff check src/qiuqiu/device tools/device_probe tests/device`：通过。
- `git diff --check`：通过；脱敏扫描无个人标识；未改 core/共享文件。
- 交付：`src/qiuqiu/device/vision_live_probe.py`、`tools/device_probe/vision_live_probe.py`、`tests/device/test_vision_live_probe.py`、本文件；ignored JSON：`artifacts/m3q/live_snapshot_probe.json`（及 stdout 摘要）。

## 7. M3Q 验收状态

- **通过（按 M3Q 验收）**：真实只读 scrcpy 流逐帧接入 M3M `VisionSnapshotAdapter`；accepted 158 帧产出无实体 `vision` 快照，skipped 199 帧全部 fail-closed 为 `UNKNOWN+stale`，未回退旧状态；零触摸、零控制 socket、未匹配、未碰手机；测试/lint 通过并本地提交。
- **边界**：仅页面级只读原型；无实体/坐标/模式/控制；尚需 lead 评审后再决定是否接入任何下游消费或控制链。
