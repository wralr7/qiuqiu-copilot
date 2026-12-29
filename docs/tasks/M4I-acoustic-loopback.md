# M4I — 真实声学回环：扬声器播报 → 默认麦克风 → 流式语音/停手（PC）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音/声卡；**禁止访问手机/ADB/游戏**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

截至 M4G：真实 SAPI 缓存 + 默认 Realtek 扬声器通过 PlaySound 实测可停（API p50≈34.7ms），但**真实麦克风**从未验证；M3B 旧探针仅 −64dBFS/0 段。E6 真实音频门禁仍未通过。先用本机扬声器播放合成口令、默认麦克风采集做声学回环，判断是硬件/默认设备/增益问题还是管线问题。

## 目标

1. 写一个 opt-in 探针（`tools/voice_bench/run_acoustic_loopback_bench.py` 或等价）：
   - 枚举 sounddevice 默认输入/输出设备并记录名称/通道/采样率（脱敏，无主机名/用户名）；先测 5–10s 环境底噪 RMS/dBFS、峰值与 `dropped_chunks`；
   - 用现有真实 SAPI TTS 临时合成（不入库、结束后删除）几句短口令（至少覆盖 stop 如“停/取消/别动”与一条非 stop 角色切换/高风险词），通过现有 `OptInPlayer(WinsoundPlayer)`/真实默认输出播放，同时用默认输入 `SoundDeviceAudioSource`/sounddevice 采集到 wav/内存；
   - 将采集音频经现有 `VoicePipeline`/`VoiceStreamService`（真实 Silero VAD + 真实 SenseVoiceSmall ASR，按需复用模型）处理，记录每个口令的输入 dBFS、VAD 段、ASR 文本、意图/动作、端到端延迟、是否 stop、是否误派发；非 stop 高风险必须仍不可执行。
   - 若默认麦克风完全无信号/仅 −64dBFS/无法形成 VAD 段，明确记录硬件/权限/静音原因并停止吹大；可尝试不改变系统永久设置的温和修复（选择有效输入设备、软件增益/提升播放音量后重测一次），但不能把合成直连/文件回放当真实麦克风结果。
   - 若真实声学回环成功，给出实际数值与限制：这是合成语音经空气回环，不等于人声/真实房间噪声/口音验收；`human_hearing_verified` 仍 false。
2. 写/更新测试（fake sounddevice/player 以验证探针编排/资源清理，或纯函数测试；不要求 CI 访问真实硬件）。输出脱敏 JSON 到 `tools/voice_bench/results/acoustic_loopback.json`（包含是否实际访问硬件、设备是否可用、每个条件原始指标；无音频/模型/日志入库）。
3. 若需要小幅修正 `SoundDeviceAudioSource`/`VoiceStreamService` 的采集/关闭/电平诊断，只改允许的 voice 路径并保留现有 534+ 测试通过；更新 `docs/workstreams/m4i-acoustic-loopback.md`，诚实写明 E6 是否推进/仍阻塞。全仓 pytest/ruff 通过，本地提交汇报。

## 验收

- 真实访问默认输入/输出的证据或明确硬件阻塞，不伪造麦克风指标；不提交 WAV/录音/日志。
- 回环（若成功）走真实 VAD/ASR/门禁并测到 stop/非执行；测试/lint 通过，本地提交。
