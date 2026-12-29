# M4B — 流式音频 → VAD → ASR → VoiceRuntime 管线（PC）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `9d477f6`（M3 收尾后快进）
- **范围：** PC 端本地流式语音管线；**未访问手机/ADB/游戏，未改共享文件（`AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`）**。
- **测量性质：** 合成 TTS 夹具 + 内存白噪声/静音间隔，经流式分窗喂入；**真实麦克风仍未验证**。

> **M4D 更新（后续加固）：** `VoicePipeline` 现默认 `segment_padding_ms=160`（仅扩展送 ASR 的窗口，VAD 段坐标不变）、短文本（≤2 字）stop 二次窗口复核，`IntentParser` 增加整句重复折叠与单字 stop 尾音节保护；下方第 3 节数据为 M4B 历史基线，最新前后对照与指标见 `docs/workstreams/m4d-stop-hardening.md`。

## 1. 架构与新增文件

```text
AudioSource (fake chunks / optional SoundDeviceAudioSource)
   │  or direct feed(samples, sample_rate, now_ms)
   ▼
per-chunk resample to 16 kHz → _StreamTimeline (sample ↔ now_ms)
   ▼
StreamingVAD: StreamingSileroVAD (512-sample window accumulation)
             / StreamingEnergyVAD (20 ms frame fallback)
   │  RawSegment(start_sample, end_sample, ready_at_sample, samples)
   ▼
VoicePipeline pending segments
   ▼
Recognizer.recognize_samples(segment.samples, 16000)   # LocalASREngine / fake
   ▼
VoiceRuntime.handle_transcript(asr_text, decision_now_ms)
   │  stop / dispatch executable MATCHED / clarification / info / ignored
   ▼
PipelineResult (segment bounds, VAD ready, ASR/decision/e2e latency, action)
```

| 路径 | 说明 |
|---|---|
| `src/qiuqiu/runtime/voice_pipeline.py` | 新增 `VoicePipeline`、`StreamingSileroVAD`、`StreamingEnergyVAD`、`AudioChunk`/`AudioSource`/`SoundDeviceAudioSource`、结果模型 |
| `tests/runtime/test_voice_pipeline.py` | 13 项测试（fake 音频/ASR/sink/player、真实 Silero 条件测试） |
| `tools/voice_bench/run_pipeline_bench.py` | 合成流基准，逐段对比离线 `vad_bench.json` 并测端到端延迟 |
| `tools/voice_bench/results/pipeline_bench.json` | 脱敏实测 JSON（不含音频/本机绝对路径） |
| `docs/workstreams/m4-voice-pipeline.md` | 本文件 |

未新增第三方依赖；沿用 `requirements-voice.txt`（含可选 `sounddevice>=0.5`）。

## 2. API 与流式边界

### 2.1 音频源与 VAD

- **`AudioChunk(samples, sample_rate, now_ms)`**、**`AudioSource` 协议**：`read() -> AudioChunk | None`、`close()`。
- **`SoundDeviceAudioSource`**：可选真实设备回调适配；`start()` 前不创建线程/不打开设备；回调把单声道 float32 块与 `time.monotonic()` 毫秒戳入有界队列；`read(timeout_s)` 取块；`close()` 停止/关闭输入流并放 sentinel（幂等，关闭异常通过 `VoicePipelineError` 暴露）；`dropped_chunks` 计数。**仅用 fake sounddevice 模块测试，未验证真实设备。**
- **`StreamingSileroVAD(config, detector_factory=None, model_report=None)`**：
  - 复用 `VADConfig`/`verify_vad_model`（先校验 `silero_vad.onnx` SHA-256）；懒加载 `sherpa_onnx.VoiceActivityDetector`。
  - `push(samples_16k)` 累积跨块余量，只在凑满 `window_size=512` 时喂检测器，因此任意 `feed` 块大小与离线按 512 分窗一致；`flush()` 对末尾不足 512 的余量补零喂入并调用 `detector.flush()`，随后重置检测器/计数供下一轮使用；`reset()` 丢弃余量与检测器内部状态；`pending_samples` 为未成窗余量。
- **`StreamingEnergyVAD(config)`**：20 ms 帧增量实现，帧边界/最短静音/最短语音与离线 `EnergyVAD` 相同，作为无 Silero 模型时的保守回退（白噪声误报局限见 M3B 文档）。

### 2.2 `VoicePipeline`

```python
pipeline = VoicePipeline(vad=..., asr=..., runtime=..., audio_source=None)
results = pipeline.feed(samples, sample_rate, now_ms)
results += pipeline.flush()            # 可选 now_ms 仅校验
results += pipeline.pump_source(max_chunks=None, flush_at_eof=False)
stopped = pipeline.stop(now_ms=None)
```

- `feed(samples, sample_rate, now_ms)`：`now_ms` 是**本块最后一个样本的结束时间戳**（非负 int，同一 pipeline 内非递减；时钟倒退抛 `ValueError`）；空块返回 `()`；非 16 kHz 输入按块 `resample` 到 16 kHz（逐块重采样，边界无状态，文档标注局限）。返回本块内被 VAD 结束并完成 ASR/决策的 `PipelineResult` 元组。
- `flush()`：把 VAD 余量送完/结束当前轮，处理剩余段，然后重置 VAD 与时间线；可继续用于下一轮 `feed`。空轮返回 `()`。
- `pump_source()`：从注入 `AudioSource.read()` 拉块喂入；`flush_at_eof=True` 时在 EOF 后 `flush()`；未配置源抛 `VoicePipelineError`。
- 只读属性：`is_stopped`、`is_failed`、`last_error`、`pending_segment_count`、`pending_audio_samples`、`segment_count`、`audio_source`。
- **`PipelineResult`** 关键字段：`segment_index`、`start_sample/end_sample/ready_at_sample`、`start_ms/end_ms/vad_ready_sample_ms`（16 kHz 音频相对时间，用于与离线基线对比）、`ready_at_ms/segment_end_at_ms`（按 `feed now_ms` 映射的流时间）、`vad_lag_ms`（VAD 段尾→ready）、`asr_ms`（`recognize_samples` 墙钟）、`decision_ms`（`VoiceRuntime.handle_transcript` 墙钟）、`e2e_latency_ms = vad_lag_ms + asr_ms + decision_ms`、`asr_text`、`voice_result`、`error`。
- **`PipelineStopResult`**：`runtime_result`、`cleared_segments`、`cleared_audio_samples`（`vad.pending_samples` 捕获值，含未成窗余量/能量段缓存）、`source_closed`、`errors`。

### 2.3 停止时序与异常 fail-closed

**`stop(now_ms)`（同步）**：

1. 置 `is_stopped=True`；清空待处理段队列（`cleared_segments`）；读取并重置 VAD 余量/缓存（`cleared_audio_samples`、`vad.reset()`）；重置时间线。
2. 调用 `runtime.handle_transcript("停", now)` → `VoiceRuntime` 清空播报队列、重置冷却、调用 `sink.stop_all()` 与 `tts_bank.stop(player)`（任一抛错仍执行另一路）。
3. 关闭 `audio_source`（仅一次；异常记入 `errors`）。
4. 返回 `PipelineStopResult`。重复 `stop()` 仍走 runtime stop 路径（sink/TTS 幂等停手），清理计数为 0、`source_closed=False`；`feed/flush` 在 stop 后抛 `VoicePipelineError("pipeline is stopped")`。

**抢占细节**：

- **ASR 期间重入 stop**：fake ASR 在 `recognize_samples` 内调用 `pipeline.stop()` → stop 立即清队列/停 sink/TTS/关源；ASR 返回后该段不进入 `VoiceRuntime`，结果 `error="stopped_before_decision"`、`voice_result=None`，同批剩余待处理段被清除，不会派发。
- **ASR 异常**：捕获后调用 `_emergency_stop`（runtime `停` 路径 + 重置 VAD + 关源），返回带 `error="asr: ..."` 与 `voice_result=STOP` 的结果，置 `is_failed=True`；后续 `feed/flush` 抛 `VoicePipelineError("pipeline is halted ...")`，不执行不确定命令。
- **VoiceRuntime 异常**：同上，`error="runtime: ..."`，紧急 `停` 路径执行，后续 halted。
- **VAD push/flush 异常**：紧急停手 + 关源后置 `is_failed=True` 并抛 `VoicePipelineError`。
- 正常路径中 `VoiceRuntime` 自身门禁不变：clarification/research-only/ignored 不派发；仅精确可执行角色切换或注入的 verified 技巧 fixture 会生成 envelope；缓存 miss 不联网/不合成。

## 3. 合成流实测

### 3.1 配置

- 152 条流 = 38 条 SAPI 口令别名 × 4 条件（`quiet`、`white_low` 20 dB、`white_mid` 10 dB、`short_gap` 0.12 s），与 `run_vad_bench.py` 相同的确定性种子/夹具构造；按 20 ms（320 样本）块喂入，`now_ms` 为累计块尾时间（从 0 起按 16 kHz 样本时长取整）。
- VAD：Silero（`threshold=0.3`、`min_speech=0.15s`、`min_silence=0.25s`、`max_speech=8.0s`、`window=512`、16 kHz、CPU 1 线程）。
- ASR：`LocalASREngine` SenseVoiceSmall int8（`model.int8.onnx` 239,233,841 B，SHA-256 `c71f0ce0…`；`tokens.txt` 315,894 B，SHA-256 `f449eb28…`），CPU 4 线程；**加载墙钟 3872.3 ms**；Silero VAD 加载 24.9 ms。
- Runtime：真实 `IntentParser`（pinyin 开启）+ 真实 `VoiceRuntime`，fake sink（记录 envelope/stop 调用）+ cache-less phrase bank（`get=None` → 播报 `CACHE_MISS`，不播 TTS、不联网/不合成）；`decision_ms` 因此不含真实 TTS 播放/声卡延迟。

### 3.2 流式切段 vs 离线参考

逐条对比 `tools/voice_bench/results/vad_bench.json` 的 Silero 离线 `segments_ms`（`[start_ms, end_ms, ready_at_ms]`，0.1 ms 精度）：

| 条件 | 流数 | 流式段数 | 离线一致流数 | 不一致 |
|---|---:|---:|---:|---:|
| quiet | 38 | 38 | 38/38 | 0 |
| white_low | 38 | 38 | 38/38 | 0 |
| white_mid | 38 | 38 | 38/38 | 0 |
| short_gap | 38 | 38 | 38/38 | 0 |
| **合计** | **152** | **152** | **152/152（100%）** | **0** |

- 单元测试另验证 `StreamingEnergyVAD` 与离线 `EnergyVAD` 在多种分块下样本级一致；`StreamingSileroVAD` 与离线 `SileroVAD.process` 在 fake 检测器（1500 样本跨块+补零 flush）和真实 Silero 模型（SAPI 夹具）下段坐标/ready 一致。

### 3.3 意图、stop 与安全门禁

| 条件 | 意图命中 | stop 命中 | 动作分布（stop / dispatch / clarification / ignored / info） | 高风险（确认门禁 / 漏识 fail-closed） |
|---|---:|---:|---|---|
| quiet | 34/38 | 7/7 | 7 / 4 / 19 / 4 / 4 | 10 / 0 |
| white_low | 34/38 | 7/7 | 7 / 5 / 19 / 3 / 4 | 9 / 1 |
| white_mid | 29/38 | 6/7 | 6 / 3 / 19 / 7 / 3 | 7 / 3 |
| short_gap | 26/38 | 7/7 | 7 / 5 / 11 / 12 / 3 | 4 / 6 |
| **合计** | **123/152（80.9%）** | **27/28** | **27 / 17 / 68 / 26 / 14** | **30 / 10** |

- **高风险 feed/merge 40 条**：30 条识别为高风险 → `clarification` + `requires_confirmation=true` + `executable=false`；10 条 ASR 漏识 → `ignored` 或 `clarification`（intent 为空）且 `executable=false`；**可执行/已派发 0**。全表 `error_results=0`。
- **派发 17 条**：全部为精确角色切换 envelope（`switch_role_support`/`switch_role_commander`，本地行为角色，不是游戏宏）；`non_role_switch_dispatch_count=0`。
- **stop**：期望 28 条，检出 27 条（96.4%），**漏停 1 条**：`white_mid` 下 `取消 → 交。` 被 ASR 误识为 `ignored`，未触发 stop；**误停 0**。这是噪声下漏停风险，E6 音频门禁未通过。
- 意图命中低于 M2E 离线文本的 98.1% 的原因（已逐条核对）：
  - **VAD 裁剪影响轻声短口令**：quiet 漏 4 条均为 retreat 短词，`撤→可。`、`跑→好。`、`退→会。`、`别浪→别了。`；VAD 送 ASR 的是裁剪后的段（比原 WAV 更短/更轻），ASR 置信度下降。
  - **短间隔合并导致重复文本**：`short_gap` 的 0.12 s 间隔被 VAD 合并为一段，两遍口令合成一个段，ASR 输出 `全为我全为我。` 等重复文本，`IntentParser` 别名表不含重复形式 → 12 条 ignored。
  - **白噪声误识**：white_mid 下 `取消→交。`、`顶给我→给我。`、`合给我→给我。`、`过来合→霍尔来河。`、`你辅助→辅助。`、`你指挥→指挥。` 等。
  - 10 条高风险漏识均未派发；3 条 `clarification`（intent 空）为模糊/低置信兜底，不是执行。

### 3.4 合成流端到端延迟

定义：

- **VAD lag** = VAD ready 时刻 − VAD 段尾（段内尾静音/缓冲）；
- **尾判定（参考语音结束）** = VAD ready − 参考有效语音结束（与 M3B `vad_bench` 的 tail 口径一致）；
- **e2e（段尾）** = VAD lag + ASR + decision；**e2e（参考语音结束）** = 尾判定（参考）+ ASR + decision。

| 条件 | VAD lag p50/p95 (ms) | ASR p50/p95 (ms) | decision p50/p95 (ms) | e2e（段尾）p50/p95 (ms) | 尾判定（参考）p50/p95 (ms) | e2e（参考）p50/p95 (ms) |
|---|---:|---:|---:|---:|---:|---:|
| quiet | 250.0 / 250.0 | 119.5 / 167.3 | 0.38 / 0.60 | 369.8 / 417.8 | 336.0 / 671.6 | 462.4 / 800.7 |
| white_low | 250.0 / 250.0 | 140.7 / 186.7 | 0.42 / 0.64 | 391.1 / 437.2 | 590.0 / 693.2 | 733.3 / 869.6 |
| white_mid | 250.0 / 250.0 | 141.2 / 198.3 | 0.43 / 0.65 | 391.8 / 448.6 | 632.0 / 763.0 | 767.4 / 922.9 |
| short_gap | 250.0 / 250.0 | 187.7 / 276.2 | 0.45 / 0.77 | 437.8 / 526.6 | 456.0 / 517.6 | 648.2 / 732.3 |
| **总体** | **250.0 / 250.0** | **145.4 / 222.3** | **0.41 / 0.67** | **395.2 / 473.1** | **534.0 / 719.6** | **690.7 / 892.6** |

- 总体均值：ASR 151.5 ms、decision 0.41 ms、e2e（段尾）400.2 ms、尾判定（参考）530.7 ms、e2e（参考）682.5 ms。
- 延迟由 `min_silence=0.25 s` 等待窗 + ASR（实际 `recognize_samples` 含特征提取/解码，约 120–190 ms p50）+ 极小的意图/缓存检查组成；未含 TTS 播放、声卡/扬声器队列、真实麦克风采集缓冲与操作者说话时长。
- 与 M3B 离线 VAD 表对照：quiet 尾判定 p50 336 ms 一致；white_low/white_mid p50 590/632 ms（本表统计全部 38 条，离线表仅统计覆盖≥90% 的 31 条）；short_gap 456 vs 452 ms 接近；**流式切段与离线段逐项一致**，延迟差异来自统计口径（段尾 vs 参考结束）与 ASR/决策追加时间。

## 4. 测试与验证

新增 `tests/runtime/test_voice_pipeline.py`（13 项）：

1. `StreamingEnergyVAD` 多种分块下与离线 `EnergyVAD` 样本级一致（含短间隔合并/短脉冲过滤）。
2. `StreamingSileroVAD` mock 检测器下与离线 `SileroVAD.process` 段一致（跨块 333/400/767、末尾补零 flush、重置）。
3. 流式段完整送入 fake ASR，经 `VoiceRuntime` 得到 STOP / CLARIFICATION / IGNORED，分别验证 sink.stop_all、TTS stop、无派发、缓存确认句播放、ASR 收到的样本长度等于段长。
4. stop 抢占：清空 pending 音频、runtime 播报队列、同时停 sink/TTS、关闭音频源、重复 stop 幂等、stop 后 feed/flush 报错。
5. ASR 期间重入 stop：丢弃当前段与同批剩余段、不进入 runtime、返回 `stopped_before_decision`、sink/TTS 停手。
6. ASR 异常 / runtime 异常：紧急 stop、返回错误结果与 STOP、后续 halted（不执行不确定命令）。
7. `pump_source` 假块流、`flush_at_eof`、非 16 kHz（48 kHz）分块重采样喂入。
8. 无尾静音时 `flush()` 补零结束段并重置下一轮时间线。
9. 参数校验（负/布尔/浮点 `now_ms`、非法采样率、时钟倒退、空 `flush`、stop 后使用、缺失 ASR/VAD）。
10. `SoundDeviceAudioSource` 用 fake sounddevice 模块验证回调入队、超时、关闭幂等与关闭异常包装。
11. 真实 Silero 模型条件测试（`skipif` 模型/夹具不存在）：真实流式段与离线 `SileroVAD.process` 段坐标/ready/样本长度一致。

验证结果：

- 全量 `pytest`：**377 passed, 2 skipped**（既有 364 + 新增 13）。
- 全仓 `ruff check .`：**All checks passed**。
- `tools/voice_bench/results/pipeline_bench.json` 已脱敏扫描：无本机绝对路径/用户名/音频数据；未提交模型/WAV/录音/日志。
- 未访问手机/ADB/游戏；未改共享文件或主工作区。

复现：

```powershell
uv pip install --python .venv/Scripts/python.exe -r requirements-voice.txt
# 模型已放在 ignored artifacts/voice_models/（SenseVoiceSmall int8 + silero_vad.onnx）
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe tools\voice_bench\run_pipeline_bench.py
.venv\Scripts\python.exe -m pytest tests\runtime\test_voice_pipeline.py -q
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check .
```

## 5. 限制、风险与下一步

1. **真实麦克风仍未验证**：本任务所有流式数据均为合成 TTS + 内存噪声；M3B 的 mic 探针仅约 −64 dBFS 回环、0 VAD 段，M4B 未重试成功采集。`SoundDeviceAudioSource` 只做了 fake 模块单测；不能宣称真实麦克风/房间噪声/距离/口音验收。
2. **噪声下 stop 漏检**：10 dB 白噪声 `取消→交。` 被忽略（27/28 检出，0 误停）。`stop/取消/别动` 是最高优先级安全语义，E6 判据（漏停率=0）未满足；下一步应加停止词专用检测/小模型或对低置信度短句做二次确认/重询，不能把本次结果当作可上线语音门禁。
3. **流式裁剪降低短口令 ASR 命中**：意图命中 80.9%，显著低于离线整段文本的 98.1%；quiet 4 条 retreat 短词被裁剪后误识，short_gap 合并导致重复文本无法匹配。后续可评估 VAD 前后 padding 余量、AGC/增益、短词专用缓冲、重复文本折叠（需谨慎）与 ASR 领域偏置。
4. **延迟较高**：参考语音结束到决定 p50 461–767 ms（含 250 ms 静音判定 + 120–190 ms ASR）；真实语音还需加采集/声卡/扬声器延迟。可调 `min_silence`、对 stop 用低延迟通路、分离 ASR 线程/预热模型；当前 ASR 模型加载 3.87 s，长期运行应只加载一次。
5. **无连续后台线程**：`VoicePipeline` 是同步喂入 API；`SoundDeviceAudioSource` 需显式 `start()` 才打开回调流。未做真实采集线程与管线并发的压力测试。
6. **逐块重采样**：非 16 kHz 输入按块 `resample`，块边界可能有轻微伪影；建议上游直接提供 16 kHz 或后续改有状态重采样。
7. **TTS/播报未计入延迟**：基准使用 cache-less phrase bank（`CACHE_MISS`），未播放真实 TTS；`decision_ms` 仅覆盖意图解析/播报缓存检查/停手路径。真实缓存 bank/扬声器延迟仍需端到端测。
8. **`flush()` 重置当前轮、`stop()` 永久停止**：不提供 reset/reopen；如失败/halted 后继续使用需重建 pipeline；`feed` 的 `now_ms` 必须单调不减。
