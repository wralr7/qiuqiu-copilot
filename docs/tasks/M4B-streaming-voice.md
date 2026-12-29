# M4B — 流式麦克风→VAD→ASR→VoiceRuntime 接线（PC）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进至最新 main），分支 `feat/m2-voice`。PC 端本地语音；**禁止访问手机/ADB/游戏**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`docs/workstreams/m3-voice-runtime.md`、`src/qiuqiu/runtime/voice_loop.py`、`src/qiuqiu/speech/{vad,asr_engine,intents}.py`、`docs/research/validation-plan.md` E6。

## 目标

1. 新增流式音频管线（`src/qiuqiu/runtime/voice_pipeline.py`，与既有文件分离）：
   - 音频源抽象（可注入 fake 块流/sounddevice 输入）→ 环形/分窗缓冲 → Silero VAD（16k，512 窗口）或保守能量回退 → 结束语音段后调用 `LocalASREngine`（可注入 fake ASR）→ `VoiceRuntime.handle_transcript`。
   - 支持 `feed(samples, sample_rate, now_ms)`、`flush()`、`stop()`；`stop` 必须同步停掉当前播报与 sink（调用 `VoiceRuntime` 的 stop 路径）、清空待处理段并释放音频流；异常 fail-closed，不执行不确定命令。
   - 不启动真实后台线程/不依赖真实设备即可单测；可提供可选 `sounddevice` 回调适配但所有测试用 fake。
2. 用合成 WAV + 白噪声/静音夹具验证：流式切段与 `run_vad_bench` 的离线结果一致，VAD 段完整送入 fake ASR，ASR 文本经归一化解析后 stop/确认/未知行为符合门禁；记录端到端（音频喂入→VAD ready→ASR→decision）在合成流上的延迟。真实麦克风如果无法可靠采集，继续明确未验证。
3. 测试 `tests/runtime/test_voice_pipeline.py`（fake 音频/ASR/sink/player + 真实 Silero 模型条件测试），保留 305+ 测试通过；更新 `requirements-voice.txt` 如有新依赖；`docs/workstreams/m4-voice-pipeline.md` 写 API、流式边界、测量表、限制。
4. 不提交模型/WAV/录音/日志；全仓 pytest/ruff 通过，本地提交汇报。

## 验收

- 流式切段/输出与离线参考一致（可复现指标）；stop 可抢占并停止 sink/TTS/音频处理；无真实设备也可运行测试。
- 不夸大真实麦克风验收；完成/阻塞写清证据，本地提交汇报。
