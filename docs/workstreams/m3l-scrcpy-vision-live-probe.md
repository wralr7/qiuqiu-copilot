# M3L — 真实 scrcpy 视频流 → M3K/M3J 视觉门禁只读实测

## 范围与环境

- 日期：2026-12-30；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `250c7da`。
- 设备：`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 横屏捕获 1920×1080 / root 关闭）；ADB `emulator-5556`；scrcpy `3.3.4`；base APK `19.6.0(1960)`（`dumpsys package` 只读观察）；此前 clean E0 配置记录运行态热更 `19.7.3(83001217)`，本轮未通过 UI 重新读取运行态版本。
- 仅启动干净实例并以 `am start` 启动游戏后观察当前大厅；**没有发送任何触摸、按键或控制 socket**；未匹配、未进真实对局、未操作手机或手机模块。
- 结束时 `ldconsole quit --name QiuQiuCleanE0`；`runninglist` 为空；`adb devices -l` 仅剩手机；无 scrcpy 残留进程。
- **未修改 core**：`src/qiuqiu/vision/live_state.py`、`screen_state.py`、`scrcpy_adapter.py` 均未改动。

## 产物

- 新增 `src/qiuqiu/device/vision_live_probe.py`：纯包循环与时间对齐逻辑（可无设备单测）。
- 新增 `tools/device_probe/vision_live_probe.py`：只读 CLI；`ScrcpySession(video=True, control=False)`，读取真实 12 字节视频包头和精确 `meta.size` payload。
- 新增 `tests/device/test_vision_live_probe.py`：9 项无设备测试（fake socket/packet 流、短读、超时、EOF、截断、非法 header、适配器清理、统计与 metadata）。
- 实测脱敏 JSON：ignored `artifacts/m3l/vision_live_probe.json`；另留两次时钟原点排查的 ignored JSON（`vision_live_probe_attempt1_config_anchor.json`、`vision_live_probe_attempt2_frame_anchor_stale.json`），未提交任何视频/截图/日志。

## 读取方式与证据边界

- 实际视频头：`h264`、`1920×1080`（`ScrcpySession.header`）。
- 每包严格读取 `12-byte header + meta.size bytes payload`；`parse_video_packet_meta` 解析 `pts_flags/size`；完整 raw 包交给 `ScrcpyVisionAdapter.process_raw_packet()`；适配器再交给 M3J `LiveVisionStatePipeline`；`now_ms` 使用本地 `time.monotonic()`（在每帧判定时读取），`LiveVisionConfig=1920×1080 / 0 旋转 / max_frame_age_ms=500 / min_confidence=0.60`。
- Probe 全程只记录包头字段（`header_hex`、PTS、size、flags）、结果、页面/置信度、耗时和错误；JSON 不包含视频 payload、截图或任何 UID/昵称。
- **时钟域对齐（关键实测）**：
  - 真实 scrcpy 流的第一个包是 config：`pts_us=0`；第一个真实帧是 keyframe：`pts_us=237571964`（约 237.572 s，编码器/系统时间域），不是 0。
  - M3K 明确 `config` 包的 PTS 不属于帧时间线，因此探针在**首个非 config 帧包到达时**把本地单调时钟锚定到该帧的外源 PTS：`now_ms = first_frame_pts_ms + (local_monotonic_s - first_frame_arrival_s) * 1000`。
  - 若错误地按 config 的 PTS=0 锚定，整段帧都会得到负 `frame_age_ms` 并触发 `future_pts`；这是探针原点选择问题（第一次尝试的 blocked JSON 已留档），不是 M3K/M3J 协议不匹配；按首个帧包锚定后无 `future_pts`。
  - `frame_age_ms` 因此是相对首个帧到达的流水线帧龄（包含到达后排队/解码/判定等待），**不包含**相机采集到编码器的时间；后者需要 host/device 共享时钟，本轮未测。

## 实机探针结果（最终运行）

命令（无任何 `input`/control 参数）：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\vision_live_probe.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  --scrcpy-dir ops\local\tools\scrcpy-3.3.4 `
  --duration-s 10 --hard-timeout-s 20 --min-packets 150 --min-frames 30 `
  --output artifacts\m3l\vision_live_probe.json
```

### 传输、包与门禁计数

| 项目 | 实测 |
| --- | --- |
| 安全/只读 | `control_socket_present=false`；`touch_input_sent=0`；未导入/创建 `ScrcpyTouchController` |
| 实际时长 / 停止原因 | `10.010 s` / `duration_and_targets_reached` |
| 视频包总数 | **274**（≥150；≥30 帧目标满足） |
| config / keyframe / 普通帧包 | **1 / 1 / 273** |
| 实际解码帧（`width/height` 非空） | **273** |
| accepted / rejected（FRAME） | **29 / 244**（adapter 层拒绝 0；socket/protocol/decode 错误 0） |
| accepted 页面分布 | **lobby 29**（ui_state 全部 lobby；置信度 0.90–0.91 级） |
| 拒绝 reason | **frame_stale 244**；`ok` 29；`config_cached` 1 |
| 最后一次帧包结果 | `frame_stale` + unknown（门禁正确拒绝）；最后一次 accepted 帧为 `lobby`（`index=273`，pts_ms=246645.213，confidence=0.9044） |
| `session_cleanup` / adapter | `closed=true`、`error=null`；`adapter_closed=true`、`adapter_close_error=null` |

### 真实包头与 PTS 顺序

- 包 1（config）：`header_hex=800000000000000000000022` → `is_config=true, is_key_frame=false, pts_us=0, size=34` → `kind=config, reason=config_cached, config_size_after=34`。
- 包 2（keyframe，首个真实帧）：`header_hex=400000000e290f7c00033a80` → `is_key_frame=true, pts_us=237571964, pts_ms=237571.964, size=211584` → 解码 `1920×1080`，accepted=true，`page=lobby`，`confidence=0.9138`，`frame_age_ms=23.746`。
- 包 3–274：全部为普通帧、无额外 config/keyframe；解析路径未出现 `missing_config`、`keyframe_required`、`invalid_packet_flags`、`protocol_error`、`decode_error`、`unexpected_frame_count`、`pts_duplicate`、`pts_regression`。
- 帧 PTS 分析（273 个帧包）：首 `237571.964 ms`、末 `246693.968 ms`；`duplicate_count=0`、`regression_count=0`、`strictly_increasing=true`；相邻 PTS 差 min `7.815` / p50 `33.035` / p95 `48.274` / max `82.118 ms`（实时流约 30 fps，非恒定间隔，未使用 FPS 推断）。

### 延迟（毫秒）

| 指标 | count | min | p50 | p95 | max |
| --- | ---: | ---: | ---: | ---: | ---: |
| `frame_age_ms`（全部 273 个帧包） | 273 | 23.746 | 626.359 | 770.067 | 810.067 |
| `frame_age_ms`（29 个 accepted 帧） | 29 | 23.746 | 488.432 | 498.873 | 499.653 |
| `decode_to_now_call`（到达→M3J `now_ms` 调用，解码已完成后） | 273 | 1.990 | 3.780 | 6.499 | 23.847 |
| `classifier_timing_ms`（`ConservativeScreenStateClassifier.observe`，仅 accepted 帧 29 次） | 29 | 250.010 | **306.511** | 333.088 | 345.181 |
| `accepted_frame_process_ms`（真实 pipeline 总 process，29 accepted 帧） | 29 | 256.908 | **312.493** | 340.468 | 350.764 |
| `decode_plus_gate_process_ms`（全部 273 帧） | 273 | 2.028 | 3.946 | 312.742 | 350.764 |
| `packet_process_ms`（含包 1 config，274 包） | 274 | 0.063 | 3.935 | 312.711 | 350.764 |

### 结论与实时性判断

- **M3K/M3J 适配契约实测通过**：视频头 1920×1080/h264、单 config（PTS 0）、单 keyframe、273 个帧包全部解码且 PTS 严格递增；无协议/解码/adapter 拒绝，无 geometry/rotation/clock/future-PTS 拒绝；`LiveVisionStatePipeline` 对 500 ms 门槛与 unknown 门禁按预期工作。按任务卡“与适配假设不符才 blocked”的定义，**协议/适配未 blocked**（JSON `status=ok`）。
- **但实时性明显不达标（degraded，不可据此启用控制）**：29/273 帧 accepted（accepted ratio **0.1062**），244/273 为 `frame_stale`。主要瓶颈是 accepted 才执行的 `ConservativeScreenStateClassifier.observe` 单帧 p50 **306.5 ms**（accepted 帧总 process p50 312.5 ms）；相对地，到达→`now_ms` 调用的解码段 p50 仅 **3.8 ms**。一次 ~306 ms 的分类会延迟后续读包，使后续 `frame_age_ms` 超过 500 ms 并被正确拒绝；待帧龄回落后下一次 accepted 再次重复，因此形成约 10% accepted 的周期。
- **门禁没有被绕过、没有降阈值**：所有 `frame_age > 500 ms` 的帧都返回 `accepted=false` + `unknown`/`frame_stale`；没有把 `frame_stale` 伪装成已知页面；最终帧就是 stale unknown，最后 accepted 为更早的 `lobby`。
- **后续前置**：本卡结论不是“实时视觉可用”。在 M3M 或任何控制/WorldSnapshot 消费前，需要另行优化 1080p 分类器或采用不改变 fail-closed 语义的低延迟路径，并复测 accepted ratio/frame_age；不得把本轮 `status=ok` 理解为实时性能验收通过，也不得修改 M3J/M3K 核心门禁来放宽 500 ms 门槛。
- **限制**：未验证采集→编码→网络绝对延迟；未验证实体/球体/HUD/坐标/模式；未使用控制 socket 或触摸；只覆盖大厅单次 10 s；base APK `dumpsys` 为 19.6.0(1960)，运行态热更版本未在本轮重新读取。

## 无设备测试与校验

- 新增 9 项测试（`tests/device/test_vision_live_probe.py`）：
  - 单调时钟锚定/偏移；
  - 12 字节 header + payload 的短读重组、精确 payload 长度；
  - EOF、header 截断、payload 截断；
  - header idle timeout、partial timeout；
  - config + keyframe + frame 的统计、PTS、页面分布、adapter 清理；
  - `page_unknown` 不算协议 blocked；
  - 非法 header size 的 `protocol_error`；
  - timeout 后 adapter 关闭与 blocked；
  - 数值分位数与运行时 metadata/cleanup 标记。
- 校验结果：`pytest tests/device -o addopts="" -q` **132 passed**；既有 `pytest tests/vision -o addopts="" -q` **127 passed**；`ruff check src/qiuqiu/device tools/device_probe tests/device` 通过；未改 core 文件/共享 `__init__.py`/profile。

## 保存的证据（ignored，不提交）

- `artifacts/m3l/vision_live_probe.json`：最终 10.010 s 真实流完整统计与 274 包脱敏时间线。
- `artifacts/m3l/vision_live_probe_attempt1_config_anchor.json`：按 config PTS=0 锚定导致 299 帧全部 `future_pts` 的排查证据。
- `artifacts/m3l/vision_live_probe_attempt2_frame_anchor_stale.json`：改为首帧锚定后、加分类器耗时拆解前的 277 帧统计。
- 原始视频/截图/日志均未入库。

## M3L 后门禁状态

- **已实测**：真实只读 scrcpy 视频 socket → 12 字节包→ M3K adapter → M3J external-PTS pipeline 的完整链路；config/PTS/关键帧/解码/门禁全链路有真实 JSON 证据；零触摸、零控制 socket、零匹配、无手机模块。
- **未通过实时性门槛**：分类器 latency 导致大部分帧 stale；M3J 500 ms 门禁保持原样。需 lead 安排内核/性能后续，不应把 `status=ok`（协议适配）解读为实时可用或控制放行。
