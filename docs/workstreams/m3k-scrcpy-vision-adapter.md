# M3K — scrcpy 视频包 → LiveVisionStatePipeline 适配层（离线）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：离线适配层；**未访问设备/模拟器/ADB/网络、未打开 socket、未启动子进程/解码外部文件**；未提交视频/截图/模型。
- 新增：`src/qiuqiu/vision/scrcpy_adapter.py`、`tests/vision/test_scrcpy_adapter.py`、本文件；未修改 M3J `live_state.py`、M3C `screen_state.py`/`video_decode.py`、`device/scrcpy.py`/`scrcpy_protocol.py`、`knowledge/*.yaml` 或共享文件。
- 复用：`qiuqiu.device.scrcpy.parse_video_packet_meta` 与 `PTS_MASK`（只读导入，不启动连接）、`ScrcpyProtocolError`、M3J `LiveVisionStatePipeline` / `TimestampedVideoPacket` / `LiveVisionConfig` / `LiveFrameReason`、M3C `ScreenObservation` / `ScreenStateProvider`。

## 1. 定位

M3J 要求每个 H.264 访问单元带**外部 PTS**，且关键帧 AU 前需有 SPS/PPS config。真实 scrcpy 3.3.4 视频流是「12 字节包头（`pts_flags` + `size`）+ H.264 payload」的包序列，其中 config 包与关键帧/普通帧包分开。`ScrcpyVisionAdapter` 负责：

```text
原始 12 字节头 packet bytes ──parse_video_packet_meta──▶ ScrcpyVideoPacket
                                                        │
              ┌── is_config ──▶ 按顺序拼接/替换 config 缓存（不产生画面）
              │
              └── frame ─────▶ 缺 config / 非关键帧待关键帧 → fail-closed outcome
                               关键帧: config_segment + payload
                               非关键帧: payload
                               pts_ms = pts_us / 1000.0
                                        │
                                        ▼
                            LiveVisionStatePipeline（M3J 全部门禁不变）
                                        │
                                        ▼
                    ScrcpyVisionOutcome（CONFIG / FRAME / REJECTED）
```

适配层不绕过任何 M3J 门禁，不猜测 FPS/时间戳，不产生实体、UID、坐标、动作或模式判定。

## 2. 公开 API

### 错误类型

- `ScrcpyAdapterError(ValueError)`：`ScrcpyVideoPacket` 字段非法（pts_us 类型/范围、payload 非 bytes、flags 非 bool）。
- 现有 `ScrcpyProtocolError`：原始包头畸形、长度不足/截断/尾随字节、超过 `MAX_PACKET_BYTES` 等协议解析错误。

### `ScrcpyVideoPacket`（frozen dataclass）

- 字段：`pts_us: int | None`（必填，无默认；`None` 用于表示缺失时间戳，适配器 fail-closed 为 `missing_pts`）、`payload: bytes`（必填，bytes-like 归一为 bytes；允许空仅为让适配器输出 `empty_payload`）、`is_config: bool = False`、`is_key_frame: bool = False`。
- 校验：`pts_us` 为 `None` 或非 bool 的 `0 <= pts_us <= PTS_MASK`；`payload` 必须 bytes-like；flags 必须 bool；否则 `ScrcpyAdapterError`/`TypeError`。
- `pts_us` 直接来自 scrcpy 包头低 62 位（`PTS_MASK`），单位微秒；适配器转换 `pts_ms = pts_us / 1000.0`，不四舍五入。

### `parse_scrcpy_video_packet(raw) -> ScrcpyVideoPacket`

- 要求 `raw` bytes-like 且至少有 12 字节头；对 `raw[:12]` 调用现有 `parse_video_packet_meta`（复用 `PTS_MASK`、`PACKET_FLAG_CONFIG`、`PACKET_FLAG_KEY_FRAME` 解析）。
- 严格校验 `len(payload) == meta.size`：不足 → `ScrcpyProtocolError("truncated ...")`；多余 → `ScrcpyProtocolError("trailing bytes ...")`；`size > MAX_PACKET_BYTES` → `parse_video_packet_meta` 抛错；头不足 → `ScrcpyProtocolError`。
- 返回 `ScrcpyVideoPacket(pts_us=meta.pts_us, payload=..., is_config=meta.is_config, is_key_frame=meta.is_key_frame)`。

### `ScrcpyVisionAdapter`

```python
adapter = ScrcpyVisionAdapter(
    now_ms=callable,           # 必填，透传 M3J；外源毫秒时钟
    config=None,               # 透传 LiveVisionConfig；默认 1920×1080/0 旋转/500ms/0.60
    classifier=None,           # 透传 ScreenStateProvider；默认 M3C 保守分类器
    include_frame_bgr=False,   # 透传；默认结果不含原图
)
```

- 方法：
  - `process_packet(packet: ScrcpyVideoPacket) -> ScrcpyVisionOutcome`
  - `process_raw_packet(raw: bytes|bytearray|memoryview) -> ScrcpyVisionOutcome`（解析失败返回 `protocol_error` outcome）
  - `process_packets(packets: Iterable[ScrcpyVideoPacket | bytes-like]) -> list[ScrcpyVisionOutcome]`（保序；迭代器异常显式传播，耗尽正常结束）
  - `reset(*, clear_config=False)`：调用 M3J `pipeline.reset()`，置 `awaiting_keyframe=True`；默认保留已缓存 config（下一个关键帧可继续拼接），`clear_config=True` 同时清空 config 缓存（之后须先收到 config）。
  - `close()`（幂等）、`with` 上下文；关闭后任何处理/reset 抛 `LiveVisionClosedError`。
- 属性：`pipeline`、`config`、`closed`、`decoder_failed`、`last_pts_ms`、`cached_config`、`config_size`、`awaiting_keyframe`。

### `ScrcpyVisionOutcome`（frozen dataclass）

| 字段 | 含义 |
|---|---|
| `kind` | `ScrcpyOutcomeKind.CONFIG`（config 已缓存，不产生画面）/ `FRAME`（已委托 M3J 管线，含接受或被 M3J 拒绝）/ `REJECTED`（适配层解码前拒绝或协议错误） |
| `pts_us`, `pts_ms` | 外源 PTS 原值与 `pts_us/1000.0`；协议错误/缺失 pts 时为 `None` |
| `is_config`, `is_key_frame` | 输入包标志 |
| `accepted` | 仅 `FRAME` 且 M3J 最终接受时为 `True`；CONFIG/REJECTED/任何拒绝为 `False` |
| `reason` | 适配层 reason 或 M3J `LiveFrameReason.value`；接受时为 `"ok"` |
| `live_result` | `FRAME` 时完整的 M3J `LiveVisionFrameResult`（含 `observation`、`frame_age_ms`、实际宽高、`reason`、可选 BGR），其他情况 `None` |
| `observation` | 帧的 `ScreenObservation`；适配层拒绝且 pts 有效时为 `unknown` 观察（`evidence` 含 `adapter_version`/`reason`/detail）；CONFIG/协议错误/缺失 pts 为 `None` |
| `error` | 适配层拒绝/协议错误的诊断文本（正常帧为 `None`） |
| `config_size` | 当前已缓存 config 段字节数 |

### `ScrcpyAdapterReason`（str Enum）

`config_cached`、`protocol_error`、`missing_pts`、`empty_payload`、`invalid_packet_flags`、`missing_config`、`keyframe_required`。其余帧拒绝 reason 直接来自 M3J（`LiveFrameReason`）：`pts_duplicate`、`pts_regression`、`decode_error`、`decoder_failed`、`unexpected_frame_count`、`geometry_mismatch`、`rotation_mismatch`、`future_pts`、`frame_stale`、`clock_regression`、`classification_error`、`invalid_observation`、`observation_timestamp_mismatch`、`unknown_state`、`low_confidence`。

## 3. 包格式 / config 缓存 / 关键帧拼接规则

### 3.1 scrcpy 协议视频包（只读参考现有实现）

- 12 字节头：`struct >QI` → `pts_flags`（bit63 = CONFIG、bit62 = KEY_FRAME、低 62 位 = `pts_us`）与 `size`（大端 uint32，上限 `MAX_PACKET_BYTES = 16 MiB`），随后 `size` 字节 H.264 Annex-B payload。
- 适配层只解析/重组这些包字节；socket 读取/线程/超时不在本卡（见 §6）。

### 3.2 config 缓存规则

1. `is_config=True` 且 `is_key_frame=False`、payload 非空、pts 有效：不产生帧；payload 按协议到达顺序追加到当前 config 段（多个连续 config 包拼接为 `cached_config`，如 SPS 包 + PPS 包）。返回 `CONFIG` outcome（`accepted=False`, `reason="config_cached"`, `observation=None`）。
2. **任何帧包**（`is_config=False`，包括被拒绝的帧）都会结束当前 config 组；之后到达的新 config 包会**替换**旧段（不追加到旧段），并将 `awaiting_keyframe=True`，要求下一个被接受的帧必须是关键帧。
3. config 包与关键帧标志同时为真 → `invalid_packet_flags`，不更新缓存；空 payload → `empty_payload`，不更新缓存；缺失 pts → `missing_pts`，不更新缓存；协议错误 → `protocol_error`，不更新缓存。
4. 在从未缓存任何 config 之前，关键帧和普通帧一律 `REJECTED`/`missing_config`，**不调用 M3J 管线、不送入解码器**。
5. config 内容本身不做 NAL 级校验（信任 scrcpy CONFIG 包头）；若 config 损坏，关键帧在 M3J 解码阶段 `decode_error` 并 fail-closed。

### 3.3 关键帧拼接规则

- **每个关键帧包**（`is_key_frame=True`）发送给 M3J 的 AU 数据恒为 `cached_config + payload`（当前 config 段始终前置，即使关键帧 payload 自身已带 SPS/PPS 也照样前置；重复参数集在 H.264/实测 PyAV 19.1.0 中可正常解码）。
- 非关键帧只发送原始 `payload`，绝不前置 config。
- `awaiting_keyframe=True` 时（首次 config 后、config 更新后、reset 后），非关键帧 → `REJECTED`/`keyframe_required`（不调用管线）；关键帧被 M3J 处理并**实际解出帧**（结果 `width/height` 非 `None`）后才清除 `awaiting_keyframe`。若关键帧因 `pts_duplicate`/`pts_regression`/`rotation_mismatch`/`decoder_failed`/`decode_error` 等未被解码，则仍保持 `awaiting_keyframe=True`（避免用旧解码状态接受后续帧）。
- `reset()` 默认保留 `cached_config`；下一个关键帧仍按 `cached_config + payload` 发送。`reset(clear_config=True)` 则清空缓存与 config 组，之后必须重新收到 config。

### 3.4 PTS 契约

- 每包 `pts_ms = pts_us / 1000.0` 作为 `TimestampedVideoPacket.pts_ms` 的**外源 PTS**；不读取/猜测帧率，不生成平均间隔时间戳。
- config 包的 PTS 不作为帧时间线；帧包 PTS 的重复/倒退由 M3J `LiveStatePipeline` 在解码前拒绝，返回 `FRAME` outcome，`reason` 为 `pts_duplicate`/`pts_regression`、`live_result.width/height=None`、observation unknown、不更新 `last_pts_ms`，且**不会**送入解码器；下一个 PTS 更大的连续帧可继续。
- 不规则 PTS（例如微秒级抖动）逐帧精确保留；`now_ms` 由调用方注入，帧龄/未来 PTS/时钟倒退门禁完全沿用 M3J。

## 4. 失败路径矩阵

| 场景 | 结果 | 是否更新可信状态 |
|---|---|---|
| 适配器已 close | 抛 `LiveVisionClosedError` | 否 |
| `process_packet` 非 `ScrcpyVideoPacket` / `process_packets` 不支持元素 | 抛 `TypeError` | 否 |
| 原始包 `<12` 字节、截断 payload、尾随字节、header size 超限 | `process_raw_packet` → `REJECTED`/`protocol_error`（`parse_scrcpy_video_packet` 直接抛 `ScrcpyProtocolError`） | 否（config 缓存/PTS/解码器不变） |
| `pts_us=None`（config 或帧） | `REJECTED`/`missing_pts`，`observation=None` | 否 |
| 空 payload（config 或帧） | `REJECTED`/`empty_payload`，observation unknown（帧） | 否（config 缓存不变；帧不送管线） |
| config + keyframe 标志同时为真 | `REJECTED`/`invalid_packet_flags` | 否 |
| 未缓存 config 前的任意帧 | `REJECTED`/`missing_config`（observation unknown，pts 有效时） | 否（不调 M3J/解码器） |
| config 更新/reset 后、关键帧前出现非关键帧 | `REJECTED`/`keyframe_required` | 否（不调 M3J/解码器） |
| 有效 config 包 | `CONFIG`/`config_cached`，无画面、`accepted=False` | 仅更新 config 缓存并置 `awaiting_keyframe=True` |
| 帧进入 M3J 后 PTS 重复/倒退 | `FRAME` accepted=False，reason `pts_duplicate`/`pts_regression`，`live_result` 对应 `LiveFrameReason` | 否（M3J 解码前拒绝） |
| 解码错误（截断关键帧、损坏 AU、缺参数集等） | `FRAME` accepted=False，reason `decode_error`；M3J `decoder_failed=True` | 记录解码器失败；不产生已知状态；后续帧 `decoder_failed` 直到 `reset()` |
| 解码错误后继续送帧 | 适配器直接转交 M3J → `FRAME`/`decoder_failed`，不重试解码 | 否 |
| 关键帧前 config 损坏/缺失导致解码失败 | `decode_error` → fail-closed；需 `reset()` + 有效 config/关键帧 | 不产生已知状态 |
| M3J 其他门禁（几何/旋转/帧龄/未来 PTS/时钟倒退/低置信度/未知/分类异常/观测时间戳） | `FRAME` accepted=False，`reason` 完全沿用 M3J `LiveFrameReason`，observation unknown（低置信/未知保留诊断证据） | 不返回已知状态；不绕过任何门禁 |
| 帧被 M3J 接受 | `FRAME` accepted=True，`reason="ok"`，`live_result`/`observation` 为已知页面观察 | 正常状态；`last_pts_ms` 更新 |
| 包迭代器耗尽 | `process_packets` 正常返回已处理结果 | 仅已处理包的效果 |
| 包迭代器抛异常 | 异常显式传播（不吞、不伪造包、不重试） | 仅该异常前已成功处理的包生效；失败包无状态 |
| `reset()` | 新解码器 + 清 M3J `last_pts_ms`/`decoder_failed`；`awaiting_keyframe=True`；默认保留 config | 清空帧 PTS/解码状态 |
| `reset(clear_config=True)` | 同上并清空 config 缓存 | 后续帧 `missing_config` 直到新 config |

- 所有适配层拒绝都不更新 `last_pts_ms`、不调用 M3J 管线/分类器/解码器（`protocol_error`/`missing_pts`/`empty_payload`/`missing_config`/`keyframe_required`/`invalid_packet_flags`）；config 包不产生画面或观察。
- 任何拒绝/未知都不会被包装成可信状态；下游只能使用 `kind==FRAME && accepted==True` 的 `observation`。

## 5. 测试与验证

- 测试文件：`tests/vision/test_scrcpy_adapter.py`（**25 passed**）。运行时由 ffmpeg 合成 `640×360` lobby 纯色 H.264（8 帧，`keyint=4`、`repeat-headers=1`、`bframes=0`），测试内拆分 Annex-B 访问单元，并把 SPS/PPS 与关键帧剥离成独立 config 包（同时覆盖关键帧自带 SPS/PPS 的情况），再按 scrcpy 12 字节头封装为原始协议包（不入库视频）。
- 覆盖：
  - `parse_scrcpy_video_packet` 复用现有 `parse_video_packet_meta`（monkeypatch spy 验证调用与 header 切片），解析 CONFIG/KEY_FRAME 标志与 `pts_us`；头不足/截断/尾随/超限 `ScrcpyProtocolError`；`ScrcpyVideoPacket` 字段校验。
  - 原始 scrcpy 包序列（config SPS 包 + config PPS 包 + 关键帧 + 7 个后续帧）→ config 拼接、关键帧前拼接、非关键帧不拼接（spy 验证 `TimestampedVideoPacket.data`）、PTS 精确 `pts_us/1000.0`、不规则微秒 PTS 逐帧保留、provider 时间戳一致。
  - 关键帧自身已含 SPS/PPS 时仍前置当前 config（重复参数集可解码）。
  - 缺 config 的关键帧/普通帧均 `missing_config` 且不触达解码器/分类器；config 更新后非关键帧 `keyframe_required`，关键帧恢复；连续 config 包按到达顺序拼接，帧后新 config 替换旧段。
  - 空 payload、缺失 pts、config+keyframe 标志冲突、协议错误（短包/截断/尾随/超限）全部 fail-closed 且不改变缓存/最后 PTS/解码器状态；失败后仍可从有效 config+关键帧正常开始。
  - 重复/倒退 PTS 经 M3J 解码前拒绝（不调用 provider、不更新 last PTS），后续连续帧可继续；重复 PTS 关键帧不错误清除 `awaiting_keyframe`（新增回归）。
  - 截断关键帧 `decode_error` → `decoder_failed` → 后续 `decoder_failed`；`reset()` 保留 config 后从关键帧恢复；`reset(clear_config=True)` 后先 `missing_config` 再 config+关键帧恢复；正常成功后 reset 要求关键帧。
  - M3J 门禁透传验证：默认 1920×1080 配置拒绝 640×360 合成帧（`geometry_mismatch`）、自定义帧龄阈值触发 `frame_stale`、低置信度 `low_confidence`、未知 `unknown_state`、旋转 `rotation_mismatch`；真实 M3C 分类器对合成 lobby 帧返回 accepted（`ScreenPage.LOBBY`，置信度 ≥0.60）；adapter 转发注入 config/classifier/include_frame_bgr。
  - 包源耗尽正常返回、迭代异常显式传播且仅保留已处理包的状态；关闭/幂等 close/上下文关闭后拒绝处理与 reset；非法包类型 `TypeError`。
  - monkeypatch 禁止 `socket.socket/create_connection`、`subprocess.Popen`、`subprocess.run`、`time.sleep`、`AdbClient.__init__`、`ScrcpySession.__init__`、`ScrcpyTouchController.__init__` 后完整 raw 包解码门禁流程通过。
- 全仓：`.venv\Scripts\python.exe -m pytest --tb=short` → **810 passed, 2 skipped**；`.venv\Scripts\ruff.exe check src tests tools` → **All checks passed!**。

## 6. 与真实 scrcpy socket 接入的后续前置条件

本卡只做**离线**包适配，没有连接任何设备/模拟器/ADB，也没有启动 scrcpy 或读取真实 socket。后续设备任务卡接入真实链路前需验证：

1. **socket 读取与包边界**：用现有 `read_exact` 读取 12 字节头 + `meta.size` payload（socket 超时/断开/短读必须显式失败并停用状态）；将完整原始包交给 `parse_scrcpy_video_packet`/`process_raw_packet`。本卡未实现 socket 循环、线程、队列、背压或重连；真实读取/线程/延迟尚未验证。
2. **真实 config 顺序与关键帧边界**：确认 scrcpy-server 实际发送 config 包（一个或多个）与关键帧的顺序、关键帧是否含 SPS/PPS、分辨率变化时是否先发新 config；适配层规则是「连续 config 拼接、帧后新 config 替换并需等待关键帧、关键帧始终前置当前 config」。如真实流出现 config+帧的其它顺序或 AU 合并，必须按 fail-closed 处理并在设备任务中复核。
3. **时间与帧龄**：真实 `pts_us/1000.0` 为外源 PTS；`now_ms` 必须来自到达/判定时刻的本地单调时钟；验证实际采集→解码→判定延迟相对 500ms 阈值的分布，过期帧不得作为实时状态。不得用捕获 FPS 或平均间隔替代 PTS。
4. **几何/旋转/profile**：设备任务须确认当前 profile 为 `1920×1080` / landscape / 0 旋转、`video_to_input_mapping` 1:1 且 `verified_for_version` 匹配 `19.7.3(83001217)`；分辨率/旋转变化必须使 M3J 输出 `geometry_mismatch`/`rotation_mismatch` 并触发停手/unknown。
5. **错误恢复**：真实解码错误/损坏包/截断导致 `decoder_failed` 后必须停用视觉状态，显式 `reset()` 并从带 SPS/PPS 的关键帧恢复；不允许自动跳过坏包或把旧状态继续传给控制层。
6. **状态消费边界**：仍只输出页面级 `ScreenObservation`；没有实体/球体/队友/敌人/UID/坐标/HUD/模式判定，也不接 `WorldSnapshot`/语音/宏/对局控制。后续 `VisionStateProvider → WorldSnapshot` 需在独立任务卡实现并继续保留全部门禁与 `GameProfile` 校验；本卡不修改 M3J/M3C 既有语义。
