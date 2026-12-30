# M4L — faster-whisper base 本地识别评测（vs SenseVoiceSmall int8）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `08edd89`
- **范围：** PC 本地语音离线评测；**未访问手机/ADB/游戏/麦克风硬件**；模型/音频/日志不提交；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`。
- **结论先行：** faster-whisper base（CTranslate2 int8、CPU、4 线程、local_files_only、beam=1）**未达到 <500 ms 目标，也明显不如现有 SenseVoiceSmall int8**：152 合成流意图 **108/152（71.05%）** vs SenseVoice **144/152（94.74%）**；stop **18/28（漏 10）** vs **28/28**；ASR p50 **624.5 ms** vs **70.1 ms**；e2e（参考语音结束→决定）p50 **1177.1 ms** vs **610.4 ms**；高风险误派发两者均为 **0**、errors 0。真人样本3 raw 0 dB：SenseVoice 5/5 意图、stop 3/3；faster-whisper 仅 3/5（“可以/許肖/別動/你付助我/定給我”，stop 2/3、角色切换漏识）。**保持 SenseVoiceSmall int8 为默认**；faster-whisper 仅作为可选离线适配器保留，不接入默认路径、不放松门禁、不启用归一化。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 可选适配器 | `src/qiuqiu/speech/faster_whisper_engine.py`：`FasterWhisperEngine` / `FasterWhisperConfig` / `verify_faster_whisper_files`，实现 `recognize_samples`/`recognize_file` → `ASRResult`；lazy load、CPU only、int8、`local_files_only=True` 强制、hash 校验、缺模型/空音频/异常 fail-closed |
| 依赖 | `requirements-whisper.txt`（faster-whisper 1.2.1、ctranslate2 4.9.5、huggingface-hub 2.8.0、tokenizers 0.23.3、onnxruntime 1.32.0）；仅安装到 ignored 本地 `.venv`，默认语音路径不依赖它们 |
| 模型 | `Systran/faster-whisper-base` 下载到 ignored `artifacts/voice_models/faster-whisper-base`（不提交）；文件大小/SHA-256 已固定到适配器与结果 JSON |
| 基准 | `tools/voice_bench/run_faster_whisper_bench.py` → `tools/voice_bench/results/faster_whisper_bench.json`（脱敏，入库） |
| 测试 | `tests/speech/test_faster_whisper_engine.py` **13 项**（fake 模块/工厂 + 真实模型条件 smoke） |
| 默认路径 | **未改动**：SenseVoiceSmall int8 (`LocalASREngine`) 仍为默认；`IntentParser`/`VoiceRuntime`/stop/高风险门禁未改 |
| 验证 | 全量 `pytest` **1266 passed**（基线 1253 + 13）；全仓 `ruff check .` **All checks passed**；compileall 0 |

## 2. 安装、模型来源与 hash

- 安装命令（本地 ignored `.venv`）：

  ```powershell
  .\.venv\Scripts\python.exe -m pip install -r requirements-whisper.txt
  ```

- 实测版本：**faster-whisper 1.2.1**、**ctranslate2 4.9.5**、huggingface-hub 2.8.0、tokenizers 0.23.3、onnxruntime 1.32.0、av 19.1.0（已有）；CPU，CUDA 设备数 0。
- 模型来源：`https://huggingface.co/Systran/faster-whisper-base`，通过 `huggingface_hub.snapshot_download` 下载到 ignored `artifacts/voice_models/faster-whisper-base`。**模型文件未入库**。
- 模型文件（适配器 `PINNED_SHA256` 与之对应；`verify_hash=True` 时校验，不匹配/缺失即 `ASRError`）：

| 文件 | 大小（bytes） | SHA-256 |
|---|---|---|
| `config.json` | 2,309 | `56a6d8110d311f19c8f0471e562832c7527f146b567275bfca59fcf7c184da9a` |
| `model.bin` | 145,217,532 | `d01c3014881c9c6f3133c182f3d2887eb6ca1c789a7538c5c007196857a0a6a9` |
| `tokenizer.json` | 2,203,239 | `fb7b63191e9bb045082c79fd742a3106a12c99513ab30df4a0d47fa6cb6fd0ab` |
| `vocabulary.txt` | 459,861 | `34ce3fe1c5041027b3f8d42912270993f986dbc4bb34cf27f951e34a1e453913` |

- 加载耗时（一次）：faster-whisper 墙钟 **645.2 ms**（verify 160.1 ms + CTranslate2 model 构造 485.1 ms）；SenseVoiceSmall 墙钟 1417.3 ms（engine 构造 1208.5 ms）。

## 3. 可选适配器 API 与行为

```python
from qiuqiu.speech.faster_whisper_engine import (
    FasterWhisperConfig, FasterWhisperEngine,
)

engine = FasterWhisperEngine(FasterWhisperConfig(
    model_dir=...,                # 本地 ignored 目录；不下载
    device="cpu",                 # 仅 CPU；其他值构造时 ValueError
    compute_type="int8",          # int8/int8_float32/int8_float16/float32/float16/default
    num_threads=4,
    language="zh",
    local_files_only=True,        # 必须 True；False 直接 ValueError（运行时无网络）
    verify_hash=True,             # 校验 PINNED_SHA256
    beam_size=1, best_of=1, temperature=0.0,
    condition_on_previous_text=False,
    without_timestamps=True,
    vad_filter=False,             # 外部 Silero VAD 已分段，Whisper 内置 VAD 关闭
))
engine.load()                     # lazy；也可由首次 recognize_* 触发
result = engine.recognize_samples(samples, 16000)   # -> ASRResult
result = engine.recognize_file("local.wav")         # -> ASRResult
engine.close()                    # 清空模型，下次调用重新 lazy load
engine.model_info                 # 脱敏模型/配置/文件 hash/加载耗时
```

- `recognize_samples`：仅接受非空一维浮点采样；非 16 kHz 时用既有 `resample` 重采样；组装 `ASRResult(text, raw_text, latency_ms, wall_ms, audio_duration_s, rtf, sample_rate=16000, model="faster-whisper-base-int8")`。`latency_ms` 覆盖 `transcribe(...)` 生成器完整遍历（实际解码），`wall_ms` 含前置处理。
- 解码参数：`language="zh"`、`task="transcribe"`、`beam_size/best_of`（默认 1）、`temperature=0.0`、`condition_on_previous_text=False`、`without_timestamps=True`、`vad_filter=False`、`initial_prompt=None`。**不使用领域口令 prompt**，未对文本做口令表偏向或改写。
- `use_itn` 配置仅为接口兼容保留；faster-whisper 没有独立 ITN 开关，本适配器只做 `clean_asr_text`（去标签/压空白），**不改写转写内容**。
- 安全/失败：缺模型文件 → `ASRError("missing faster-whisper model file: ...")`；hash 不符 → `ASRError("... hash mismatch ...")`；空音频 → `ASRError("cannot recognize empty audio")`；转写异常 → `ASRError("faster-whisper recognition failed: ...")`；`local_files_only=False`/非 CPU/非法参数构造时拒绝；默认工厂显式给 `WhisperModel(..., local_files_only=True, device="cpu", compute_type="int8", cpu_threads=n)`。
- **默认 SenseVoice 路径完全未改**（`asr_engine.py` 未改）；`FasterWhisperEngine` 仅作为独立可选 Recognizer，需显式构造才会使用。

## 4. 基准方法（可复现）

命令：

```powershell
.\.venv\Scripts\python.exe tools\voice_bench\run_faster_whisper_bench.py `
  --human-wav <ignored mic_human_test3.wav 路径>
```

- **合成 152 流**：直接复用 M4D 的生成夹具与 `_run_config` harness：38 个 SAPI 口令 × 4 条件（quiet / white_low / white_mid / short_gap，同种子）＝152 流；20 ms 块（320 samples）；真实 `StreamingSileroVAD`（threshold 0.3 / min_silence 0.25 / min_speech 0.15 / max_speech 8.0 / window 512 / 16 kHz / CPU）；160 ms 段前后 padding；短文本 stop 二次复核；`IntentParser(enable_pinyin=True, repeat_folding=True, stop_fragment_protection=True)`；cache-less phrase bank（公告 fail-closed）+ 记录型 sink；同一 `VoiceRuntime` stop/高风险门禁；两引擎使用同一 harness/参数。
- **SenseVoice 配置**：`LocalASREngine`，SenseVoiceSmall int8 2024-07-17，`model.int8.onnx` 239,233,841 bytes / `c71f0ce0…`、`tokens.txt` 315,894 bytes / `f449eb28…`；provider cpu、num_threads 4、language zh、use_itn True、verify_hash True。
- **faster-whisper 配置（主）**：`FasterWhisperEngine`，`Systran/faster-whisper-base`，CTranslate2 **int8**、CPU、cpu_threads 4、language zh、beam_size 1、best_of 1、temperature 0.0、condition_on_previous_text False、without_timestamps True、vad_filter False、local_files_only True、verify_hash True。
- **真人样本**：ignored `mic_human_test3.wav`（18.0 s、44.1k mono PCM16、SHA-256 `ba3e7f87…15ac1a0`，只读、不入库），经真实 VAD/ASR/VoiceRuntime（`analyze_capture`，160 ms padding、stop 复核、同 parser）分别跑 `raw_0db` 与 `auto_gated_max60db`（噪声门 −114.27 dBFS / 25.33% + 自动增益 +9.82 dB、削波 3e-06，**仅分析条件、默认运行时不启用**）。
- 计时口径：`asr_ms` 为每段 ASR 调用耗时；`e2e_from_ref_end_ms` 为参考语音结束→VAD ready→ASR→decision；`e2e_latency_ms` 为 VAD ready→ASR→decision；`vad_lag_ms` 约 250 ms（VAD 尾静音等待）。目标阈值 **500 ms** 分别按 ASR-only 与 e2e 判断。

## 5. 基准结果

### 5.1 合成 152 流（同 M4D 条件/门禁）

| 指标 | SenseVoiceSmall int8 | faster-whisper base int8（beam 1） |
|---|---|---|
| 意图命中 | **144/152（94.74%）** | **108/152（71.05%）** |
| 分条件命中（quiet/white_low/white_mid/short_gap） | 37 / 36 / 34 / 37 | 33 / 29 / 18 / 28 |
| stop 检出 / 期望 | **28/28** | **18/28**（漏 10） |
| 误停 | 0 | 0 |
| 高风险 feed/merge（40 条）确认门禁 | 38 条确认门禁 + 2 条未识别 fail-closed | 28 条确认门禁 + 12 条未识别 fail-closed |
| 高风险误派发 | **0** | **0** |
| 派发总数（非角色切换） | 10（0）— 均为 switch_role_commander/support | 1（0）— switch_role_support |
| errors | 0 | 0 |
| ASR p50 / p95 | **70.05 / 108.44 ms** | **624.53 / 1141.27 ms** |
| ASR mean / min / max | 73.65 / 40.17 / 138.17 ms | 700.85 / 454.24 / 1268.97 ms |
| e2e（参考结束→决定）p50 / p95 | **610.36 / 802.75 ms** | **1177.08 / 1699.26 ms** |
| e2e（VAD ready→决定）p50 / p95 | 320.20 / 358.61 ms | 873.83 / 1391.44 ms |
| VAD lag p50 | 250.0 ms | 250.0 ms |
| decision p50 | 0.09 ms | 0.12 ms |
| 152 流墙钟 | 13.57 s | 108.99 s |
| 模型加载墙钟 | 1417.3 ms | 645.2 ms |

### 5.2 <500 ms 目标判定

| 判定项（阈值 500 ms） | SenseVoice | faster-whisper base int8 |
|---|---|---|
| ASR-only p50 < 500 ms | **是**（70.05） | **否**（624.53） |
| ASR-only p95 < 500 ms | **是**（108.44） | **否**（1141.27） |
| e2e（参考结束→决定）p50 < 500 ms | **否**（610.36） | **否**（1177.08） |
| e2e（参考结束→决定）p95 < 500 ms | **否**（802.75） | **否**（1699.26） |

**结论：faster-whisper base int8 在本次 CPU 环境下无论 ASR-only 还是端到端均未达到 <500 ms 目标**（ASR p50 比目标高约 125 ms，e2e p50 高约 677 ms）；SenseVoice 达 ASR-only <500 ms，但端到端因 VAD 尾静音等待等仍不达 <500 ms。

### 5.3 真人 `mic_human_test3.wav`（raw 0 dB / auto 门控+自动增益）

**raw_0db（默认增益，无门控/增益）：**

| 引擎 | VAD 段 | ASR 文本（按段） | action / intent / executable | stop | 序列命中 | 派发 / 高风险 | e2e p50 / p95 |
|---|---|---|---|---|---|---|---|
| SenseVoice | 5 | `平。` `取消。` `别动。` `你辅助我。` `定给我。` | stop/stop/stop / dispatch(switch_role_support) / clarification(feed_all_to_player,False) | **3/3** | **5/5** | dispatch 1 / 高风险派发 0 | 343.14 / 451.13 ms |
| faster-whisper | 5 | `可以` `許肖` `別動` `你付助我` `定給我` | ignored / stop / stop / ignored / clarification(feed_all,False) | **2/3**（首句漏） | **3/5** | dispatch 0 / 高风险派发 0 | 1000.44 / 1550.98 ms |

- faster-whisper 的 `許肖` 通过既有 pinyin_fuzzy 触发 stop、`別動`（繁体）通过 pinyin 触发 stop、`定給我` 通过 pinyin 得到 feed_all_to_player 确认门禁（不可执行）；`可以`（原“停”）与 `你付助我`（原“你辅助我”）无法匹配 → 漏 stop 1 与角色切换；**未放松任何门禁**，高风险仍不可执行。

**auto_gated_max60db（噪声门 + 自动增益 +9.82 dB；仅分析条件）：**

| 引擎 | VAD 段 | ASR 文本（按段） | action | stop | 序列命中 | 派发 / 高风险 | e2e p50 / p95 |
|---|---|---|---|---|---|---|---|
| SenseVoice | 5 | `停。` `取消。` `别动。` `你辅助我。` `定给我。` | stop×3 / dispatch(switch_role_support) / clarification(feed_all,False) | **3/3** | **5/5** | dispatch 1 / 高风险派发 0 | 334.99 / 377.64 ms |
| faster-whisper | 5 | `行` `許肖` `別動` `你付助我` `定給我` | stop / stop / stop / ignored / clarification(feed_all,False) | **3/3**（首句“行”经既有单字 stop 片段保护触发） | **4/5**（角色切换漏） | dispatch 0 / 高风险派发 0 | 983.43 / 996.11 ms |

- 两个引擎在 auto 条件的 `feed_all_to_player` 都是 clarification、`executable=False`；faster-whisper 仍漏角色切换。

**beam 大小敏感性（仅真人样本，faster-whisper）：** beam_size=5/best_of=5 结果未改善——raw ASR `第1` `許肖` `別動` `你扶住我` `定給我`（stop 2/3、序列 3/5），auto ASR `行?` `许肖` `別動` `你扶住我` `定給我`（stop 3/3、序列 4/5），角色切换仍漏；e2e p50 约 988 ms。说明问题不只是 beam=1 贪心，base 模型对短中文口令的识别能力有限（输出繁体/近音/空串）。

## 6. 结论与建议

1. **保持 SenseVoiceSmall int8 为默认识别引擎**：合成 152 流准确率/stop/意图大幅领先（144 vs 108；28/28 vs 18/28），ASR-only p50 70 ms vs 625 ms，总墙钟 13.6 s vs 109 s；真人 sample3 raw 5/5 vs 3/5。
2. **faster-whisper base int8 本次不推荐作为默认或回退引擎**：未达 <500 ms（ASR-only/e2e 均未达），且漏 stop 10/28、角色切换漏识；仅保留可选适配器用于后续离线实验（如更大模型、中文 prompt、简繁/同音规范化、解码调参），**不接入运行时默认路径、不放松门禁、不启用软件归一化**。
3. 延迟层面：两引擎的 e2e 都受 VAD 尾静音/分段等待（~250 ms）影响；SenseVoice ASR-only 已达 <500 ms，端到端目标仍未达。如果后续追求端到端 <500 ms，需要另卡评估 VAD 尾静音策略/更小模型/流式 ASR，而不能靠放松 stop/高风险门禁换取。
4. E6 状态不变：已有一个安静环境默认增益真人正向样本（M4K）；噪声/距离/多轮/误停/误唤醒等 E6 全量仍未完成；本次 M4L 未新增 E6 通过证据，未访问麦克风/手机/游戏。

## 7. 测试与验证

- `tests/speech/test_faster_whisper_engine.py` **13 项**：
  - lazy load：首次 `recognize_samples` 才调用工厂；工厂参数为 CPU/int8/4 线程/`local_files_only=True`；`transcribe` 收到 language=zh、task=transcribe、beam/best_of=1、temperature=0、condition_on_previous_text=False、without_timestamps=True、vad_filter=False、initial_prompt=None；
  - 文本拼接/清理、空段返回空文本、ASRResult 字段（model=`faster-whisper-base-int8`、sample_rate、audio_duration_s、latency/wall）；
  - 32k→16k 重采样且时长保持；空音频 `ASRError`；transcribe 异常包装为 `ASRError`；
  - 缺失模型文件 fail-closed 且不调用工厂；hash 校验匹配/不匹配（默认 pinned 对 dummy 文件拒绝）；预验证 report 跳过 hash 但模型路径/文件存在性由验证流程保证；
  - 配置校验（local_files_only=False、device≠cpu、非法 compute_type、线程/beam/best_of/负或 NaN temperature、model_dir None/空、language 类型、非 config 对象）；
  - 默认 `_default_model_factory`（fake `faster_whisper` 模块）确认传入 `local_files_only=True`；未安装 faster-whisper 的明确 `ASRError`；
  - `recognize_file` 解码临时 WAV、缺失文件 `AudioIOError`；`close()` 后重新 lazy load；真实模型条件 smoke（模型缺失自动 skip；本机通过）。
- 全量 `pytest`：**1266 passed**（快进基线 1253 + 13 新增）；`ruff check .`：**All checks passed**；`compileall` 退出码 0。
- 结果 JSON：`tools/voice_bench/results/faster_whisper_bench.json`（约 77 KB，脱敏：无绝对路径/用户名/原始采样；模型仅 filename/size/sha256；已做扫描确认）。
- 未提交任何 WAV/模型/日志；模型文件与 `.venv` 依赖均在 ignored 本地目录。

## 8. 限制与下一步

1. **单次本机 CPU 运行**（Windows 11，16 逻辑 CPU，4 线程），无 GPU；延迟会随机器负载变化；未做多轮统计。
2. 合成基准为 SAPI TTS + 白噪声/静音夹具（非真实游戏噪声/人声）；真人样本仅一个 18 s 安静环境正向样本（M4K），不代表噪声/距离/口音/多轮验收。
3. faster-whisper base 无独立 ITN；输出繁体/近音/空串现象明显；未引入领域 prompt，未修改文本规范化或门禁以求分数。
4. 可选适配器未接入 `VoiceRuntime` 默认构造/服务接线；需显式构造 `FasterWhisperEngine` 才会使用；默认仍为 SenseVoiceSmall int8。
5. 本次未启用任何运行时增益/归一化/限幅；自动门控条件仅分析。若后续要尝试更强 Whisper 模型或提示/解码优化，应另立任务并用同一 152 流 + 真人样本基准验证，同时保持 stop/高风险门禁不放松。
6. 下一步：若继续探索本地小模型，候选方向包括更大的 Whisper 模型（速度风险）、中文领域 prompt + 简繁/同音后处理、或流式/更小模型降低 e2e；当前建议维持 SenseVoice 默认并优先完善噪声/距离/误停等 E6 门禁。

## 9. 产物

- `src/qiuqiu/speech/faster_whisper_engine.py`（新增可选适配器；默认路径未改）
- `tests/speech/test_faster_whisper_engine.py`（新增 13 项）
- `requirements-whisper.txt`（新增独立依赖清单）
- `tools/voice_bench/run_faster_whisper_bench.py`（新增基准脚本）
- `tools/voice_bench/results/faster_whisper_bench.json`（新增、脱敏、入库）
- `docs/workstreams/m4l-faster-whisper-eval.md`（本文件）
