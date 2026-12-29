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

## 8. M2E — 真实 ASR 同音误识回归与口令归一化

- **范围：** 仍为 PC 端语音链路；**未访问手机/ADB/游戏**，未改共享文件。仅修改/新增 `src/qiuqiu/speech/intents.py`、`tools/voice_bench/eval_intents.py`、`tests/speech/test_voice_normalization.py`、`requirements-voice.txt` 与本文件。
- **依赖：** 在语音 `.venv` 安装 `pypinyin 0.56.0`（写入 `requirements-voice.txt`，未动共享 `pyproject.toml`）；同时补齐运行 `intents.py` 所需的 `pydantic 2.14.4` 与 `ruff 0.17.8`。
- **评估输入：** `tools/voice_bench/results/asr_bench.json` 第 1 轮 **54 条真实 ASR 识别文本**（SAPI 38 条 + edge-tts 16 条）。仍是**合成语音回环**，不是真实麦克风/噪声验收。
- **评估脚本：** `tools/voice_bench/eval_intents.py`，输出脱敏 `tools/voice_bench/results/intent_eval.json`。

### 8.1 归一化前后指标

| 指标 | 原始文本（`enable_pinyin=False`） | 拼音归一化后（`enable_pinyin=True`） |
|---|---:|---:|
| 意图命中（54 条） | 38（70.4%） | **53（98.1%）** |
| SAPI 38 条命中 | 25（65.8%） | 37（97.4%） |
| edge 16 条命中 | 13（81.2%） | 16（100%） |
| 恢复条数 / 原始漏检恢复率 | — | 15 条 / 16 条（93.8%） |
| 回退（regressed） | — | **0** |
| `stop` 正确（优先级 100、可执行、无需确认） | 9/9 | **9/9** |
| 高风险 `feed_all_to_player` / `merge_to_player` 门禁 | 14/14 | **14/14**（全部 `clarification` + `requires_confirmation=true` + `executable=false` + `research_only`） |
| 非 stop 的拼音/近音匹配行 | — | 15 行，`executable=true` 为 **0** |
| 近音（`pinyin_fuzzy`）非 stop 行 | — | 2 行，全部需确认且不可执行 |
| 未知/非口令套件 fail-closed | — | **13/13**（12 条 `ignored`，1 条 `clarification`，均不可执行、非 stop） |
| 安全门禁 `gates_ok` | — | **True** |

- 15 条恢复行含 12 组不重复的“意图+ASR 文本”（edge 与 SAPI 有 3 组重复样本）。
- 5 条 `executable=true` 的非 stop 行全部是**精确**角色切换口令（`你辅助/你来辅助/你指挥/你来指挥/你指挥`，M2B 既有本地角色切换行为，未改变）；任何拼音/近音匹配都不可执行。

### 8.2 恢复与剩余错误

| 类别 | 样本（期望 → ASR） | 归一化结果 |
|---|---|---|
| 精确拼音同音（高风险） | 全喂我→全为我；都吐给我→都图给我；给我合球→给我何求；合给我→和给我；过来合→过来河；帮我合→帮我和；喂我→为我 | 命中 `feed_all_to_player` / `merge_to_player`；`clarification`、需确认、不可执行、`research_only` |
| 精确拼音同音（报告） | 报点→爆点 | 命中 `report_situation`；`matched`、不可执行（`planned_not_implemented`） |
| 精确拼音同音（单字/角色） | 撤→扯；你指挥→逆指挥；你辅助→逆辅助 | 命中 `retreat` / `switch_role_commander` / `switch_role_support`；`clarification`、需确认、不可执行（单字/角色近音不静默执行） |
| 近音（1 个可混淆音节） | 我指挥→或指挥；我辅助→或辅助 | `pinyin_fuzzy` 命中 `switch_role_support` / `switch_role_commander`；`clarification`、需确认、不可执行 |
| **仍失败（刻意不硬凑）** | 别浪→别了（SAPI） | `ignored` / `unknown`；`bie le` vs `bie lang` 非同音（第二音节韵母 e vs ang、编辑距离 3），不可靠，保持忽略 |

### 8.3 归一化规则与安全约束（`intents.py`）

1. **停止最高优先级：** 原始 `stop` 精确/子串匹配后立即检查拼音 `stop`：精确音节窗口（如 `听一下`→`停`）与整句 1 个可混淆音节的近音（如 `定`→`停`）都直接返回 `stop`（`priority=100`、`executable=true`、无需确认）；`听/定/听一下/别洞/全厅` 均有测试覆盖。
2. **拼音索引包含单字别名：** `扯→撤` 可命中，但任何单字别名的拼音匹配一律强制确认、不可执行（`clarification`），避免静默执行。
3. **非 stop 拼音/近音永不执行：** 拼音/近音匹配若原本会可执行（角色切换、已验证技巧等），强制降级为 `clarification` + `requires_confirmation=true` + `executable=false`；YAML 的 `confirmation_required`、`research_only` 不被绕过。`逆指挥` 经拼音匹配不再直接切换角色，`RoleSession` 不会应用；精确 `你指挥` 仍按 M2B 契约执行。
4. **保守近音：** 仅对 ≥2 音节别名、整句同音节数、且**恰好 1 个音节**“编辑距离≤1 或韵母相同（处理 y/w 介音）”才做 1 次近音匹配；不做近音子串匹配，降低长句误命中。
5. **既有契约保持：** 不装 `pypinyin` 或 `enable_pinyin=False` 时行为不变；精确拼音匹配的 `planned` 计划类口令（如 `报典→报点`）仍保持 `matched` + `executable=false`；`pytest` 中 M2B 的 161 项测试全部继续通过。

### 8.4 新增测试与验证

- 新增 `tests/speech/test_voice_normalization.py`（55 项）：覆盖 `asr_bench.json` 全部 16 条识别错误 / 54 条结果、stop 拼音与近音抢占、非 stop 拼音/近音需确认不可执行、角色切换回归、已验证技巧不能被拼音绕过、未知句/假阳性 fail-closed、评估脚本门禁与计数。
- 全量 `pytest`：**277 passed**（161 M2B + 30 M2A + 31 M2C + 55 M2E）。
- `ruff check src/qiuqiu/speech tests/speech tools/voice_bench`：**All checks passed**。
- 全仓 `ruff check .` 仍有 **17 项既有告警，全部位于 M2A 设备文件**（`src/qiuqiu/device/*`、`tests/device/*`、`tools/device_probe/*`），按并行工作流边界未修改，请 lead 在设备分支清理。

复现：

```powershell
uv pip install --python .venv/Scripts/python.exe -r requirements-voice.txt
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe tools\voice_bench\eval_intents.py
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check src/qiuqiu/speech tests/speech tools/voice_bench
```

### 8.5 风险与下一步（真实麦克风/VAD）

- **仍为合成回环：** 归一化只基于 54 条合成 TTS 的 ASR 文本，不代表真实麦克风、噪声、距离、口音或 VAD 切分效果；真实录音下同音/插入/漏字形态可能不同。
- **剩余错误：** `别了→别浪` 非同音，保持忽略；多音节错误、漏字/插入、非同音近形词尚未覆盖，不能用硬编码别名表掩盖。
- **单字/短句误触发：** `车→撤` 会进入 `clarification`（需确认、不可执行），不会执行；stop 拼音窗口对含 `ting/ding` 近音的短句可能保守停手（安全但可能误停），需真实麦克风统计误停率。
- **多音字歧义：** `pypinyin.lazy_pinyin` 对多音字只取默认读音，未做上下文消歧；后续可评估带词组的拼音转换与混淆集统计。
- **下一步：** 接真实麦克风 + VAD（安静/噪声/距离/多人声）复测归一化前后命中率、漏停率、误停率与端到端延迟；将 `IntentDecision` 的 `clarification` 确认流接入运行时，并保持 `stop` 立即清空 TTS 队列。
