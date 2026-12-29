# M3J — 实时视觉状态管线：带外源 PTS 的 H.264 → 屏幕状态门禁（离线）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：离线 Python 管线；**未访问设备/模拟器/ADB、未启动 scrcpy、未访问网络/子进程**；未提交截图/视频/模型/原始采集。
- 新增：`src/qiuqiu/vision/live_state.py`、`tests/vision/test_live_state_pipeline.py`、本文件；未修改 `video_decode.py`、`screen_state.py`、`knowledge/*.yaml` 或共享文件。
- 复用：PyAV 19.1.0 解码（独立 `av.CodecContext`）、M3C `ConservativeScreenStateClassifier` / `ScreenObservation` / `ScreenStateProvider`（语义未改）、`GameUiState` / `ScreenPage`。
- 性质：页面级状态观察与安全门禁。**不产生实体、球体、UID、坐标、模式判定、GameProfile 或任何动作**；不接入 `WorldSnapshot` / 宏 / 对局控制。

## 1. 背景与定位

M3C 已提供离线 `H264FrameDecoder`（整段 Annex-B 解码，支持显式 external timestamps）与颜色/布局 `ConservativeScreenStateClassifier`。实时链路缺少的是：把带外部 PTS 的 H.264 访问单元逐包解码，并在输出页面状态前统一做帧龄、分辨率、旋转、置信度与时间顺序的 fail-closed 门禁。

`LiveVisionStatePipeline` 即该离线中间层：

```text
TimestampedVideoPacket(pts_ms, 完整 H.264 AU, is_key_frame?)
        │  av.Packet(data) → av.CodecContext.decode(...)
        ▼
解码后宽高 + BGR（仅内存，不默认返回）
        │  now_ms() → frame_age_ms = now_ms - pts_ms
        ▼
分辨率/旋转/帧龄/置信度/未知/观测时间戳 门禁
        ▼
LiveVisionFrameResult(pts_ms, width, height, frame_age_ms, ScreenObservation,
                      accepted, reason; 可选 frame_bgr)
```

## 2. 公开 API

### 错误类型

- `LiveVisionError(ValueError)` 基类。
- `LiveVisionConfigError`：配置几何/旋转/阈值非法。
- `LivePacketError`：缺失/非法外源 PTS、空包、非 bytes 数据、`is_key_frame` 非 bool。
- `LiveVisionClockError`：注入 `now_ms` 返回非有限/负数/非数字（含 bool）。
- `LiveVisionClosedError`：管线已关闭仍尝试处理包或 reset。

### `TimestampedVideoPacket`（frozen dataclass）

- 字段：`pts_ms: float`（必填，无默认值）、`data: bytes`（必填，非空 H.264 Annex-B **完整访问单元**）、`is_key_frame: bool | None = None`（可选元数据，仅记录，不替代解码器判断）。
- `__post_init__` 严格校验：`pts_ms` 必须是有限非负实数（拒绝 `None`/`NaN`/`Inf`/负值/`bool`/字符串）；`data` 可接受 `bytes/bytearray/memoryview`，归一为 `bytes`，空数据拒绝；`is_key_frame` 只能 `None` 或 `bool`。
- 语义：不存在 `fps` 参数或时间戳推断；原始 Annex-B 文件无逐帧 PTS，调用方必须提供外部 PTS（scrcpy 包头 `pts_us` 转 ms）。

### `LiveVisionConfig`（frozen dataclass）

| 字段 | 默认 | 校验/含义 |
|---|---|---|
| `expected_width` | `1920` | 正整数；须位于 M3C 分类器支持的横屏 16:9 家族（`>=640×360`，宽高比 `1.68–1.87`）；显式注入其他合法几何（如 `640×360`）可覆盖 |
| `expected_height` | `1080` | 同上 |
| `rotation_quarter_turns` | `0` | 整数 `0..3`；**仅 0 与分类器基线匹配**，非 0 配置合法但管线对每一帧返回 `rotation_mismatch`（fail-closed） |
| `max_frame_age_ms` | `500.0` | 有限正数；`frame_age_ms > max_frame_age_ms` 判 stale（等于阈值仍接受） |
| `min_confidence` | `0.60` | 有限 `[0,1]`；页面已知但 `confidence < min_confidence` 判低置信度 |

非法几何/类型/阈值抛 `LiveVisionConfigError`。默认配置对应已验证的 clean E0 `1920×1080`、0 旋转环境；旋转/分辨率配置不匹配时绝不静默接受。

### `LiveFrameReason`（str Enum）

- 接受：`ok`
- 拒绝：`rotation_mismatch`、`clock_regression`、`decoder_failed`、`pts_duplicate`、`pts_regression`、`decode_error`、`no_frame_decoded`、`unexpected_frame_count`、`geometry_mismatch`、`future_pts`、`frame_stale`、`classification_error`、`invalid_observation`、`observation_timestamp_mismatch`、`unknown_state`、`low_confidence`

### `LiveVisionFrameResult`（frozen dataclass）

- 字段：`pts_ms`、`now_ms`、`frame_age_ms`、`width: int | None`、`height: int | None`、`observation: ScreenObservation`、`accepted: bool`、`reason: LiveFrameReason`、`is_key_frame`、`frame_bgr`（默认 `None`；仅构造管线时显式 `include_frame_bgr=True` 才随结果返回，`repr/compare=False`）。
- 拒绝帧的 `observation` 始终是 `unknown`（`GameUiState.UNKNOWN` + `ScreenPage.UNKNOWN`），`evidence` 含 `pipeline_version` 与 `reason` 及对应诊断字段（例如期望尺寸、帧龄、阈值、最后 PTS、错误摘要）；低置信/未知拒绝保留原 confidence 与候选页面证据。未解码前即被拒绝的帧 `width/height` 为 `None`；解码后拒绝的帧保留实际宽高。
- 结果不保存原图、不保存实体/坐标；`frame_bgr` 默认不返回。

### `LiveVisionStatePipeline`

```python
pipeline = LiveVisionStatePipeline(
    now_ms=callable,              # 必填，无默认；返回毫秒（有限非负实数）
    config=None,                    # 默认 LiveVisionConfig()（1920×1080/0 旋转/500ms/0.60）
    classifier=None,                # 默认 ConservativeScreenStateClassifier(min_confidence=config.min_confidence)
    include_frame_bgr=False,        # 显式要求时才随结果返回 BGR
)
result = pipeline.process_packet(packet)      # 逐包处理
results = pipeline.process_packets(packets)   # 有限批次，保序
pipeline.reset()                              # 显式 resync：新解码器 + 清 last_pts；须从带 SPS/PPS 的关键帧恢复
pipeline.close()                              # 幂等；支持 with；关闭后再处理抛 LiveVisionClosedError
```

- 属性：`config`、`closed`、`decoder_failed`、`last_pts_ms`、`include_frame_bgr`。
- 构造校验：`now_ms` 必须可调用；`config` 为 `LiveVisionConfig` 或 `None`；`classifier` 必须实现 `observe(frame_bgr, timestamp_ms)`；`include_frame_bgr` 必须 bool。
- 每次 `process_packet` 只读取一次注入的 `now_ms`；不读取 wall clock、不 sleep、不猜 fps。

## 3. PTS / 时间戳契约（强制外源 PTS）

1. **不接受 fps 推断**：`TimestampedVideoPacket` 无 `pts_ms` 默认值；构造管线无 `fps` 参数；自定义 `now_ms` 必填无默认。结果 `pts_ms` 逐字来自该包外源 PTS，不做等间隔重采样。测试用不规则 PTS `[1000.0, 1000.5, 1020.25, 1075.0, 1400.0, 1400.1, 2000.0, 2500.5]` 验证逐帧精确映射。
2. **scrcpy 接入换算（后续设备任务）**：`parse_video_packet_meta(header).pts_us`（微秒，scrcpy 3.3.4 12 字节包头）→ `pts_ms = pts_us / 1000.0`；`is_key_frame` 来自包头 KEY_FRAME 标志。`config` 包头（SPS/PPS）不直接送入本管线：调用方应缓存 config payload，并在关键帧访问单元前拼接（或首帧前提供含参数集的完整 AU），否则解码器会报错并按 fail-closed 处理。M3C 已记录原始 raw `.h264` 文件没有逐帧 PTS，不能用文件重放时的猜测 FPS 替代。
3. **严格递增**：按成功进入解码的上一有效 PTS 比较：
   - `pts_ms == last_pts_ms` → `pts_duplicate`；
   - `pts_ms < last_pts_ms` → `pts_regression`；
   - 两者均在解码前拒绝（不送解码器、不更新 `last_pts_ms`、不调用分类器），下一包若 PTS 高于最后有效值且数据流位置连续仍可继续。
4. **包边界**：每个 `TimestampedVideoPacket.data` 必须是**恰好一个完整 H.264 Annex-B 访问单元**（含起始码；关键帧访问单元应含/已拼接所需 SPS/PPS）。管线直接 `av.CodecContext.create("h264","r")` + `decode(av.Packet(data))`，每个完整 AU 预期立即产生 1 帧（实测 PyAV 19.1.0 无需 parser 缓冲/flush）。0 帧 → `no_frame_decoded`；>1 帧 → `unexpected_frame_count` 且标记 `decoder_failed`（外部 PTS 与图像映射不再可信）。多 AU 合并包/仅 SPS/PPS 包在实测中触发解码错误，`decode_error` + `decoder_failed` fail-closed。
5. **解码错误**：`av.error.FFmpegError`/转换错误 → `decode_error` 结果（未知状态、不抛给调用方继续使用）；管线置 `decoder_failed=True`，之后所有包返回 `decoder_failed`，**不自动恢复**；调用方必须显式 `reset()` 并从带 SPS/PPS 的关键帧 AU 重新开始（新 `CodecContext`、清 `last_pts_ms`）。
6. **帧龄**：`frame_age_ms = now_ms - pts_ms`，`now_ms` 在读包/解码后判定时刻由注入函数返回。
   - `< 0` → `future_pts`（时钟早于 PTS，fail-closed）；
   - `> max_frame_age_ms`（默认 500ms）→ `frame_stale`；等于阈值仍接受；
   - `now_ms` 非法 → 显式 `LiveVisionClockError`；`now_ms` 相对上一次读取倒退 → `clock_regression`（拒绝该帧、不调用分类器）。
   - 过期帧不调用分类器、不产生已知状态，结果永远是 `unknown`；绝不把旧帧当实时状态。
7. **无 flush 延迟**：因每包要求完整访问单元并直接产出 1 帧，管线不保留延迟帧；`close()` 丢弃解码器引用。若未来换用会延迟输出的解码路径，必须在接入前重新验证 PTS 对齐并处理 flush。

## 4. 门禁顺序与矩阵

处理顺序（闭管道/非法对象直接抛异常）：

| 顺序 | 条件 | 结果 |
|---|---|---|
| 1 | `pipeline.closed` | 抛 `LiveVisionClosedError` |
| 2 | 参数不是 `TimestampedVideoPacket` | 抛 `TypeError` |
| 3 | `config.rotation_quarter_turns != 0` | `accepted=False`, `rotation_mismatch`，未解码、`width/height=None`、不调用分类器 |
| 4 | `decoder_failed` | `accepted=False`, `decoder_failed`，不重试解码 |
| 5 | `pts_ms < last_pts_ms` / `==` | `pts_regression` / `pts_duplicate`（未解码、不更新 last PTS） |
| 6 | `decode` 抛错 | `decode_error`，置 `decoder_failed=True` |
| 7 | 解码帧数 0 / >1 | `no_frame_decoded` / `unexpected_frame_count`（>1 置 `decoder_failed=True`） |
| 8 | `now_ms` 读取倒退 | `clock_regression`（保留已解码宽高） |
| 9 | 宽高 != `expected_width/height` | `geometry_mismatch`，`width/height` 为实际值 |
| 10 | `frame_age_ms < 0` | `future_pts` |
| 11 | `frame_age_ms > max_frame_age_ms` | `frame_stale` |
| 12 | BGR 转换/布局异常 | `decode_error` + `decoder_failed=True` |
| 13 | 分类 provider 抛异常 | `classification_error` |
| 14 | 返回非 `ScreenObservation` | `invalid_observation` |
| 15 | `observation.timestamp_ms` != 包 `pts_ms`（容差 1e-6） | `observation_timestamp_mismatch` |
| 16 | 页面/UI 有未知（含分类器 `below_confidence_threshold` 映射） | `unknown_state`（分类器 below-threshold 映射为 `low_confidence`） |
| 17 | `observation.confidence < min_confidence` | `low_confidence` |
| 18 | 全部通过 | `accepted=True`, `reason=ok`，`observation` 为已知页面观察 |

- 所有 `accepted=False` 结果的 `observation` 均为 `unknown` 页面/UI；`evidence.reason` 与 `result.reason` 一致并带诊断上下文。
- 分辨率不符、旋转不符、低置信度、未知状态、帧龄超限、未来 PTS、PTS 倒退/重复、解码错误、帧数异常、时钟倒退全部 fail-closed；任何拒绝都不会返回已知页面状态。
- `config.expected_width/height` 默认 1920×1080（clean E0 横屏），可显式注入仍属于分类器支持几何的配置（测试用 640×360 合成夹具）；`rotation_quarter_turns` 默认 0，非 0 时每帧 `rotation_mismatch`；配置本身非法时构造抛 `LiveVisionConfigError`，不静默修补。

## 5. 测试与验证

- 新增合成夹具（测试运行时由 ffmpeg 生成到临时目录，不入库）：`640×360` lobby 纯色 H.264（8 帧、`keyint=4`+`repeat-headers=1`）与 `640×360` 灰色未知页 H.264。
- 测试覆盖（`tests/vision/test_live_state_pipeline.py`，**64 passed**）：
  - `TimestampedVideoPacket` 外源 PTS 必填、缺失/空包/非法类型/NaN/Inf/负值/bool 拒绝；无 fps 参数、`now_ms` 必填无默认（inspect 签名验证）。
  - `LiveVisionConfig` 默认 1920×1080/0°/500ms/0.60 与 21 组非法配置拒绝（几何/旋转/阈值/类型）。
  - 真实合成 H.264 带不规则外源 PTS 逐帧解码：PTS 精确一一映射、无 fps 推断、宽高 640×360、帧龄与注入时钟一致、keyframe 标记随结果保留。
  - 默认配置拒绝非 1920×1080 帧（geometry_mismatch）、真实 M3C 分类器接受合成 lobby（0.98）并拒绝灰色 unknown（`no_rule_matched`）。
  - 帧龄阈值边界（500ms 接受 / 500.0001 拒绝；自定义 120ms 边界）、future PTS、时钟倒退、invalid `now_ms`。
  - PTS 重复与倒退在解码前拒绝（不更新 last PTS、不调用 provider、下一连续帧可继续）。
  - 损坏包 → `decode_error` + `decoder_failed`，后续 `decoder_failed`，`reset()` 后仅从关键帧 AU 恢复；首包仅 P 帧/无参数集、多 AU 合并包、仅 SPS/PPS 包均 fail-closed。
  - 旋转 1/2/3 每帧拒绝；观测时间戳不一致、非 ScreenObservation、provider 异常、低置信度（0.2/0.5999）、未知高置信度（0.99）拒绝；置信度边界 0.60 与自定义 min_confidence。
  - 结果默认不返回原图（`frame_bgr is None`），显式 `include_frame_bgr=True` 才返回 `uint8 (360,640,3)` C-contiguous；`process_packets` 保序；上下文关闭/幂等 close/关闭后拒绝/reset 清理 PTS。
  - monkeypatch 禁止 `socket.socket/create_connection`、`subprocess.Popen/run`、`time.sleep`、`AdbClient.__init__`、`ScrcpySession.__init__` 后完整解码-门禁流程通过；ignored 真实流（若存在）首帧 1224×2712 被默认几何门禁拒绝为 `geometry_mismatch`（不读入用例断言依赖，缺失则 skip）。
- `.venv\Scripts\python.exe -m pytest tests\vision\test_live_state_pipeline.py` → **64 passed**。
- 全仓 `.venv\Scripts\python.exe -m pytest --tb=short` → **785 passed, 2 skipped**；`.venv\Scripts\ruff.exe check src tests tools` → **All checks passed!**。

## 6. 与真实 scrcpy PTS 接入的后续前置条件

本卡只做离线解码与门禁，**未连接任何设备/模拟器/ADB、未启动 scrcpy 视频会话**。后续设备任务卡接入 real-time 链前需要：

1. **包读取与 PTS 传递**：使用已存在的 `parse_video_packet_meta`（12 字节头：`pts_flags`/`size`、`PTS_MASK`、`is_config`/`is_key_frame`）逐包读取；把 `pts_us / 1000.0` 作为 `TimestampedVideoPacket.pts_ms`；跳过 config 包并缓存其 payload；关键帧访问单元前拼接缓存 config（或保证 AU 自带 SPS/PPS）；每个包验证恰好一个完整 AU。禁止用捕获时长/假定 FPS 生成 PTS。
2. **时钟**：注入基于本地单调时钟的 `now_ms`（到达/判定时刻），验证 500ms 阈值的真实延迟分布；帧龄超过阈值必须停手/丢弃而不是继续使用旧状态。
3. **几何/旋转**：确认当前 profile 为 1920×1080 / landscape / 0 旋转、`video_to_input_mapping` 1:1 且 `verified_for_version` 匹配 `19.7.3(83001217)`；分辨率或旋转变化（scrcpy 视频头尺寸/显示旋转）必须 fail-closed（`geometry_mismatch`/`rotation_mismatch`），不得用旧配置硬套。
4. **解码错误与恢复**：真实 socket 断开/截断/损坏包必须进入 `decode_error`/`decoder_failed` 并停用状态输出；恢复只能显式 `reset()` 后从带 SPS/PPS 的关键帧开始；任何未恢复的旧状态不得继续流向控制层。
5. **状态消费边界**：目前仅页面级 `ScreenObservation`；仍需后续任务卡实现真实 `VisionStateProvider` → `WorldSnapshot`（含 stale/低置信/geometry 门禁、`GameProfile` 校验），以及实体/球体/HUD/模式检测。**本卡不生成实体、UID、坐标、动作、模式判定或对局控制**；筛选后的 accepted 结果才可用于后续只读状态，任何拒绝结果必须驱动安全停手/unknown。
6. **验证路径**：先用 ignored 录制流/合成包回放验证 PTS 映射、帧龄、错误处理与资源释放，再在设备任务卡授权下接入真实 scrcpy 包流；不进行匹配或真实对局控制，不修改游戏设置或账号。

## 7. 已知限制 / 未实现

- 未做 H.264 码流参数集缓存/拼接：这是接入层的责任（见 §6）；仅 SPS/PPS 或缺少参数集的访问单元在本管线中 fail-closed 为解码错误。
- 未做自动关键帧恢复：解码错误后必须显式 `reset()`，避免损坏状态继续驱动实时状态。
- 未做硬件解码、零拷贝、背压/队列调度；每次 `process_packet` 同步调用 PyAV 解码并转 BGR，性能与延迟需在真实接入任务中测量。
- 未改变 M3C 分类器规则、阈值、支持几何或 smoke baseline 局限；分类器只对 clean E0 横屏 16:9 家族校准，未知/低置信度全部 fail-closed。
- 未做实体/球体/队友/敌人/UID/坐标/血量/模式检测，也未接入 `WorldSnapshot`、语音播报或任何宏。
