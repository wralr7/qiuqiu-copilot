# M3B — 语音运行时接线、停止取消与 VAD/噪声探针

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 已快进到 M2 最终 main），分支 `feat/m2-voice`。PC 端本地语音；**禁止访问手机/ADB/游戏**。不改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`；完成后写本 worktree 的 `ops/local/worker-report.md`、本地提交并汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/architecture.md`、`docs/workstreams/m2-voice.md`、`src/qiuqiu/speech/{intents,asr_engine,tts_engine}.py`、`docs/research/validation-plan.md` E6。

## 目标

1. **VoiceRuntime 接线**（不接真实游戏输入）：新增 `src/qiuqiu/runtime/voice_loop.py`（只拥有此 runtime 新文件），定义 `VoiceRuntime`/`CommandSink` 协议，用 `IntentParser`、`LocalASREngine`（可由外部传入或仅文本入口）和 `CachedPhraseBank` 配合：
   - `handle_transcript(text, now_ms)`：`stop` 最高优先级，立即调用 sink 的 `stop_all()` 与 `tts_bank.stop(player)` 并清空待播报队列，不再播报确认/夸奖；
   - 需确认/歧义/研究态技巧：只输出/缓存澄清或确认句，不调用任何动作；
   - 已验证且可执行的未来 intent：通过 `CommandSink` 的窄接口 `dispatch(CommandEnvelope/IntentDecision)` 转发，当前 fake sink 测试即可；未知文本忽略或短澄清；
   - 播报：确认/夸奖用缓存短语（hit 即播，miss fail-closed 不发网络/LLM 请求）；设定冷却/去重以防刷屏。
   - 可注入 fake ASR/TTS/player 做单测；真实 `WinsoundPlayer` 不必出声。
2. **VAD 与噪声探针**：检查并实现一个本地 VAD 适配（优先 Sherpa-ONNX 提供的 Silero VAD 模型，如下载可行；否则可先用能量/静音切分的保守实现并标注模型不足），工具/脚本 `tools/voice_bench/run_vad_bench.py`：
   - 用 `artifacts/` 已生成的测试 WAV 或新合成短语，叠加至少安静、白噪声低/中、短静音间隔，测语音段切分是否包含口令、尾静音结束到判定用时、是否把静音/噪声误判成语音；只提交脱敏 JSON 与文档，不提交 WAV/模型。
   - 如果本机存在可用物理麦克风，可额外做短录音回环（仅本地、不入库）；如果不可用，明确写“未验证真实麦克风”，不要伪造数据。
3. **测试**：`tests/runtime/test_voice_loop.py` + `tests/speech/test_voice_vad.py`（mock/合成夹具）覆盖 stop 抢占清队列、stop 时 sink/bank 被调用、clarification 不触发 sink、未知/低置信不执行、缓存 miss 不联网、冷却/去重、VAD 段边界。保留既有 277 项测试通过。
4. 更新 `docs/workstreams/m3-voice-runtime.md`：架构、API、停止时序、VAD/噪声数据表、限制、下一步。`requirements-voice.txt` 如需新增依赖可改；不改共享 pyproject。

## 验收

- stop 可打断播报并从任何状态抢占 sink；仅确有可执行能力时才 dispatch，当前真实知识无 `tested` 技巧，所以不会触发游戏宏。
- VAD 有可复现测量与真实限制；合成回环/真实麦克风严格区分。
- 全仓 pytest/ruff 在 voice worktree 通过（若全仓 ruff 有其他 worktree 文件问题，先只跑自有范围并在报告说明）；本地提交并汇报。

