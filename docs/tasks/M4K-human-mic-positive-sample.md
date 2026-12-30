# M4K — 真人麦克风正向样本复核与 E6 状态更新

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音，**禁止访问手机/ADB/游戏**；不改提交音频/模型/日志；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

用户配合在电脑自带 Intel 麦克风阵列前大声说五句，录得 ignored `D:\QiuQiuCopilot\ops\local\mic_human_test3.wav`（18s, 44.1k mono PCM16，lead 初步测得 RMS ≈−31.57 dBFS、峰值 ≈−9.99 dBFS；原始/自动门控分析已出现 5 段口令）。此前 `docs/workstreams/m4j-human-mic-calibration.md` 仍记录弱样本/blocked 结论，需要重新用现有 `tools/voice_bench/analyze_mic_wav.py` 复核 samples 并更新结论（不夸大 E6 全量通过）。

## 目标

1. 对 `ops/local/mic_human_test3.wav` 只读运行现有 `analyze_mic_wav.py`（真实 Silero VAD+SenseVoice+VoiceRuntime），核对原始 0dB 与自动门控/固定增益条件的 VAD 段、ASR 文本、意图/stop/高风险派发、延迟；结果保存到 ignored `artifacts/voice_bench/human_mic_test3_analysis.json`；不要复制/提交 WAV。
2. 更新 `docs/workstreams/m4j-human-mic-calibration.md`（或新增 m4k 文档并在 m4j 交叉引用）：写清本次正向样本与弱样本差异；至少记录 raw/auto 条件实际识别文本与门禁结果（例如 raw 5 段识别为“平/取消/别动/你辅助我/定给我”，stop 3/3、角色切换 1、高风险仅确认/不可执行；以实际复跑为准）；明确 E6 现在是“有一个安静环境默认增益真人正向样本，证明默认麦克风/管线可识别部分口令；噪声/距离/多次/误停等仍未完成”，不宣称 E6 全部通过，不启用软件归一化。
3. 如发现工具/汇总口径与真实结果不一致，修正并补测试；否则不改代码/默认行为。全仓 pytest/ruff 通过，提交文档/报告。

## 验收

- 真人正向样本用真实模型复核并记录准确结果；E6 状态诚实更新（正向单样本 ≠ 完整门禁）；无音频/个人数据入库；测试/lint 通过并本地提交。
