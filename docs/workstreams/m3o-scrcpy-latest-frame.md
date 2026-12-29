# M3O — M3N 后真实 scrcpy 只读复测与最新帧调度

## 范围与环境

- 日期：2026-12-30；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `07e8bab`。
- 设备：`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 1920×1080 横屏 / root 关闭）；ADB `emulator-5556`；scrcpy `3.3.4`；`dumpsys package` 只读观察 base `19.6.0(1960)`；此前 clean E0 配置记录运行态热更 `19.7.3(83001217)`（本轮未通过 UI 重新读取）。
- **全程只读视频**：`ScrcpySession(video=True, control=False)`；`control_socket_present=false`、`touch_input_sent=0`；无 `ScrcpyTouchController`、无 `input`/按键、未匹配、未进真实对局、未操作手机或手机模块。
- 仅用 `ldconsole` 启动模拟器、`am start` 启动游戏并等待当前大厅；未发送任何导航触点。
- 结束 `ldconsole quit --name QiuQiuCleanE0`；`runninglist` 为空；`adb devices -l` 仅剩手机；无 scrcpy 残留进程。
- **未修改 core**：`src/qiuqiu/vision/live_state.py`、`screen_state.py`、`scrcpy_adapter.py` 均未改；门禁阈值保持 500 ms / 0.60。

## 实现（仅探针层）

- `src/qiuqiu/device/vision_live_probe.py`
  - `LatestFrameClassifierGate`：包装真实 `ConservativeScreenStateClassifier`；被调度的旧帧不调用真实分类器，只返回同 `timestamp_ms` 的 `unknown` `ScreenObservation`（证据 `reason=latest-frame-skipped` + `scheduler_reason`），因此仍由 M3J 正常 `unknown_state` 门禁拒绝，绝不 accepted。
  - `LatestFrameAdapter`：所有包（config/keyframe/P 帧）仍按到达顺序交给原 `ScrcpyVisionAdapter`/M3J 解码，从而保持 H.264 参考帧链、config SPS/PPS 分组、`awaiting_keyframe`、PTS 严格单调和 `decoder_failed` 语义不变；仅对非 config 帧在解码前用 `select.select(socket,[],[],0)` 检查 socket 是否已有更新的未读数据，若有则把该帧标记为 `drained-older` 并跳真实分类（仍解码/仍经 M3J 门禁）。
  - 选择“全帧解码、旧帧只跳过真实分类”的原因：本轮真实流约 12s 内仅 1 个 keyframe，P 帧依赖前序参考帧；在解码前丢弃任意 P 帧会破坏参考链并可能触发 `decode_error`。实测解码段（到达→`now_ms`）p50 仅 4 ms，瓶颈在分类器，因此跳过分类而非跳过解码；未使用 `stale-before-decode` 路径。
  - `AlignedMonotonicClock`：首帧 12 字节头到达时初始化时钟偏移；后续帧仅在新观测到更小的 `local_header_completion_ms - frame_pts_ms` 偏移时向前校准 `now_ms`（不后退，不触发 M3J `clock_regression`）；不修改 500 ms 门禁。`read_raw_video_packet` 的到达时刻记录为 12 字节头读取完成时刻，而不是大载荷读取完成时刻。
  - 新增统计：`scheduler.enabled/policy/skipped_frames/skip_reason_counts/skipped_outcome_reason_counts`、`counts.scheduler_skipped_frames`、`observation.accepted_frame_ratio/state_refresh_rate_hz`、`latency_ms.frame_age_decoded`、`accepted_frame_process`、`post_decode_process`、`classifier_calls`、`classifier_gate`、`classifier_timing_ms`。
- `tools/device_probe/vision_live_probe.py`：新增 `--latest-only`（默认关闭；关闭时为 M3L 同步逐帧基线）；始终附带分类器实际调用/耗时与 gate 统计。
- 无设备测试新增 5 项（`tests/device/test_vision_live_probe.py`）：分类 gate 不调用真实分类器并返回 unknown；全包经 M3J、旧帧只跳分类且清理正确；config 不跳过/不误清；12 字节头到达时间戳；单调时钟向前校准的 offset 计算。另更新既有统计断言。

## 对比（同一 M3N 分类器、同一干净模拟器、相同最终探针/时钟）

### 历史参照与最终对照

| 场景 | 读取时长 | 包 / 解码帧 | accepted | stale/future | frame_age p50 / p95 / max（全部解码帧） | 分类器耗时 p50 / p95 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| M3L（M3N 前，历史） | 10.010 s | 274 / 273 | 29 | 244 stale | 626.4 / 770.1 / 810.1 ms | 306.5 / 333.1 ms |
| **M3O 无调度基线（M3N 后）** | 10.010 s | 282 / 281 | 158 | 123 stale | 497.2 / 528.1 / 556.3 ms | 50.4 / 74.2 ms |
| **M3O `--latest-only`** | 12.005 s | 358 / 357 | 161 | **0 stale / 0 future**；196 调度跳过 (`unknown_state`) | **42.9 / 89.1 / 112.6 ms** | 57.1 / 82.3 ms |

- M3L 数字取自 M3L 文档/`artifacts/m3l/vision_live_probe.json`；M3O 基线取自 `artifacts/m3o/baseline_after_m3n.json`；M3O 最新调度取自 `artifacts/m3o/latest_only.json`（均 ignored）。
- 说明：latest 模式主动在分类前跳过了 196 个旧帧（`drained-older`），所以 accepted 比例 161/357 = **45.10%**，低于无调度基线的 158/281 = **56.23%**；这是以丢弃旧分类为代价换取最新帧新鲜度，不是门禁失败。状态刷新率（accepted/elapsed）为 **13.411 Hz**（latest）vs **15.784 Hz**（基线），未宣称更高；accepted 帧均为 lobby。

### 最新调度最终运行（`artifacts/m3o/latest_only.json`）

- 读取：12.005 s、`stop_reason=duration_and_targets_reached`、358 包 = **1 config + 1 keyframe + 357 帧包**；357 帧全部解码（`decoded_frames=357`），adapter 层拒绝 0、协议/解码/时钟错误 0。
- 分类/调度：
  - 真实 `ConservativeScreenStateClassifier` 实际调用 **161** 次（`classifier_calls=161`，gate `real_calls=161`）；accepted **161**、rejected **196**。
  - 调度跳过 **196** 帧：`skip_reason_counts={"drained-older": 196}`；这些帧经 M3J 返回 `unknown_state`（`skipped_outcome_reason_counts={"unknown_state": 196}`），没有进入真实分类器，也没有 accepted。
  - `reason_counts={"config_cached":1,"ok":161,"unknown_state":196}`；`page_distribution={"lobby":161}`、`ui_state_distribution={"lobby":161}`。
  - 最后帧（index 358）`accepted=true, reason=ok, page=lobby, confidence=0.9033`。
- 延迟（ms，count/min/p50/p95/max）：
  - 全部解码帧 `frame_age`：357 / **2.492 / 42.860 / 89.081 / 112.643**
  - accepted 帧 `frame_age`：161 / **2.492 / 26.825 / 46.111 / 65.994**
  - `decode_to_now_call`（到达头→`now_ms` 调用，解码段）：357 / 2.302 / 4.121 / 6.713 / 23.709
  - 真实分类器 `observe` 耗时：161 / 41.914 / 57.073 / 82.338 / 92.624
  - accepted 帧总 `process`：161 / 47.569 / 63.744 / 89.783 / 99.165
  - 全部帧 `decode_plus_gate_process`：357 / 3.821 / 8.865 / 82.552 / 99.165
  - 全部帧 `post_decode_process`：357 / 1.180 / 2.762 / 77.664 / 94.965
  - 包总 `packet_process`：358 / 0.095 / 8.819 / 82.497 / 99.165
- 目标达成：accepted 最新帧 frame_age p95 **46.1 ms < 500 ms**；全部解码帧 p95 **89.1 ms < 500 ms**；无 `frame_stale`、无 `future_pts`、无被旧积压拖成 stale 的 accepted 帧。500 ms / 0.60 门禁未改动，未跳过任何 M3J 门禁检查。

### 无调度基线最终运行（`artifacts/m3o/baseline_after_m3n.json`）

- 10.010 s、282 包 = 1 config + 1 keyframe + 281 帧包；281 帧全部解码；accepted **158**、rejected **123 `frame_stale`**、scheduler skipped **0**；`config_cached=1`、`ok=158`、`frame_stale=123`；page lobby 158。
- `frame_age` 全部 281 帧：21.541 / 497.182 / 528.089 / 556.275；accepted 158 帧：21.541 / 484.155 / 498.626 / 499.946。
- `decode_to_now_call` p50 3.709/p95 6.034；分类器 p50 50.436/p95 74.247；accepted 帧总 process p50 56.208/p95 80.126；`accepted_ratio=0.5623`、`state_refresh_rate_hz=15.784`。
- 即 M3N 已把分类器从 M3L 的 306.5 ms 降到 50.4 ms，但分类器仍慢于约 33 ms 的帧间隔；逐帧同步仍积累 old backlog，导致 528 ms 的 p95 frame_age 和 123/281 stale。
- 时钟校准记录：基线 `offset_recalibrations=0`；latest 模式因快速追赶观察到更低到达偏移，向前校准 `offset_recalibrations=4`、最大单次向前步进 **24.35 ms**（仅向前，`now_ms` 不回退；未降低 500 ms 门禁）。

### 时钟/锚定排查记录（ignored，不提交）

- 初始跑 latest 时沿用旧“大载荷读取完成后记到达”的锚定，出现 332/360 `future_pts`（`latest_only_attempt1_header_end_anchor.json`）；把到达时刻改为 12 字节头读取完成后仍因固定首帧偏移出现 304/360 `future_pts`（`latest_only_attempt2_header_arrival_anchor.json`）。
- 原因：首帧大 keyframe 与后续小包读取耗时不同，且快速追赶时 socket 中已排队帧的读取时刻早于按首帧偏移推算的 PTS；首次到达不能代表最小管道偏移。改用“每个帧头的本地到达时间与 PTS 的最小观测偏移、仅向前校准”后，`future_pts=0`，且 500 ms/0.60 门禁原样保留。
- `frame_age_ms` 是本地单调时钟相对该校准偏移的流水线帧龄，仍不包含相机采集→编码器的绝对延迟；该绝对延迟未在本轮测量。

## 限制与未证

- 仍为页面级 smoke（大厅）：无实体/球体/队友/敌人/UID/坐标/HUD/模式判断，未接 WorldSnapshot、语音或宏。
- 仅只读大厅单次 10s 基线 + 12s latest 运行；无触摸、无控制 socket、无匹配/真实对局/手机模块。
- `--latest-only` 跳过的是旧帧的真实分类调用（这些帧仍解码并经 M3J `unknown_state` 拒绝），不是解码前丢包；未验证断流/解码错误恢复与长时间运行；异常 header/超时/截断由无设备测试覆盖。
- `accepted_frame_ratio` 与刷新率低于无调度基线（见上），这是避免旧积压 stale 的取舍；若业务需要更高刷新率，仍需进一步优化分类器或采用不影响 M3J 语义的多线程解码/调度。
- 仍未量测相机采集→编码绝对延迟；base APK 只读版本为 19.6.0(1960)，运行态热更版本未在本轮 UI 重读。

## 校验与产物

- `pytest tests/device -o addopts="" -q`：**137 passed**（M3L 132 + M3O 新增 5；另更新既有统计断言）。
- `pytest tests/vision -o addopts="" -q`：**219 passed**。
- `ruff check src/qiuqiu/device tools/device_probe tests/device`：通过。
- `git diff --check`：通过；未改 M3J/M3K/M3N core、共享 `__init__.py`、profile 或 pyproject。
- 交付：`src/qiuqiu/device/vision_live_probe.py`、`tools/device_probe/vision_live_probe.py`、`tests/device/test_vision_live_probe.py`、本文件；ignored JSON：`artifacts/m3o/baseline_after_m3n.json`、`artifacts/m3o/latest_only.json` 及上述排查留档。

## M3O 后门禁状态

- **通过（按 M3O 验收）**：M3N 后同参数只读复测完成；最新帧有界调度在 500 ms/0.60 门禁不变的前提下避免旧积压：357 帧全解码，196 旧帧被明确计数并在真实分类器前跳过，161 accepted 全部 lobby，accepted/decoded frame_age p95 分别 46.1/89.1 ms，均 <500 ms，`frame_stale=0`、`future_pts=0`。
- **边界**：状态刷新率 13.41 Hz、accepted ratio 45.1%；仅页面级、只读、无控制/匹配；仍需 lead 评审后再决定是否用于任何后续 WorldSnapshot/控制链。
