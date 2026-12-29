# M2C — PC 端本地中文 ASR / TTS 缓存探针

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **日期：** 2026-12-30
- **范围：** 仅 PC 端本地 ASR 与 TTS 缓存探针与实测；未访问手机/ADB，未向游戏输入，未改共享文件或主工作区。
- **测量性质：** **合成语音回环**（Windows SAPI / edge-tts 生成的离线音频），**不等同真实麦克风、噪声、距离或口音环境**。

## 1. 环境与模型

| 项 | 值 |
|---|---|
| CPU / iGPU | Intel Core i5-13500H（12 核 / 16 线程），Intel Iris Xe Graphics（2 GB） |
| OS | Windows 11 `10.0.26100`，x86_64 |
| Python 环境 | `.venv` 内 Python 3.12.16（uv 0.14.0 创建；未改共享 `pyproject.toml`） |
| 推理依赖 | `sherpa-onnx 1.13.8`（`provider=cpu`，`num_threads=4`）、`numpy 2.6.0`、`soundfile 0.14.0` |
| 其他依赖 | `PyYAML 6.0.5`、`edge-tts 7.4.3`（仅用于生成测试/缓存音库）、`pytest 9.2.0` |
| 模型 | sherpa-onnx SenseVoiceSmall int8（zh/en/ja/ko/yue，2024-07-17 导出） |
| 模型来源 | Hugging Face `csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17`（经 `hf-mirror.com` 下载，2026-12-30） |

| 模型文件 | 大小（bytes） | SHA-256（实测，与 HF LFS 记录一致） |
|---|---:|---|
| `model.int8.onnx` | 239,233,841 | `c71f0ce00bec95b07744e116345e33d8cbbe08cef896382cf907bf4b51a2cd51` |
| `tokens.txt` | 315,894 | `f449eb28dc567533d7fa59be34e2abca8784f771850c78a47fb731a31429a1dc` |

- 模型与音频只放在被 `.gitignore` 忽略的 `artifacts/`、`artifacts/voice_cache/`；未提交任何 ONNX/WAV/MP3/缓存。
- 模型仓库 `LICENSE` 文件仅指向 `modelscope/FunASR#license`，本探针未做额外许可审查；对外分发前由监工复核。
- 本机 sherpa-onnx 使用 CPU provider；Intel Iris Xe iGPU / OpenVINO / DirectML 未启用（见“限制”）。

## 2. 本地中文 ASR 实测（合成语音回环）

测试集来自 `knowledge/commands.zh.yaml` 的 8 个必测意图，覆盖全部别称：

- SAPI（`Microsoft Huihui Desktop`，zh-CN，`rate=0`，16 kHz mono PCM16）：38 条（stop 7、feed_all_to_player 5、merge_to_player 5、follow 4、retreat 5、report_situation 4、switch_role_support 4、switch_role_commander 4）。
- edge-tts（`zh-CN-XiaoxiaoNeural`，`+0%`，转 16 kHz WAV）：每个意图取首/尾别称，共 16 条。
- 识别配置：`language=zh`、`use_itn=True`、`provider=cpu`、`num_threads=4`；每轮 54 条，跑 2 轮（另有 1 次 warmup）。

| 指标 | SAPI 38 条 · 第 1 轮 | SAPI · 第 2 轮 | edge 16 条 · 第 1 轮 | edge · 第 2 轮 | 合计 54 条 · 第 1 轮 | 合计 · 第 2 轮 |
|---|---:|---:|---:|---:|---:|---:|
| 精确匹配率（去标点/空格后） | 65.8% | 65.8% | 81.2% | 81.2% | 70.4% | 70.4% |
| 字符错误率 CER（均值） | 0.147 | 0.147 | 0.094 | 0.094 | 0.131 | 0.131 |
| 解码耗时 p50 / p95（ms） | 54.5 / 67.3 | 52.2 / 61.7 | 59.5 / 65.7 | 60.5 / 64.8 | 55.9 / 66.8 | 54.7 / 63.7 |
| 端到端调用 p50 / p95（ms） | 56.8 / 69.9 | 54.2 / 64.0 | 61.9 / 68.3 | 63.3 / 67.9 | 58.3 / 69.2 | 57.3 / 67.0 |
| RTF（均值，解码/音频时长） | 0.0368 | 0.0353 | 0.0324 | 0.0325 | 0.0355 | 0.0344 |
| 音频时长均值（s） | 1.52 | 1.52 | 1.87 | 1.87 | 1.63 | 1.63 |

加载与内存（进程级近似）：

- 首次加载总耗时 **1363.7 ms**：其中模型文件 SHA-256 校验 208.8 ms、recognizer 构造 1154.9 ms。
- 首次 warmup 解码 58.9 ms（识别结果 `停。`）。
- 峰值工作集（PeakWorkingSetSize）**347.52 MB**（加载前基线 33.65 MB，含 Python/numpy/sherpa-onnx/模型/测试数据）。

### 误识别样本（第 1 轮，去重）

| 来源 | 期望口令 | ASR 输出 | CER | 说明 |
|---|---|---|---:|---|
| SAPI | 全喂我 | 全为我。 | 0.333 | 同音字 |
| SAPI | 都吐给我 | 都图给我。 | 0.250 | 同音字 |
| SAPI | 给我合球 | 给我何求。 | 0.500 | 同音字 |
| SAPI | 合给我 | 和给我。 | 0.333 | 同音字 |
| SAPI | 过来合 | 过来河。 | 0.333 | 同音字 |
| SAPI | 帮我合 | 帮我和。 | 0.333 | 同音字 |
| SAPI | 喂我 | 为我。 | 0.500 | 同音字 |
| SAPI | 撤 | 扯。 | 1.000 | 单字同音/近音 |
| SAPI | 别浪 | 别了。 | 0.500 | 短口令误识 |
| SAPI | 报点 | 爆点。 | 0.500 | 同音字 |
| SAPI | 我指挥 | 或指挥。 | 0.333 | 同音字 |
| SAPI | 你指挥 | 逆指挥。 | 0.333 | 同音字 |
| SAPI | 我辅助 | 或辅助。 | 0.333 | 同音字 |
| edge-tts | 给我合球 | 给我何求。 | 0.500 | 同音字 |
| edge-tts | 喂我 | 为我。 | 0.500 | 同音字 |
| edge-tts | 报点 | 爆点。 | 0.500 | 同音字 |

**结论：** 本地 SenseVoiceSmall int8 在 CPU 上足够快（RTF ≈ 0.035，单条解码约 50–60 ms），但短口令的原始 ASR 精确匹配率只有 65.8%（SAPI）/81.2%（edge）。错误集中在同音字，**不能把 ASR 文本直接映射为执行指令**；需要拼音/别称归一化、领域词偏置（或更大模型）与低置信度确认。`stop` 类口令即使识别成同音字也必须按最高优先级保守处理或要求确认，不得误执行动作。

## 3. TTS 与缓存音库实测

### 3.1 合成延迟

| 方式 | 条数 | 均值 (ms) | p50 (ms) | p95 (ms) | 最小 / 最大 (ms) | 说明 |
|---|---:|---:|---:|---:|---:|---|
| Windows SAPI（每次冷启动 PowerShell + System.Speech） | 38 | 366.0 | 362.2 | 424.2 | 336.5 / 455.4 | 本地，16 kHz mono PCM16，Huihui zh-CN，rate=0 |
| edge-tts（联网生成） | 16 | 706.0 | 653.7 | 886.1 | 606.8 / 1071.6 | 仅用于预生成测试/缓存音库，**不是运行时热路径** |

### 3.2 `CachedPhraseBank`

| 音库 | 条数 | 冷构建总耗时 | manifest 重载 | 全量热 `prepare()` | 冷准备播放 p50 / p95 | 热准备播放 p50 / p95 | 播放调用 p50 / p95 | 播放调用总耗时 p50 / p95 | `stop()` 调用 | 音库大小 |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| SAPI 音库 | 38 | 14,249.0 ms（合成 14,090.3 ms） | 11.33 ms | 0.446 ms（38 hit / 0 miss） | 0.256 / 0.380 ms | 0.022 / 0.037 ms | 0.002 / 0.003 ms | 0.014 / 0.018 ms | 0.0014 ms | 1,862,291 B |
| edge 音库 | 16 | 12,113.8 ms（合成 11,916.5 ms） | 16.58 ms | 0.217 ms（16 hit / 0 miss） | 0.272 / 0.385 ms | 0.024 / 0.036 ms | 0.002 / 0.003 ms | 0.015 / 0.019 ms | 0.0011 ms | 1,143,871 B |

- “冷准备播放”= 首次 `prepare_playback`：manifest 查找 + 完整 WAV 解码进内存；“热准备播放”= 再次调用（内存缓存命中）。
- **Fail-closed 验证：** 未缓存短语调用 `play_phrase` 抛出 `TTSError("phrase not cached ...")`，不触发合成、不调用播放器；热路径用“调用即报错”的 synthesizer 验证 0 次合成。
- **停止验证：** `bank.stop(player)` 调用 `player.stop()`（NullPlayer 计数 +1），供后续运行时在 `停/取消/别动` 时立即打断播报队列。
- **播放说明：** 播放调用用 `NullPlayer` 计时（未触碰音频设备），**未验证真实扬声器出声/声卡延迟**；`WinsoundPlayer` 已实现（`SND_ASYNC | SND_FILENAME | SND_NODEFAULT`，`stop()` 调 `PlaySound(None, 0)`）并用 fake winsound 单测覆盖。
- **运行路径：** 播放准备只做本地字典查找 + WAV 解码 + 播放调用，不调用 LLM、不联网、不合成；合成只发生在 `prepare()` 慢路径。

## 4. 代码、脚本与测试

| 路径 | 内容 |
|---|---|
| `src/qiuqiu/speech/audio_io.py` | WAV/MP3 解码（soundfile）、mono float32、窗函数 sinc 重采样、PCM16 WAV 写出 |
| `src/qiuqiu/speech/asr_engine.py` | `LocalASREngine`（懒加载、SHA-256 校验、SenseVoice 标签清理、`recognize_samples/file`、计时与 RTF） |
| `src/qiuqiu/speech/tts_engine.py` | `synthesize_sapi`、`synthesize_edge_tts`（仅缓存预生成）、`WinsoundPlayer`/`NullPlayer`、`CachedPhraseBank` |
| `tools/voice_bench/common.py` | 口令读取、别名索引、CER、分位数、进程峰值内存、JSON 输出 |
| `tools/voice_bench/generate_audio.py` | 生成 38 条 SAPI + 16 条 edge 测试 WAV 到 ignored `artifacts/` |
| `tools/voice_bench/run_asr_bench.py` | ASR 两轮基准，输出脱敏 `results/asr_bench.json` |
| `tools/voice_bench/run_tts_bench.py` | SAPI/edge 合成与两个缓存音库基准，输出脱敏 `results/tts_bench.json` |
| `tools/voice_bench/run_all.py` | 一键运行 generate → ASR → TTS |
| `tests/speech/test_voice_*.py` | 31 个 mock/临时文件单测（模型与设备均 mock） |
| `requirements-voice.txt` | 语音环境依赖（不改共享 `pyproject.toml`） |
| `tools/voice_bench/results/asr_bench.json` | 小型脱敏实测 JSON（不含本机绝对路径） |
| `tools/voice_bench/results/tts_bench.json` | 小型脱敏实测 JSON（不含本机绝对路径） |

未修改 `src/qiuqiu/speech/__init__.py`、`intents.py`、`STATE.md`、`pyproject.toml` 或主工作区。

## 5. 复现

```powershell
# 1) Python 3.12 环境（uv 可用 pip --user 安装）
uv venv --python 3.12 .venv
uv pip install --python .venv/Scripts/python.exe -r requirements-voice.txt

# 2) 模型（已校验 SHA-256；下载失败时按错误提示重试/换源）
New-Item -ItemType Directory -Force artifacts/voice_models/sensevoice-small-int8-2024-07-17 | Out-Null
curl.exe -L -o artifacts/voice_models/sensevoice-small-int8-2024-07-17/model.int8.onnx `
  "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/model.int8.onnx"
curl.exe -L -o artifacts/voice_models/sensevoice-small-int8-2024-07-17/tokens.txt `
  "https://hf-mirror.com/csukuangfj/sherpa-onnx-sense-voice-zh-en-ja-ko-yue-2024-07-17/resolve/main/tokens.txt"

# 3) 生成测试音频、跑 ASR/TTS 基准、跑单元测试
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe tools\voice_bench\run_all.py --force-generate
.venv\Scripts\python.exe -m pytest tests\speech -q
```

单测结果：`31 passed`。模型/WAV/MP3/音库缓存均在 ignored 目录，未提交。

## 6. 限制与风险

1. **合成回环不是真实麦克风验收**：没有真人发音、环境噪声、远场距离、多口音、VAD 切分/误唤醒数据；E6 的音频 bench 判据（噪声/距离/漏停率）尚未满足。
2. **精确率不足**：短口令同音字导致原始 ASR 精确匹配 SAPI 65.8% / edge 81.2%；必须有拼音/别称归一化、候选打分与确认策略，且 `stop` 类必须保守处理。当前未改 `intents.py`，也未把 ASR 输出接入任何动作执行。
3. **仅 CPU**：`sherpa-onnx` 使用 CPU provider，Intel Iris Xe iGPU 未发挥作用；后续可评估 OpenVINO / DirectML / ONNX Runtime 其他 provider，但需重新测精度/延迟/内存。
4. **edge-tts 是联网预生成**：只用于测试与缓存音库构建，运行时只播放本地 WAV；缓存 manifest 损坏或缺文件时 fail-closed。
5. **播放未出声验证**：播放调用以 `NullPlayer` 计时；真实扬声器输出、系统混音与声卡缓冲延迟未测。无播报队列/冷却/去重（属后续 runtime/callout policy）。
6. **内存为近似值**：PeakWorkingSetSize 包含测试进程全部工作集；加载时间含一次 SHA-256 校验（208.8 ms），可信环境可跳过校验但需明确信任边界。
7. **模型许可**：仓库 LICENSE 指向 FunASR license，发布前需复核。

## 7. 下一步建议

1. 在 intents 层加入**拼音/近音归一化 + 别名打分 + 低置信度确认**，以同音字混淆集（全喂我/全为我、给我合球/给我何求、报点/爆点等）做回归；任何未知/歧义/非 `stop` 口令不得直接执行。
2. 评估 SenseVoice 领域词偏置/热词（若模型支持）或更大的 fp32/其他本地模型，对比精确率与延迟。
3. 增加真实麦克风采集 + VAD 的 PC bench（安静/噪声/距离/多人声），统计漏停率、误唤醒与端到端延迟。
4. 评估 Intel iGPU（OpenVINO/DirectML）推理与线程数调优（当前 4 线程），测 RTF/内存/功耗。
5. 接入运行时后验证：`停/取消/别动` 立即清空 TTS 队列并调用 `stop()`；播报队列冷却/去重；真实扬声器试听验收。
