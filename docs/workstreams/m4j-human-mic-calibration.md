# M4J — 真人语音麦克风校准与输入归一化评估（PC）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `04785a0`
- **范围：** PC 本地真人 WAV 只读分析；**未访问手机/ADB/游戏/麦克风硬件**；只读 ignored 样本 `D:\QiuQiuCopilot\ops\local\mic_human_test.wav`（不复制、不入库）；未改共享文件。
- **结论先行：** 现有真人样本**不足以恢复任何口令识别**。整体 RMS 约 −93.4 dBFS、峰值约 −63.5 dBFS（仅约 22 个 16-bit LSB），活跃能量区峰值只有 3.24 / 7.75 / 21.74 LSB、量化级仅 6 / 16 / 43 个。真实 Silero VAD + SenseVoiceSmall 在 raw、+20/+30/+40/+60 dB、限幅、噪声门控、自动增益共 **11 个条件**下共产生 3–4 个 VAD 段，但 ASR 只输出“。”“对。”“嗯。”“嗯嗯。”等，**0 个期望意图命中、0 个 stop、0 次派发、0 个高风险误派发**。因此**不实现/不启用运行时输入增益归一化**，默认语音管线保持不变；E6 真实麦克风门禁仍 **blocked**。仅交付只读诊断工具与补录建议。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 只读分析工具 | `tools/voice_bench/analyze_mic_wav.py`（`--wav`/`--gain-db`/`--json`；纯离线、只读 WAV、不访问硬件、不写音频） |
| 测试 | `tests/runtime/test_mic_wav_analysis.py` **12 项**（合成 WAV/数组；缺失/损坏 WAV 错误；增益/限幅/门控/自动增益；条件汇总与门禁统计；JSON 脱敏） |
| 真人样本分析 JSON | `artifacts/voice_bench/human_mic_analysis.json`（**ignored**，脱敏；不入库） |
| 运行时归一化 | **未实现、未启用**（样本证明无效）；`voice_pipeline.py`/`voice_loop.py` 默认行为不变 |
| E6 真实麦克风门禁 | **仍 blocked**（无任何通过证据） |
| 验证 | 全量 `pytest` **1159 passed**（基线 1147 + 12）；全仓 `ruff check .` **All checks passed**；compileall 0 |

## 2. 样本与只读分析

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
- E6 真实麦克风门禁保持 **blocked**；不能把本次结果声称为任何真实麦克风验收通过。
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

1. 已有真人 WAV 电平/量化严重不足，无法验证 VAD/ASR 对真人语音的识别能力；结论是“样本不足”，不是“方案有效”。
2. 未实现任何运行时归一化/校准路径；默认管线不变，E6 真实麦克风门禁仍 blocked。未来若新样本证明有效，必须再按任务要求做显式 opt-in、增益上限/峰值限幅/噪声门控与负例测试（纯噪声不得产生 stop/dispatch）。
3. 能量区只是启发式区间，不代表用户逐句说全或可懂；VAD 段可能包含近静音区，ASR 输出“嗯”等不能当作口令命中。
4. 合成/SAPI/系统回环数据未替代本真人样本结论；真实麦克风识别、真实噪声/距离/口音验收仍需新录音。
5. 下一步：按第 5 节先修复物理输入增益并重录，再运行 `analyze_mic_wav.py` 复评；若物理麦克风仍无法达到可用电平，建议使用带硬件增益的外接 USB/耳麦并重新做静音/噪声基线。

## 8. 产物

- `tools/voice_bench/analyze_mic_wav.py`（新增只读诊断工具）
- `tests/runtime/test_mic_wav_analysis.py`（新增 12 项）
- `docs/workstreams/m4j-human-mic-calibration.md`（本文件）
- ignored：`artifacts/voice_bench/human_mic_analysis.json`（脱敏分析结果，不入库）
