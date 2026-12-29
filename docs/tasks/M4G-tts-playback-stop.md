# M4G — 真实 TTS 缓存/扬声器播报与停止延迟验收（PC）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音；**禁止访问手机/ADB/游戏**。只在 `src/qiuqiu/speech/`、`src/qiuqiu/runtime/`、测试、`tools/voice_bench/`、文档内改动，不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M4D/M4E 已在合成流验证 stop 28/28 与外部抢占（fake 内存 sink/TTS double）；真实 TTS 合成/播放与真实声卡停止延迟尚未验收，真实麦克风仍未验证。

## 目标

1. 检查现有 `tts_engine.py`（`CachedPhraseBank`、`WinsoundPlayer`、`synthesize_sapi` 等）、`audio_io.py`、`voice_loop.py`、`voice_service.py`，把真实 TTS 缓存/播放器接入现有 `VoiceRuntime`/`VoiceStreamService`，保持可注入接口且默认测试不访问声卡：
   - 新增/完善真实播放器适配（优先现有 `WinsoundPlayer`/sounddevice，避免新增重依赖；若使用 Windows 声音设备需显式 `start()`/opt-in）；
   - 缓存 miss 继续 fail-closed（不联网、不阻塞实时路径）；stop 立即调用播放器 stop 并清空待播报队列，停止后不开始新播报；播放器异常记录并 fail-closed。
2. 新增 `tools/voice_bench/run_tts_stop_bench.py` + 脱敏 JSON：
   - 在本机真实 TTS 缓存（SAPI 合成短句，临时目录不入库）与真实扬声器/播放器可用时，测合成耗时、播放开始/停止调用延迟、播放中 stop 后停止耗时（p50/p95）、停止后队列残留=0、停止后播报调用=0；若无声卡/无 SAPI/权限限制，记录明确环境结果并退回 fake 播放器测试，不编造真实硬件数值；
   - 可测「先播报长句/队列两条 → stop → 确认停止调用且后续条目不播」，用播放器/临时 WAV 的观测值证明，不声称人耳听感。
   - 如做真实扬声器短句播放，结束后必须恢复静音/停止播放器；不保存/提交 WAV、音频或日志原件。
3. 测试 `tests/speech/test_tts_playback_stop.py` / `tests/runtime/`（fake winsound/sounddevice/player/bank）：真实缓存 bank + fake 播放器的 stop、播放异常、缓存 miss、队列清空、重复 stop、并发 stop、服务接线；保留现有 513+ 测试通过。
4. 文档 `docs/workstreams/m4g-tts-playback-stop.md`：接线、真实设备探测结果/限制、停止延迟表、为何真实麦克风仍未验收。全仓 pytest/ruff 通过，本地提交汇报。

## 验收

- 真实 TTS/播放器路径有 opt-in 接线与可复现测量；stop 在最坏情况下仍优先停止播放/清队列，失败诚实上报。
- 不提交音频/日志/模型；测试/lint 通过，本地提交并汇报。
