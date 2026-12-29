# M4E — 实时语音服务：后台采集线程、队列与抢占式停止（PC）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音；**禁止访问手机/ADB/游戏**。只在 `src/qiuqiu/runtime/`、`src/qiuqiu/speech/`、测试、`tools/voice_bench/`、文档内改动，不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M4D 合成 152 流基准：stop 28/28、误停 0、意图 144/152、高风险 40/40 fail-closed；但管线仍是同步 API，没有后台采集线程/有界队列，`SoundDeviceAudioSource` 只有 fake 单测，真实麦克风未验证。下一步要在 PC 上形成可长期运行的服务层，并保证外部停止抢占不依赖慢速 ASR 返回。

## 目标

1. 新增 `src/qiuqiu/runtime/voice_service.py`（或等价独立文件，不改已有同步 API 语义）：
   - `VoiceStreamService`：后台线程从注入的 `AudioChunkSource`/`SoundDeviceAudioSource` 拉取音频块，维护单调 `now_ms`，喂入现有 `VoicePipeline`；支持 `start()`、`request_stop(reason)`、`join(timeout)`、上下文管理器、线程安全状态快照（running/stopping/stopped、已处理块/段数、最近错误、是否 halted、停止原因）。
   - **队列与背压**：有界队列/条件变量，生产与消费解耦；溢出策略必须 fail-closed（不静默丢弃可能导致 stop 的音频；可阻塞生产或触发紧急停止，明确选择并测试）。
   - **抢占式停止**：`request_stop()` 可从任意线程立即调用，置停止标志、唤醒队列、关闭音频源、清 pending/缓冲，并调用 runtime stop 路径让 `sink.stop_all()`/TTS 停止；即使 worker 正在慢 ASR（用 fake ASR barrier 模拟）也不能等待 ASR 结束才停 sink。worker 返回的迟到 ASR 结果在停止后必须丢弃、绝不派发。停止后再次调用幂等；`start()` 不允许重启已停止实例（需重建）。
   - 异常（音频源/ASR/VAD/管线）→ 记录错误、紧急停止、关闭源、线程退出；不派发不确定命令；`join` 返回明确状态，异常可通过查询或结果属性获得。
   - 服务只负责采集/调度/停止编排，**不新增任何游戏动作/对局执行**；语音决策仍走现有 `VoiceRuntime` 门禁。
2. 测试 `tests/runtime/test_voice_service.py`（fake 音频源/慢 ASR/sink/TTS/真实或 fake pipeline）：
   - 正常流式处理与停止；慢 ASR 中用 barrier 确保 `request_stop` 在 ASR 未返回时已让 sink/TTS 停止并返回；迟到结果不派发；
   - 空闲/已停止/从未启动时 stop 幂等；并发 stop/join；队列背压不丢 stop 先验；异常 fail-closed 与源关闭；状态快照无竞态；无真实设备/网络/音频硬件访问。
3. 工具 `tools/voice_bench/run_service_bench.py` + 脱敏 JSON（放 `tools/voice_bench/results/`）：
   - 用合成流（可复用 M4D 生成器，无需重跑全部模型或可跑小规模）测：外部 `request_stop` 调用→sink/TTS 已停的墙钟时间（慢 ASR 场景）、普通流端到端延迟、队列峰值、停止后派发数=0、错误数；若完整模型耗时过长，可用 fake ASR 跑服务调度基准，但必须在文档标明是 fake ASR 的服务层基准，不冒充真实模型结果。
   - 不要编造真实麦克风指标；真实麦克风仍未验证。
4. 测试与文档：保留现有 443+ 测试通过；更新 `docs/workstreams/m4e-voice-service.md` 写 API、线程模型、停止时序、overflow 策略、基准结果、限制与下一步（真实麦克风/真实 TTS 播报未验收）。全仓 pytest/ruff 通过；不提交音频/模型/日志。

## 验收

- 慢 ASR 不阻塞外部停止：sink/TTS 在 ASR 返回前停止，迟到结果不派发；队列溢出 fail-closed；测试覆盖并发/幂等/异常。
- 基准数据来自可复现运行且来源标注诚实；全仓测试/lint 通过，本地提交并汇报。
