# M2C — PC 端本地语音探针（ASR + TTS）

工作树：`D:\QiuQiuCopilot-wt-voice`，分支 `feat/m2-voice`。**禁止访问手机/ADB，禁止向游戏输入，禁止改共享文件或主工作区**。只做 PC 端离线语音可行性测量；完成后写本 worktree 的 `ops/local/worker-report.md`、提交分支并向监工汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/architecture.md`、`knowledge/commands.zh.yaml`、`docs/research/validation-plan.md` E6。

## 目标

1. 优先用 `uv` 或项目 `.venv` 建立 Python 3.12 语音环境（不改共享 pyproject；依赖写 `requirements-voice.txt`）。没有 NVIDIA GPU，面向 Intel 核显/CPU。
2. 选型并实测**本地中文 ASR**：优先 Sherpa-ONNX SenseVoiceSmall int8（或更合适的本地开源模型）。不要用云端 ASR 作为默认热路径。用本地 TTS（Windows SAPI、Edge TTS 仅用于生成测试/缓存音库）合成一组测试口令，至少覆盖 `knowledge/commands.zh.yaml` 里的 stop、feed_all、merge_to_player、follow、retreat、report、role switch 以及别称，保存到 ignored 临时目录做 ASR 回环。
3. 实测并记录：模型下载来源/大小/hash、首次加载时间、每条音频识别文本/耗时、峰值内存（可取近似）、口令准确率；清楚标注“合成语音回环，不等同真实麦克风/噪声环境”。如果模型下载/依赖失败，保留可运行脚本、重试步骤和阻塞证据，不能伪造测量。
4. TTS 探针：比较至少两种方式（如 Windows SAPI 与 edge-tts 预生成缓存）的合成/播放准备延迟；实现一个小型 `CachedPhraseBank`，把确认/夸奖短语预生成 WAV 并做到低延迟播放准备（不要求真实扬声器出声才能验收，可测文件生成/加载/播放调用）。
5. 代码路径：`src/qiuqiu/speech/asr_engine.py`、`tts_engine.py`、`audio_io.py`（只拥有这些新文件，不改 `intents.py`），探针脚本 `tools/voice_bench/`，测试 `tests/speech/test_voice_*.py`（mock 模型/设备以测逻辑）。文档 `docs/workstreams/m2-voice.md` 写实测表、限制、下一步。
6. 不提交模型、WAV、录音、日志或下载缓存；仅提交代码、脚本和小型脱敏测量 JSON/Markdown。

## 验收

- 至少一套本地 ASR 跑通并给出逐条耗时/识别文本；若网络阻断，给出可复现失败证据和后续步骤。
- TTS 缓存路径和测试通过；不依赖实时云 LLM。
- 没有访问手机、没有修改主工作区；本地提交并汇报 commit、数字、阻塞。
