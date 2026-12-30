# M4L — faster-whisper base 小模型本地识别评测

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音；**禁止访问手机/ADB/游戏**；模型/音频/日志不提交。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

用户建议评估本地小模型 `faster-whisper`（base 模型，中文、CPU 本地实时、目标延迟 <500ms），与现有 SenseVoiceSmall int8 对比，看是否更适合真实游戏口令。现有基准：合成 152 流 raw/hardened stop 28/28、意图 144/152；真人 sample3 raw 0dB 5 段识别 5/5（`平。/取消。/别动。/你辅助我。/定给我。`，stop 3/3，高风险不可执行）；现有 ASR p50 ~200ms、e2e 参考结束→决定 p50 ~735ms。

## 目标

1. 在 ignored 本地环境安装/加载 `faster-whisper`（优先 `base` 模型，CTranslate2 int8 CPU；模型缓存放 ignored `artifacts/voice_models/` 或用户缓存，不进仓库），新增可选适配器（如 `src/qiuqiu/runtime/faster_whisper_engine.py` 或 `speech/asr_engine.py` 扩展），实现现有 Recognizer 协议（`recognize_samples`/`recognize_file` → ASRResult，中文、use_itn 可选），**运行时只用本地模型，显式 `local_files_only`/无网络**；不得破坏默认 SenseVoice 路径。依赖写入独立 requirements 文件或文档（不强制共享 pyproject 变更）。
2. 可复现基准脚本 `tools/voice_bench/run_faster_whisper_bench.py` + 脱敏 JSON `tools/voice_bench/results/faster_whisper_bench.json`：
   - **合成 152 流**（同 M4D 的 38 口令×4 条件、同分段/固定种子/20ms 块）分别跑 SenseVoiceSmall int8 与 faster-whisper base（若模型可用；记录模型名/大小/hash/线程/量化/设备/模型加载耗时）；输出 ASR p50/p95、e2e 参考结束→决定、VAD 段/动作/意图命中、stop 漏检/误停、高风险 feed/merge 40/40 是否仍不可执行/0 派发、错误数；**保持同一门禁，不放松**。
   - **真人 sample3**（ignored `ops/local/mic_human_test3.wav`，可只读；当前 raw 0dB/VoiceRuntime，必要时同一自动门控条件）跑两引擎，记录 VAD 段/转写/意图/stop/高风险/延迟。可只做样本3，不碰硬件。
   - 至少报告：faster-whisper 的模型加载时间、单段识别 p50/p95、是否达到 <500ms 目标（分别列 ASR-only 与端到端），以及是否值得作为可选识别引擎/默认候选；若模型不可下载/安装失败/延迟或准确率差，诚实记录并说明原因，不编造。
3. 测试：
   - 适配器/结果映射/语言/空音频/异常/模型缺失 fail-closed/lazy load/不联网（fake faster_whisper 模块）；不会改变现有 SenseVoice/IntentParser/VoiceRuntime 门禁；全仓 1253+ 测试通过；ruff 通过。真实模型条件集成 smoke 可 skip 若模型缺失。
4. 文档 `docs/workstreams/m4l-faster-whisper-eval.md`：安装来源/模型 hash、基准表（两引擎对比）、是否达成 <500ms、建议（保留 SenseVoice/切换/可选回退/还需什么）、限制（合成/单真人样本、真实游戏环境未测、真实麦克风噪声/距离未验收）。不提交模型/音频/日志。

## 验收

- 有真实本地 faster-whisper base 评测数据（或明确环境阻塞原因）与同门禁对比；不放松 stop/高风险门禁、不伪造数字。
- 可选适配器不破坏默认路径；测试/lint 通过并本地提交。
