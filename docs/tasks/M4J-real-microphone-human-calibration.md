# M4J — 真人语音麦克风校准与输入归一化评估（PC）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音；**禁止访问手机/ADB/游戏**；只改允许的 voice 路径与测试/工具/文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

用户确认电脑自带麦克风可用并配合录制了真人样本：`D:\QiuQiuCopilot\ops\local\mic_human_test.wav`（ignored，16s，约 44.1kHz 单声道；指令为依次说“停/取消/别动/你辅助/顶给我”，间隔约 1s）。首轮整体 RMS ≈ −89.9 dBFS、峰值 ≈ −63.1 dBFS，分段可见若干能量起伏（可能是人声）；默认增益 VAD/ASR 尚未测。Core Audio 只读检查确认默认 Intel 麦克风阵列未静音、音量 0.906、Windows 同意 Allow，说明是有效输入增益/硬件问题而非静音。

## 目标

1. **先分析真人样本（真实证据）**：
   - 读取 ignored WAV（不复制到仓库/不提交音频），计算分段 RMS/峰值/噪声底、检测可能语音活动区间；不要编造用户是否说全五句。
   - 用真实 Silero VAD (`qiuqiu.speech.vad`) 与真实 SenseVoiceSmall (`LocalASREngine`，若模型存在) 对原始样本跑分段/ASR；再评估可选软件归一化（例如安全限幅 + +20/+30/+40 dB，或噪声底门控后自动增益）；记录每种条件的 VAD 段数、ASR 文本、意图/stop/高风险门禁、误停/漏停、延迟；结果写 ignored JSON（如 `artifacts/voice_bench/human_mic_analysis.json`）并在文档给出简明表格。
   - 若样本电平过低/未形成 VAD/ASR 不可用，明确记录（不要编造）；可检查是否能通过更强的受控归一化恢复，但要说明噪声/误触发权衡。
2. **实现可选的、fail-closed 的输入归一化/校准路径（若样本证明有效；否则只做诊断工具）**：
   - 如需增益，放 `src/qiuqiu/runtime/voice_pipeline.py` 或新模块（例如 `InputGainNormalizer`），必须显式 opt-in、增益上限、峰值限幅、仅对 16k 单声道样本、噪声底/静音门控（不能把纯噪声放大成 stop/命令）；保留现有 stop 最高优先级与高风险不可执行门禁，不修改已有默认行为（默认仍不放大）或明确文档说明。
   - 用合成真人幅度包络/噪声负例、真实 WAV（若可用）测试：无信号/纯噪声不得产生 stop 或 dispatch；正常口令增益后识别；stop 抢占/服务停止仍有效；资源清理。
   - 若增益方案不可靠，保持 E6 blocked 并诚实报告，不硬凑。
3. 工具/测试/文档：
   - 可新增 `tools/voice_bench/analyze_mic_wav.py`（可选 `--wav`、`--gain-db` 列表、`--json`），只读 WAV，输出脱敏摘要；对无音频/损坏 WAV 显式错误；不访问硬件除非显式 `--live`（本卡默认可只用现有文件）。
   - 新增/更新测试（合成 WAV/数组，真实模型条件测试可 skip），保持全仓 1145+ 测试通过；ruff 通过。文档 `docs/workstreams/m4j-human-mic-calibration.md`：真人样本结论、VAD/ASR/门禁结果、归一化权衡、下一步（是否需要用户再录更近/更响或外接麦）。
4. 不提交 WAV/音频/模型/日志/本机路径；若需要用户再次录音，在报告中给出具体建议（距离/音量/环境），但先充分分析已有样本。

## 验收

- 已有真人 WAV 被真实 VAD/ASR 分析；结论与原始数据一致，不把静音/噪声伪装成识别成功。
- 若有增益方案，必须显式 opt-in、有限幅/噪声门控/负例测试且不放松门禁；无有效方案则诚实保持 E6 blocked。
- 0 手机/游戏访问；全仓测试/lint 通过并本地提交汇报。
