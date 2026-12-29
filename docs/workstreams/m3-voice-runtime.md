# M3B — 语音运行时接线、停止取消与 VAD/噪声探针

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `52391d6`（M2 `v0.2.0-m2` 后快进）
- **范围：** PC 端本地语音运行时与 VAD/噪声探针；**未访问手机/ADB/游戏，未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **测量性质：** 语音夹具均为**合成 TTS 回环**；本机麦克风仅做过一次不入库短探针，**未验证真实麦克风**。

## 1. 运行时架构与文件

```text
text / audio(samples|file)
        │ (可选注入 LocalASREngine / fake ASR)
        ▼
  IntentParser.parse(text, techniques, game_version, mode)
        │
        ├── stop ──────────────► clear queue → sink.stop_all() → tts_bank.stop(player)
        │                         (never dispatch / never announce)
        ├── executable MATCHED ─► CommandEnvelope → sink.dispatch(envelope)
        ├── CLARIFICATION ──────► text_response + cached clarification phrase
        ├── MATCHED non-exec ───► text_response + cached info phrase (research/planned)
        └── IGNORED ────────────► optional cached unknown phrase only
```

| 路径 | 说明 |
|---|---|
| `src/qiuqiu/runtime/voice_loop.py` | 新增 `VoiceRuntime`、`CommandSink`/`PhraseBank` 协议、`VoiceAnnouncements`、结果/状态模型 |
| `src/qiuqiu/speech/vad.py` | 新增 `SileroVAD`（sherpa-onnx）与 `EnergyVAD` 回退、段/尾延迟计时、模型 hash 校验 |
| `tools/voice_bench/run_vad_bench.py` | 合成噪声/静音/短间隔 VAD 基准，可选 `--mic-probe` |
| `tools/voice_bench/results/vad_bench.json` | 脱敏 VAD 测量结果（不含音频/本机绝对路径） |
| `tests/runtime/test_voice_loop.py` | 17 项运行时测试（fake sink/bank/player/ASR + 真实 `CachedPhraseBank`） |
| `tests/speech/test_voice_vad.py` | 11 项 VAD 测试（能量边界 + Silero mock + 本地模型条件集成测试） |
| `requirements-voice.txt` | 增补可选 `sounddevice>=0.5`（仅 mic 探针） |

### 1.1 API

- **`CommandSink` 协议**：`dispatch(envelope: CommandEnvelope) -> None`、`stop_all() -> None`（实现必须幂等释放输入）。
- **`PhraseBank` 协议**：`get(phrase) -> Path | None`、`play_phrase(phrase, player=None)`、`stop(player=None)`；`CachedPhraseBank` 直接满足。
- **`VoiceAnnouncements`**（dataclass）：`clarification="请确认口令"`、`not_executable="当前只识别不执行"`、`unknown=None`、`praise=("干得漂亮","配合得好","好球")`；空字符串/空元组禁用对应播报。
- **`VoiceRuntime(...)`** 关键字参数：
  `tts_bank`、`sink` 必填；可选 `parser`、`player`、`asr`、`techniques`、`game_version`、`mode`、`announcements`、`cooldown_ms=2000`、`min_interval_ms=250`、`max_queue=8`、`command_deadline_ms=1500`、`source=CommandSource.VOICE`。
- **入口**：
  - `handle_transcript(text, now_ms) -> VoiceRuntimeResult`
  - `handle_audio(samples, sample_rate, now_ms)` / `handle_audio_file(path, now_ms)`（需要注入 ASR；未注入时抛 `VoiceRuntimeError`；测试用 fake ASR）
  - `announce(phrase, now_ms, flush=True)`、`enqueue_announcement(phrase, now_ms)`、`announce_praise(now_ms, phrase=None)`、`flush_announcements(now_ms, max_items=None)`
  - 只读属性：`pending_announcements`、`pending_count`、`stop_count`、`last_stop_ms`
- **`VoiceAction`**：`STOP` / `DISPATCH` / `CLARIFICATION` / `INFO` / `IGNORED` / `ERROR`。
- **`AnnouncementStatus`**：`PLAYED` / `QUEUED` / `CACHE_MISS` / `COOLDOWN` / `THROTTLED` / `DUPLICATE_QUEUED` / `QUEUE_FULL` / `CLOCK_REGRESSION` / `PLAYBACK_ERROR` / `EMPTY` / `NO_PHRASE`。

### 1.2 停止时序（`stop` 最高优先级）

1. 记录并清空 `VoiceRuntime` 待播报队列（`queue_cleared`），重置冷却/限流状态；**stop 本句绝不产生确认/夸奖播报或 envelope**。
2. 调用 `sink.stop_all()`；若抛异常，记录 `errors`，**仍继续**下一步。
3. 调用 `tts_bank.stop(player)`；若抛异常，记录 `errors`，仍返回 `STOP` 结果。
4. 增加 `stop_count`、更新 `last_stop_ms`，返回 `VoiceRuntimeResult(action=STOP, sink_stopped=..., tts_stopped=..., queue_cleared=...)`。
5. 可从任意状态抢占：已排队多条播报、刚 dispatch 过角色切换、重复呼叫 `停/取消/别动` 都会再次触发 stop 清理；清理后 `flush_announcements` 不会播放旧队列。

### 1.3 派发与安全门禁

- 仅当 `decision.is_stop` 为假、`decision.status is MATCHED`、`decision.executable is True` 且 `intent_id` 非空时构造 `CommandEnvelope` 并调用 `sink.dispatch(envelope)`；`dispatch` 抛异常时记录 `ERROR` 并调用 `sink.stop_all()` 兜底，不让异常逃出热路径。
- **澄清/歧义/研究态/非可执行**：`CLARIFICATION` 只输出 `decision.response_text`/`confirmation_prompt`（结果 `text_response`）并尝试播放缓存澄清句；`MATCHED` 但 `executable=False`（如 `中吐` 当前 `technique_not_verified`）返回 `INFO`，只播放缓存“当前只识别不执行”句；`IGNORED`（未知/空/低置信）不派发，默认不播报（可配置 `unknown` 缓存句）。**这些路径从不调用 `sink.dispatch` 或 `sink.stop_all`**。
- **当前真实知识**：无 `tested` 技巧，研究态技巧全部 `executable=False`；真实目录下只有精确显式角色切换（`你辅助/你指挥` 等，`role_switch`）产生 `executable=True` envelope，不会触发任何游戏宏。测试用 fake verified `center_spit` 技巧夹具验证未来已验证 intent 的派发路径；其拼音同音 `中图` 仍需确认、不派发。
- **缓存 fail-closed**：播报前先查 `tts_bank.get(phrase)`；未命中直接返回 `CACHE_MISS`，不入队、不调用 `play_phrase`、不合成、不联网、不调用 LLM。
- **冷却/去重**：每短语冷却 `cooldown_ms=2000`、全局最小间隔 `min_interval_ms=250`、队列内重复 `DUPLICATE_QUEUED`、队列上限 `max_queue=8`（`QUEUE_FULL`）、时钟倒退 `CLOCK_REGRESSION`；`flush_announcements` 默认每项 FIFO 播放，不满足节奏则丢弃并返回原因（fail-closed）。`announce_praise` 轮换夸奖短语。
- **线程模型**：单线程同步调用；真实麦克风采集线程尚未接入，调用方需串行化 `handle_*`/`flush_*`。stop 同步执行，不被队列或 TTS 阻塞。

## 2. VAD 适配与实测

### 2.1 模型与配置

| 项 | 值 |
|---|---|
| 模型 | Silero VAD ONNX（sherpa-onnx `VoiceActivityDetector`，CPU，1 线程） |
| 来源 | `https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx` |
| 大小 / SHA-256 | 643,854 B / `9e2449e1087496d8d4caba907f23e0bd3f78d91fa552479bb9c23ac09cbb1fd6` |
| 加载耗时 | 134.7 ms（hash 校验 1.9 ms + 构造 132.8 ms） |
| Silero 配置 | `threshold=0.3`、`min_speech=0.15s`、`min_silence=0.25s`、`max_speech=8.0s`、`window=512`、16 kHz |
| 能量回退配置 | 20 ms 帧、`threshold=-42 dBFS`、`min_speech=120 ms`、`min_silence=250 ms` |
| 参考真值 | 每条 TTS 夹具用 20 ms 能量裁剪（-45 dBFS）得到“有效语音区间”；覆盖≥90% 记为包含口令 |

> 选择 `threshold=0.3`/`min_speech=0.15s` 的原因：SAPI 合成短语电平很轻（“停/撤/退”等仅约 −41 dBFS），默认 0.5/0.25s 会漏检 4/38；该配置在 38 条上全部检出。代价是噪声下尾延迟变长，且极短轻声口令仍可能只覆盖部分区间。

### 2.2 合成回环 VAD/噪声表（38 条 SAPI 口令 × 4 条件）

条件：`quiet` = 0.4 s 前静音 + 0.8 s 后静音；`white_low` = 叠加 SNR 20 dB 白噪声；`white_mid` = SNR 10 dB；`short_gap` = 有效口令重复两次、中间 0.12 s 静音（< `min_silence=0.25s`），前后 0.3/0.6 s 静音。

| 后端 | 条件 | 检出 | 覆盖≥90%（包含口令） | 平均覆盖 | 尾判定延迟 mean / p50 / p95 (ms) | RTF 均值 |
|---|---|---:|---:|---:|---|---:|
| Silero | quiet | 38/38 | 34/38（89.5%） | 0.966 | 406.0 / 336.0 / 632.0 | 0.0120 |
| Silero | white_low (20 dB) | 38/38 | 31/38（81.6%） | 0.941 | 609.3 / 620.0 / 696.0 | 0.0124 |
| Silero | white_mid (10 dB) | 38/38 | 31/38（81.6%） | 0.922 | 646.5 / 644.0 / 770.0 | 0.0123 |
| Silero | short_gap (0.12 s) | 38/38 | 36/38（94.7%） | 0.992 | 455.4 / 452.0 / 508.0 | 0.0132 |
| 能量回退 | quiet | 38/38 | 36/38（94.7%） | 0.982 | 256.1 / 260.0 / 260.0 | 0.0002 |
| 能量回退 | white_low | 38/38 | 37/38（97.4%） | 0.994 | 661.6 / 260.0 / 1615.0 | 0.0002 |
| 能量回退 | white_mid | 38/38 | 38/38（100%） | 1.000 | 1563.6 / 1597.5 / 1615.8 | 0.0002 |
| 能量回退 | short_gap | 38/38 | 38/38（100%） | 0.991 | 255.3 / 260.0 / 260.0 | 0.0001 |

说明：

- **尾判定延迟** = VAD 段可用时刻（`ready_at_ms`，即 streaming 中该段被产出/`flush` 的样本时刻）− 参考有效语音结束时刻；包含 `min_silence=250ms` 等待窗口与窗口/上下文延迟。它是离线逐窗模拟的 streaming 时刻，不是真实麦克风端到端延迟。
- Silero 在轻声/极短口令上覆盖不足（quiet 4 条、white_low/mid 各 7 条、short_gap 2 条，全部在 0.46–0.873 覆盖区间）：如 `停` 0.771、`撤` 0.700、`跑` 0.756、`退` 0.675（quiet）；噪声下 `收手` 0.868、`先走` 0.873；`short_gap` 仅 `跑` 0.903 / `退` 0.804 未达 0.9。它们均被检出（38/38），但段首/段尾会截掉部分很轻的有效语音。
- 能量回退在 `white_mid` 下尾延迟 ~1.6 s（噪声持续高于阈值，直到片尾才结束判定），说明固定阈值缺少自适应噪声底；只适合作为无 Silero 模型时的保守回退。

### 2.3 纯静音/纯噪声误报

| 后端 | 静音 2s | 白噪声 −40 dBFS（2×2s） | 白噪声 −25 dBFS（2×2s） |
|---|---:|---:|---:|
| Silero | 0/1 段 | 0/2 段 | 0/2 段 |
| 能量回退 | 0/1 段 | **2/2 误报** | **2/2 误报** |

Silero 在本组静音/稳态白噪声上 **0/5 误报**；该集合很小，未覆盖人声串扰、音乐、电视、脉冲噪声，不能外推为完整鲁棒性结论。

### 2.4 真实麦克风探针（可选，仅本地、不落盘）

- 本机存在麦克风端点，`sounddevice` 打开默认输入设备成功（`available=true`、`capture_ok=true`，4.0 s，仅内存数组，**未写任何音频文件**）。
- 合成口令经默认输出播放同时录音：`capture_rms_dbfs=-73.14`、`capture_peak=0.00443`，基线 `-74.23 dBFS`，播放窗口最高 `-64.17 dBFS`（+10.06 dB 变化），但绝对电平极低、Silero VAD 段数 0，`acoustic_loopback_captured=false`、`real_microphone_verified=false`。
- **结论：未验证真实麦克风。** 所有 ASR/VAD 数据仍来自合成回环；真实麦克风/噪声/距离/口音验收未完成。

## 3. 测试与验证

- 新增运行时测试 17 项：stop 抢占并清空队列/同时调用 sink 与 bank、sink 或 bank 抛异常仍双路清理、dispatch 后 stop、澄清/歧义/研究态不派发、未知/低置信不派发、缓存 miss 不触发 play/网络、冷却/限流/队列去重/容量、fake ASR 样本与文件入口、verified 技巧 fixture 派发 `CommandEnvelope`、拼音角色切换需确认、dispatch 异常兜底 `stop_all`、参数校验。
- 新增 VAD 测试 11 项：能量 VAD 边界/短间隔合并/短脉冲过滤/静音与高噪声局限/重采样，Silero mock 窗口对齐与 padding/flush/`ready_at`/`decision_lag`、模型缺失/哈希不匹配/工厂失败包装、配置校验、本地模型条件集成测试。
- 全量 `pytest`：**305 passed**（既有 277 + 新增 28）。
- `ruff check src/qiuqiu/speech src/qiuqiu/runtime/voice_loop.py tests/speech tests/runtime tools/voice_bench`：**All checks passed**。
- `tools/voice_bench/results/vad_bench.json` 已扫描：无本机绝对路径/用户名/音频数据；模型/缓存/麦克风录音均在 ignored 目录或未落盘。

复现：

```powershell
uv pip install --python .venv/Scripts/python.exe -r requirements-voice.txt
New-Item -ItemType Directory -Force artifacts/voice_models | Out-Null
curl.exe -L -o artifacts/voice_models/silero_vad.onnx `
  "https://github.com/k2-fsa/sherpa-onnx/releases/download/asr-models/silero_vad.onnx"
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe tools\voice_bench\run_vad_bench.py --backend both --mic-probe
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check .
```

## 4. 限制与风险

1. **合成回环限制**：VAD/噪声表全部来自 SAPI 合成夹具与内存白噪声，不是实际房间噪声/距离/口音/多人串扰；真实麦克风未验证（探针电平仅 −64 dBFS 且 0 段）。
2. **轻声短口令覆盖不足**：Silero 能检出 38/38，但 quiet 仅 34/38、10 dB 噪声仅 31/38 达到 90% 覆盖；后续可评估输入增益/AGC、阈值自适应、对相邻段合并或把段首/段尾余量交给 ASR，不能把“检出”写成“完整包含口令”。
3. **尾延迟**：当前 `min_silence=0.25s` 使安静下尾判定 p50≈336 ms、噪声下≈620–644 ms；若真实链路对 `stop` 延迟敏感，应缩短 `min_silence` 并重新测误唤醒/截断，或对停止词走更激进的低延迟路径。
4. **能量回退局限**：固定阈值对稳态白噪声 100% 误报，中噪声尾延迟 ~1.6s；仅作为 Silero 不可用时的保守回退，并须显式标注。
5. **运行时边界**：`VoiceRuntime` 为同步单线程；尚未接入流式麦克风采集/VAD/ASR 线程、真实 `WinsoundPlayer` 出声验收与 UI 确认流。当前真实知识下仅精确角色切换可派发（本地行为，不是游戏宏）；游戏输入未接、禁止调用。
6. **播报队列**：即时播报每次只泵 1 条（内部 `max_items=1`）；手动 `flush_announcements` 默认按 FIFO 处理整个队列，但长时间未泵的条目录入节流检查失败时会丢弃（fail-closed）；尚无播放完成回调/续播调度。

## 5. 下一步

1. 接入流式麦克风采集（sounddevice/PortAudio）→ 环形缓冲 → Silero VAD 流式 `accept_waveform` → 段入 ASR → `VoiceRuntime`，测真实麦克风安静/噪声/距离下的端到端延迟、漏停率、误停率与回声回环。
2. 评估输入增益/AGC、VAD 阈值/最短静音自适应与停止词专用低延迟路径。
3. 将 `VoiceRuntime` 的 `clarification` 确认流程与 `CommandSink` 接到真实仲裁器/本地角色会话；`stop` 保持最高优先级并同步清空 TTS 队列。
4. 真实扬声器播放验收、播报完成调度与冷却策略细调。
