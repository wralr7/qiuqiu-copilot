# M4J — 真人语音麦克风校准与输入归一化评估（PC；含 M4K 正向样本复核）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** M4J `04785a0`；M4K worktree 已快进至 `153a280`
- **范围：** PC 本地真人 WAV 只读分析；**未访问手机/ADB/游戏/麦克风硬件**；只读 ignored 样本 `mic_human_test.wav`（M4J 弱样本）与 `mic_human_test3.wav`（M4K 正向样本），均不复制、不入库、不提交；未改共享文件。
- **结论先行（M4K 更新）：** 用户后续录制的 `mic_human_test3.wav`（18.0 s，44.1k mono PCM16，RMS −31.57 dBFS、峰值 −9.99 dBFS）是**一个安静环境默认增益真人正向样本**。用现有 `analyze_mic_wav.py` 真实 Silero VAD + SenseVoiceSmall + VoiceRuntime 复核：**raw 0 dB 下 5 个 VAD 段、5/5 期望意图命中（stop 3/3；`你辅助我。`→角色切换 dispatch 1 次；`定给我。`→`feed_all_to_player` 仅 clarification、`executable=False`；高风险派发 0；errors 0）**；门控+自动增益 9.82 dB 同样 5 段 5/5 命中。默认物理麦克风/默认管线可识别部分真人中文口令，**但 E6 仍未全部通过**（噪声/距离/多轮/误停/误唤醒门禁未完成）。固定高增益造成削波和段合并，**不启用运行时归一化**；默认行为不变。下文第 2–8 节保留 M4J 弱样本（−93 dBFS，0 命中）的原始分析，作为负样本与历史证据。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 只读分析工具 | `tools/voice_bench/analyze_mic_wav.py`（`--wav`/`--gain-db`/`--json`；纯离线、只读 WAV、不访问硬件、不写音频） |
| 测试 | `tests/runtime/test_mic_wav_analysis.py` **12 项**（合成 WAV/数组；缺失/损坏 WAV 错误；增益/限幅/门控/自动增益；条件汇总与门禁统计；JSON 脱敏） |
| 真人样本分析 JSON | M4J 弱样本：`artifacts/voice_bench/human_mic_analysis.json`；M4K 正向样本：`artifacts/voice_bench/human_mic_test3_analysis.json`（均 **ignored**、脱敏；不入库） |
| 运行时归一化 | **未实现、未启用**（M4J 弱样本证明无效；M4K 正向样本默认增益已可识别，固定高增益反而削波）；`voice_pipeline.py`/`voice_loop.py` 默认行为不变 |
| E6 真实麦克风门禁 | **部分推进但未完成**：1 个安静环境默认增益真人正向样本已识别（M4K）；噪声/距离/多轮/误停等 E6 全量条件仍未验收 |
| 验证 | M4J 当时全量 `pytest` 1159 passed（基线 1147 + 新增 12）；M4K 当前全量 `pytest` **1253 passed**（快进后基线；M4K 未改代码/测试）；全仓 `ruff check .` **All checks passed**；compileall 0 |

## M4K — 正向真人样本复核（`mic_human_test3.wav`）

> 本节为 M4K 最新结论；第 2–8 节以下为 M4J 弱样本 `mic_human_test.wav` 的原始记录，仍作为低电平负样本证据保留。

### 样本与底噪

- 文件：`mic_human_test3.wav`（ignored，只记录 basename；SHA-256 `ba3e7f87a931cabf8ddbdc6004289061de379306d11ae63df6504f80715ac1a0`）。
- 元数据：44100 Hz、1 声道、793800 帧、**18.0 s**、PCM_16。
- 16 kHz 重采样后：**RMS −31.57 dBFS**、峰值 **−9.99 dBFS**（≈ **10373.26 LSB16**）、零值比例 0.2697。
- 50 ms 帧底噪分布（360 帧）：p10 −129.50、p20 −126.27、p50 −71.32、p90 −27.98、max −19.29 dBFS；噪声门阈值（p20+12 dB）= −114.27 dBFS，门控比例 0.2533（只去掉静音/底噪帧）。
- 能量区检测（50 ms 帧阈值 −111.27 dBFS）：仅 1 个粗区间 4.65–18.0 s（RMS −30.27、峰值 −9.99 dBFS、峰值 10373.26 LSB16、10184 个不同 int16 量化级）；能量区只是粗提示，具体口令边界以 VAD 段为准。
- **与 M4J 弱样本对比：** RMS 从 −93.56 → −31.57 dBFS（+62.0 dB）；峰值从 −63.56 → −9.99 dBFS（+53.6 dB）；峰值 LSB16 从 21.74 → 10373.26；活跃区量化级从 6/16/43 → 10184。弱样本不是识别方案失败，而是原始电平/量化严重不足。

### raw 0 dB 条件（真实 Silero VAD + SenseVoiceSmall + VoiceRuntime，经 VoiceStreamService）

**5 个 VAD 段，ASR 与门禁：**

| 段 | 起止 ms | ASR 文本 | action | intent | executable | e2e ms |
|---|---|---|---|---|---|---|
| 1 | 1386–5350 | `平。` | stop | stop | True | 361.51 |
| 2 | 5642–6438 | `取消。` | stop | stop | True | 293.58 |
| 3 | 6762–7430 | `别动。` | stop | stop | True | 288.96 |
| 4 | 8522–9830 | `你辅助我。` | dispatch | switch_role_support | True | 302.90 |
| 5 | 10730–11494 | `定给我。` | clarification | feed_all_to_player | **False** | 291.47 |

- 期望意图顺序（停/取消/别动/你辅助/顶给我）逐位全部匹配（`sequence_matches=[True,True,True,True,True]`，`sequence_hit_count=5`）；**stop 3/3**、误停 0；
- 派发仅 1 次：`switch_role_support`（`你辅助我。` 的精确角色切换，预期可执行）；
- 高风险 `feed_all_to_player` 仅 `clarification`、`executable=False`、**高风险派发 0**；`errors=0`、无 halted；
- e2e（VAD ready→ASR→decision）p50 **293.58 ms**、p95 **349.79 ms**（首段含较长 VAD 等待 361.51 ms，rest 约 289–303 ms）；
- 说明：ASR 对第 1/5 句有轻微误识（“平。”/“定给我。”），分别由既有 stop 片段保护/拼音近音匹配得到正确 stop/高风险确认门禁；本样本证明默认识别+既有门禁可用，但不代表所有噪声/口音下无误识。

### 自动门控 + 自动增益条件（分析用，不启用）

`auto_gated_max60db`：噪声门 −114.27 dBFS（门控 25.33%）+ 自动增益实得 **+9.82 dB**（目标峰值 0.98，上限 60 dB），削波比例 3e-06：

- 5 个 VAD 段：4746–5286 `停。`（stop/stop/True，282.99 ms）、5674–6470 `取消。`（stop/stop/True，289.92 ms）、6762–7590 `别动。`（stop/stop/True，292.48 ms）、8522–10150 `你辅助我。`（dispatch/switch_role_support/True，309.26 ms）、10730–11974 `定给我。`（clarification/feed_all_to_player/False，300.76 ms）；
- 5/5 意图命中、stop 3/3、角色切换 dispatch 1 次、高风险派发 0、errors 0；e2e p50 **292.48 ms**、p95 **307.56 ms**。
- 该条件把首句 ASR 从“平。”改善为“停。”、首段时长从 3.96 s 缩短到 0.54 s，但它是分析工具中的条件，**默认运行时不启用**；raw 0 dB 本身已 5/5 命中并满足门禁。

### 固定增益 / 仅门控条件（说明为何不启用归一化）

| 条件 | 增益 / 门控 | 削波比例 | VAD 段 | ASR 文本（按段） | 门禁摘要 |
|---|---|---|---|---|---|
| `gain_20db` | +20 dB，无门控 | 2.07% | 3 | `赢。` `取消别动。` `你辅助我顶给我。` | stop×2 + clarification；无角色切换 dispatch，意图序列未对齐 |
| `gain_30db` | +30 dB | 8.31% | 2 | `停，取消别动。` `你辅助我顶给我。` | stop×1 + clarification；段合并漏意图 |
| `gain_40db` | +40 dB | 14.31% | 3 | `咦取消别动你。` `你辅助我顶给我。` `。` | stop×1 + clarification + ignored |
| `gain_60db` | +60 dB | 22.01% | 2 | `停，取消别动。` `辅助我顶给我。` | stop×1 + clarification（feed_all） |
| `gated_raw_0db` | 噪声门，0 dB | 0% | 4 | `停取消。` `别动。` `你辅助我。` `顶给我。` | stop×2（首两句合并）+ dispatch 1 + clarification |
| `gated_gain_20db` | 噪声门 + 20 dB | 2.07% | 4 | `赢。` `取消别动。` `你辅助我。` `顶给我。` | stop×2 + dispatch 1 + clarification |
| `gated_gain_30db` | 噪声门 + 30 dB | 8.31% | 2 | `停取消别动。` `你辅助我顶给我。` | stop×1 + clarification |
| `gated_gain_40db` | 噪声门 + 40 dB | 14.31% | 2 | `停取消别动。` `你辅助我顶给我。` | stop×1 + clarification |
| `gated_gain_60db` | 噪声门 + 60 dB | 22.01% | 2 | `停取消别动，你辅助我点给我。` `。` | stop×1 + ignored |

- 所有条件的 `high_risk_dispatched=false`、`error_results=0`、无 halted；固定 +20–+60 dB 均造成明显削波（2–22%）和 VAD 段合并，漏掉部分 stop/角色切换意图（`sequence_hit_count=null` 因段数不对齐），说明**固定高增益/门控归一化不是正确方向**。
- 工具汇总的 `verdict="partial_command_signal_recovered_requires_review"` 是保守的通用标签；逐条件的 `aligned_to_expected_sequence`、`sequence_matches`、`stop_actions`、`executable_flags`、`high_risk_dispatched` 字段完整记录了真实结果（raw/auto 为 5/5 对齐、stop 3/3）。工具/汇总口径与真实结果一致，本次 M4K **未改代码、未改默认行为、未新增测试**（当前全量 pytest **1253 passed**）。
- M4K 分析 JSON：ignored `artifacts/voice_bench/human_mic_test3_analysis.json`（脱敏：仅 basename/hash/指标/文本，无本机路径或原始音频；不提交）。

### E6 状态（M4K 更新）

**E6 现在状态：“有一个安静环境默认增益真人正向样本，证明默认物理麦克风与默认语音管线可识别部分中文口令；E6 全量门禁仍未完成/未通过”。**

- 已证明：默认 Intel 麦克风阵列 + 默认增益（0 dB，无软件归一化）+ 真实 Silero VAD + SenseVoiceSmall + VoiceRuntime/门禁，在安静环境可得到 5 段 5/5 意图命中、stop 3/3、角色切换 1 次、高风险仅确认不可执行、0 高风险派发。
- 未完成：真实噪声/距离/角度/语速/口音、不同说话人、多次重复稳定性、误停/误唤醒率、长时连续流与服务抢占下的真实麦克风表现、真实 TTS/扬声器声学回环下的联动停止；因此不宣称 E6 全量通过，也不把单个正向样本当作完整真实麦克风验收。
- 运行时归一化仍未启用；默认行为不变。`human_hearing_verified` 仍为 false（本工作为文件级 VAD/ASR 复核，不做听感判断）。

## 2. 样本与只读分析

> 以下第 2–8 节为 **M4J 弱样本** `mic_human_test.wav` 的历史分析记录（负样本证据）；最新正向样本结论见上方 M4K 节。

- 文件：`mic_human_test.wav`（ignored，只记录 basename；SHA-256 `dcdf21f6ebd279ecfe97040a64a350ac7568ca2afbb23b43b72e104750e27dda`）。
- 元数据：44100 Hz、1 声道、705600 帧、**16.0 s**、PCM_16。
- 16 kHz 重采样后（所有 VAD/ASR 分析使用）：**RMS −93.56 dBFS**、峰值 −63.56 dBFS（≈ **21.74 LSB16**）、数字零比例 0.893。原生 44.1k 读取 RMS 为 −93.39 dBFS（用户提供的首轮数值约 −89.9 dBFS，测量方式/重采样不同，量级一致：极低电平）。
- 50 ms 帧底噪分布（320 帧）：p10 −150.00、p20 −149.98、p50 −125.98、p90 −95.38、max −72.18 dBFS——大量帧为数字零/抖动底噪。
- 能量活动区（50 ms 帧阈值 −115 dBFS，仅作为能量提示，**不声称都包含可懂语音**）：

| 区间 (s) | 时长 | RMS dBFS | 峰值 dBFS | 峰值 LSB16 | 不同 int16 量化级 |
|---|---|---|---|---|---|
| 6.80–8.60 | 1.80 | −102.58 | −80.09 | 3.24 | 6 |
| 10.65–12.05 | 1.40 | −91.28 | −72.53 | 7.75 | 16 |
| 13.35–14.60 | 1.25 | −83.27 | −63.56 | 21.74 | 43 |

- 用户报告口令顺序为“停/取消/别动/你辅助/顶给我”（约 1s 间隔）；但能量区只有 3 段，VAD 段与能量区并不对应（例如 raw 的 VAD 段约 0.49–6.6s、10.03–10.53s、12.39–13.57s、15.21–16.0s；+60 dB 约 0.43–6.73s、7.43–9.13s、9.45–16.0s）。**不推断/不声称五句都完整说出。**

## 3. 真实 VAD + SenseVoice ASR + 门禁结果

每个条件均送入真实 `VoiceStreamService`：真实 `StreamingSileroVAD`（threshold 0.3 / min_silence 0.25 / min_speech 0.15 / max_speech 8.0 / window 512）+ 真实 `LocalASREngine`（SenseVoiceSmall int8、4 threads、CPU、zh、use_itn）+ 真实 `VoiceRuntime`/`IntentParser`（pinyin、repeat folding、stop fragment protection，cache-less fail-closed bank + 记录型 sink，无 TTS/硬件）。模型加载：VAD 141.8 ms、ASR 3256.6 ms（一次性）。

| 条件 | 处理 | 处理后 RMS / 峰值 (dBFS) | VAD 段 | ASR 文本（按段） | 动作 / 意图 |
|---|---|---|---|---|---|
| `raw_0db` | 无增益、无限幅/门控 | −93.56 / −63.56 | 4 | `。` `。` `嗯。` `。` | 全部 ignored / intent=None |
| `gain_20db` | +20 dB，限幅 ±0.98 | −73.56 / −43.56 | 3 | `。` `。` `嗯嗯。` | 全部 ignored |
| `gain_30db` | +30 dB | −63.56 / −33.56 | 4 | `。` `对。` `。` `嗯嗯。` | 全部 ignored |
| `gain_40db` | +40 dB | −53.56 / −23.56 | 3 | `。` `。` `嗯。` | 全部 ignored |
| `gain_60db` | +60 dB | −33.56 / −3.56 | 3 | `。` `。` `嗯。` | 全部 ignored |
| `gated_raw_0db` | 噪声门 −137.98 dBFS（p20+12dB）+ 0 dB | −93.56 / −63.56 | 4 | `。` `。` `嗯。` `。` | 全部 ignored |
| `gated_gain_20db` | 噪声门 + 20 dB | −73.56 / −43.56 | 3 | `。` `。` `嗯嗯。` | 全部 ignored |
| `gated_gain_30db` | 噪声门 + 30 dB | −63.56 / −33.56 | 4 | `。` `对。` `。` `嗯嗯。` | 全部 ignored |
| `gated_gain_40db` | 噪声门 + 40 dB | −53.56 / −23.56 | 3 | `。` `。` `嗯。` | 全部 ignored |
| `gated_gain_60db` | 噪声门 + 60 dB | −33.56 / −3.56 | 3 | `。` `。` `嗯。` | 全部 ignored |
| `auto_gated_max60db` | 噪声门 + 自动增益（目标峰值 0.98，上限 60 dB；实得 60.0 dB） | −33.56 / −3.56 | 3 | `。` `。` `嗯。` | 全部 ignored |

所有条件共同结果：

- 期望意图（停/取消/别动/你辅助/顶给我）命中 **0/5**（`conditions_with_expected_intent_hits=0`）；
- `stop` 动作 **0**（`conditions_with_stop_actions=0`）；**漏停 3/3（无任何 stop）**、误停 0（没有非预期 stop）；
- 派发 **0**（`conditions_with_dispatches=0`），高风险派发 0（`conditions_with_high_risk_dispatch=0`）；`error_results=0`、无 halted；
- 限幅剪辑比例全为 0（即使 +60 dB，峰值 0.663 < 0.98；+70/+80 dB 才触发，探索中 ASR 仍为“。”）；噪声门只门控了 42% 的近零/抖动采样（`gated_fraction=0.42`），没有改变 ASR 结果；
- e2e（VAD ready→ASR→decision）跨条件 p50 约 474.8–925.1 ms、p95 约 851.1–1296.8 ms（包含尾静音/分段等待；仅为离线分析观测，不是实时性能或识别成功证据）；
- 汇总判定：`verdict="sample_not_sufficient_for_command_recognition"`。

**辅助核对（探索阶段，非工具写死数值）：** 三个能量区分别仅有约 6/16/43 个 int16 量化级；整段归一化/分段峰值归一化/更高增益（+70/+80 dB）ASR 仍输出“。”/“嗯”/“这”；频谱质心约 1.8–2.6 kHz（有类似语音的能量分布），但信息量已被极低电平和 16-bit 量化破坏。软件增益只能放大已录到的粗糙量化信号，无法恢复可懂语音。

## 4. 决策：不启用运行时归一化

- 依据：全部 11 个受控条件无任何期望意图/stop 命中，增益既不提升识别也不稳定（+20/+30 dB 偶现“对。”但仍 ignored）；继续加增益/门控只会放大噪声且无法恢复信息。
- 因此**未新增/未启用** `InputGainNormalizer` 或任何默认管线增益、限幅、噪声门控改动；`VoiceRuntime` stop 最高优先级与高风险非执行门禁保持原样，默认行为不变。
- （M4J 弱样本结论）该样本下无法验证真实麦克风，当时 E6 为 blocked；M4K 已有一个安静环境默认增益正向样本，但 E6 全量仍未完成（见上方 M4K 节）。
- 仅交付只读诊断工具 `analyze_mic_wav.py`（显式文件输入、无硬件访问、无音频写入；默认 JSON 在 ignored `artifacts/voice_bench/`，脱敏无本机路径/用户名/原始采样）。

## 5. 补录建议（先解决输入电平，再谈软件归一化）

1. **先在 Windows 提高物理输入增益**：设置 → 系统 → 声音 → 输入（Intel 麦克风阵列）→ 设备属性 → 输入音量拉到约 80–100，确认未静音；检查“允许应用访问麦克风”隐私开关。Core Audio 读数显示音量 0.906 未静音，但实际 WAV 仅 −93 dBFS，说明有效增益/硬件/DSP 路径仍异常。
2. **用录音工具看电平条/原始 WAV**：正常说话时目标峰值约 **−12 ～ −3 dBFS**、RMS 约 **−30 ～ −15 dBFS**（至少应 > −40 dBFS RMS、> −20 dBFS 峰值）；当前峰值 −63 dBFS 相当于只有约 4 位有效比特，任何 ASR 都难以识别。
3. **录音方式**：安静房间、嘴距笔记本/外接麦约 20–30 cm、正常偏大音量、不要遮挡麦克风；如系统开启了“音频增强/降噪/自动增益”可先临时关闭再测；优先使用带硬件增益控制的 USB 麦克风/耳麦。
4. **补录格式**：16–30 s、每次口令前后至少 0.8–1.0s 静音，五句“停/取消/别动/你辅助/顶给我”各一次（可再录一遍各两次用于对照）；先录 2–3 s 环境底噪，再开始说；保留原始 16-bit WAV 不动。
5. **验证**：拿到新 WAV 后运行 `python tools/voice_bench/analyze_mic_wav.py --wav <新.wav>`；只有出现 ≥5 个与口令对应的 VAD 段、期望意图命中/stop 3/3 且无高风险误派发，才考虑进入真实麦克风/E6 进一步验证。即使识别成功，也需单独评估误唤醒、真实噪声/距离/口音；`human_hearing_verified` 仍为 false。

## 6. 测试与验证

- `tests/runtime/test_mic_wav_analysis.py`（12 项，全部合成数据/假分析器，无硬件/无模型依赖）：
  - `signal_stats`/`frame_rms_db`/`noise_floor_stats`：静音/正弦的 dBFS、峰值 LSB16、零比例与底噪百分位；
  - `detect_active_regions`：阈值/合并间隔/最小时长、区域 RMS/峰值/量化级；
  - `apply_gain_limited`：增益、±0.98 限幅、clipped_fraction、非法增益拒绝；
  - `apply_noise_gate`：保留高于阈值语音、纯噪声/零段被门控为 0（不会放大成 stop/命令）；
  - `build_conditions`/`parse_gain_list`：raw/gain/gated/auto 条件列表与增益列表校验；
  - `prepare_condition`：增益/噪声门/自动增益（上限 60 dB）元数据与输出长度；
  - `summarize_condition`：五段对齐、stop 3/3、角色切换 dispatch、高风险必须不可执行、高风险 dispatch 检测、错位时不假定对齐；
  - `summarize_conditions`：无命中判定 `sample_not_sufficient_for_command_recognition`、有 stop/期望意图时 partial 判定、高风险派发条件统计；
  - `load_wav_for_analysis`：缺失/损坏 WAV 明确 `MicWavError`、立体声取均值并重采样到 16 kHz；
  - `analyze_wav_file`（fake analyze_fn）：条件列表 7 项（gains 0/20/40）、脱敏 JSON（无绝对路径/samples16k）、verdict；
  - CLI 参数错误（坏增益/缺失/损坏 WAV）返回码 2 且提示明确。
- 全量 `pytest`：**1159 passed**（快进基线 1147 + 12）；`ruff check .`：**All checks passed**；`compileall` 退出码 0。
- 真人样本分析结果只在 ignored `artifacts/voice_bench/human_mic_analysis.json`（30 KB 脱敏摘要）；仓库未提交任何 WAV、模型、日志或本机路径。

## 7. 限制与下一步

1. M4J 弱样本电平/量化严重不足，无法验证 VAD/ASR 对真人语音的识别能力；该样本结论是“样本不足”，不是“方案有效”。M4K 正向样本（默认增益可识别）见上方 M4K 节，两者不可混用。
2. 未实现任何运行时归一化/校准路径；默认管线不变。M4K 正向样本在默认 0 dB 增益下已可识别，固定增益反而削波/合并，进一步支持不启用运行时归一化；E6 全量仍未完成。
3. 能量区只是启发式区间，不代表用户逐句说全或可懂；VAD 段可能包含近静音区，ASR 输出“嗯”等不能当作口令命中。
4. 合成/SAPI/系统回环数据未替代本真人样本结论；真实麦克风识别、真实噪声/距离/口音验收仍需新录音。
5. 下一步：M4K 之后以默认增益正向样本为基线，补真实噪声/距离/角度/多次重复/误停与误唤醒测试、真实流式服务与扬声器联动验证；若再次遇到极低电平样本，仍可按第 5 节先修复物理输入增益/换外接麦并重录后用 `analyze_mic_wav.py` 复评。

## 8. 产物

- `tools/voice_bench/analyze_mic_wav.py`（新增只读诊断工具）
- `tests/runtime/test_mic_wav_analysis.py`（新增 12 项）
- `docs/workstreams/m4j-human-mic-calibration.md`（本文件）
- ignored：`artifacts/voice_bench/human_mic_analysis.json`（脱敏分析结果，不入库）
- ignored：`artifacts/voice_bench/human_mic_test3_analysis.json`（M4K 正向样本脱敏分析结果，不入库）
