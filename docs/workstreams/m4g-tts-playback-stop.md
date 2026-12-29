# M4G — 真实 TTS 缓存/扬声器播报与停止延迟验收

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `e2914a2`
- **范围：** PC 端本地语音 TTS 缓存/播放/停止；**未访问手机/ADB/游戏；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **数据性质：** 真实 SAPI 合成（临时目录，不入库）+ 本机 Windows 默认输出设备的 `PlaySound` API 计时；**真实麦克风仍未验证**；**未做人耳听感或物理静默录音验证**。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 真实播放器适配 | `OptInPlayer`（显式 `start()`/`shutdown()` 门控）+ `WinsoundPlayer` 状态与错误封装（`tts_engine.py`） |
| 真实缓存 bank | `CachedPhraseBank` 增加 `RLock` 串行化与 `stop_calls` 计数；缓存 miss 仍 fail-closed（热路径不合成、不联网） |
| 运行时/服务接线 | `VoiceRuntime` 增加 `RLock`（路由/播报/停止串行，ASR 在锁外）、`player` 属性；新增 `voice_wiring.py`（`WiredVoice`、`wire_cached_voice_runtime`、`wire_voice_stream_service`）；默认构造未武装 `OptInPlayer(WinsoundPlayer())`，不触碰声卡 |
| 测试 | `tests/speech/test_tts_playback_stop.py` + `tests/runtime/test_voice_service_tts.py` 共 **21 项**（含参数化） |
| 真实基准 | `tools/voice_bench/run_tts_stop_bench.py`（opt-in `--real-audio`）→ `tools/voice_bench/results/tts_stop_bench.json`（脱敏） |
| 验证 | 全量 `pytest` **534 passed, 2 skipped**（基线 513 + 新增 21）；全仓 `ruff check .` **All checks passed** |
| 产物安全性 | 合成 WAV/缓存清单只在 `tempfile.TemporaryDirectory` 中生成并删除；仓库未提交音频/日志/模型 |

## 2. 接线与 API

### 2.1 `OptInPlayer`（`src/qiuqiu/speech/tts_engine.py`）

```python
gate = OptInPlayer(WinsoundPlayer())   # 未 start(): play() 抛 TTSError，不调用底层设备
gate.armed                              # False
gate.stop()                             # 任意时刻可调用（未武装也会委托底层 stop，用于停手保底）
gate.start()                            # 显式 opt-in（幂等）
gate.play(path)                         # 已武装才调用底层 play
gate.shutdown()                         # 停止播放并解除武装；之后 play() 再次 fail-closed
gate.is_playing / gate.last_play_call_ms / gate.last_stop_call_ms
```

- 默认**未武装**：`CachedPhraseBank.play_phrase` 经 `OptInPlayer` 得到 `TTSError("player is not started ...")`，`VoiceRuntime` 将其记录为 `AnnouncementStatus.PLAYBACK_ERROR`，`played=False`、不派发。
- `stop()` 永远委托底层播放器（即使未武装/已武装），保证人工停手总能尝试静音；`shutdown()` 先解除武装再 stop，重复调用安全。
- 内层播放器异常原样传播（`WinsoundPlayer` 自身已包装为 `TTSError`），由 bank/runtime 记录并 fail-closed。

### 2.2 `WinsoundPlayer` 增强

- 维护 `is_playing`、`last_path`、`play_calls`、`stop_calls`；`play()` 仅异步发起（`SND_FILENAME|SND_ASYNC|SND_NODEFAULT`），`stop()` 调用 `PlaySound(None, 0)`。
- 设备异常包装为 `TTSError("winsound playback failed: ...")` / `TTSError("winsound stop failed: ...")`，并确保失败后不会声称仍在播放。
- 重复 `stop()` 幂等（仍调用一次系统 stop）。

### 2.3 `CachedPhraseBank` 加固

- 新增 `threading.RLock`：`get`/`entry_meta`/`prepare` 的条目更新/`prepare_playback` 解码缓存/`play_phrase`/`stop` 串行化。`play_phrase` 在同一临界区内完成“解码→调用播放器 play”，`stop` 以同一锁串行，因此 stop 不会插进 play 调用前的缝隙；`stop` 返回后不会再有“停止前已入队/已开始准备”的播报开始。
- `stop_calls` 计数（含失败的 stop 尝试）；`stop()` 仍把播放器异常向上传播，由 `VoiceRuntime._handle_stop` 记录为 `tts_bank.stop: ...` 并使 `tts_stopped=False`（`sink_stopped` 独立尝试、不受影响）。
- 缓存 miss（`get` 返回 `None`）在 `_announce`/`_play_queued`/`prepare_playback` 全部 fail-closed：`AnnouncementStatus.CACHE_MISS`、`cache_hit=False`、`played=False`、不调用播放器；`bank.play_phrase(missing)` 抛 `TTSError`。热路径仍无合成/网络/LLM 调用。

### 2.4 `VoiceRuntime` 线程安全

- 新增 `threading.RLock`：`handle_transcript`、`_handle_text`（含停止/派发/澄清）、`announce`、`enqueue_announcement`、`announce_praise`、`flush_announcements` 与状态属性（`pending_count`/`pending_announcements`/`stop_count`/`last_stop_ms`）串行化；`handle_audio`/`handle_audio_file` 的 ASR 在锁外执行，仅路由在锁内。
- 新增 `player` 只读属性（接线与测试用）。
- 停止路径保持原语义：清空内部播报队列 → `sink.stop_all()` → `tts_bank.stop(player)`；两者都尝试，任一异常记录到 `VoiceRuntimeResult.errors`。停止后 `pending_announcements==()`，`flush_announcements` 不会再播放停止前入队的条目。

### 2.5 接线助手（`src/qiuqiu/runtime/voice_wiring.py`）

```python
wired = wire_cached_voice_runtime(cache_dir=..., sink=..., parser=..., player=None)
# player=None -> OptInPlayer(WinsoundPlayer())，默认未武装，不触碰声卡
wired.arm_player()        # 显式 start() 真正启用硬件输出
wired.shutdown_player()   # stop + 解除武装
wired.runtime / wired.bank / wired.player

service = wire_voice_stream_service(
    wired=wired, vad=..., asr=..., source=...,
    pipeline_kwargs={...}, service_kwargs={...},
)
```

- 测试与基准均可注入 fake player/bank；`wire_voice_stream_service` 把 wired runtime 接入现有 `VoicePipeline` + `VoiceStreamService`。
- `VoiceStreamService.request_stop()` 路径（M4E）→ `pipeline.stop()` → `runtime.handle_transcript("停")` → 清播报队列 + `sink.stop_all()` + `bank.stop(player)`；若 runtime stop 结果有错误（如播放器 stop 失败），M4E 逻辑把 service 标记 `halted=True` 并记录 `last_error`。

## 3. 测试（新增 21 项）

`tests/speech/test_tts_playback_stop.py`（15 项）：
- `OptInPlayer`：未 start 时 play 拒绝且不触达内层；`stop()` 始终可用；`start()` 后播放；`shutdown()` 解除武装且重复安全；内层 play/stop 异常传播与计时字段。
- `WinsoundPlayer`：`PlaySound` flags、`is_playing/last_path/play_calls/stop_calls`、缺失文件、播放/停止异常包装、重复 stop。
- `CachedPhraseBank`（真实 bank + fake 有状态播放器）：播放/停止、重复 stop、缓存 miss 双重 fail-closed、播放/停止异常包装与重试、并发 play/stop 串行化（3 play 线程 + 1 stop 线程，无异常、最终 `is_playing=False`）。
- `VoiceRuntime`（真实 bank + fake 播放器）：两条排队播报被 stop 清空（`queue_cleared=2`）后 `flush_announcements` 不播任何条目、播放器 play 调用不增加；播放中 stop 立即停播；缓存 miss → `CACHE_MISS` 且播放器调用 0；播放异常 → `PLAYBACK_ERROR` 且后续 stop 仍正常；stop 时 TTS 停失败 → `tts_stopped=False`、错误记录、`sink_stopped=True`、队列仍清空；并发 stop 两线程均 STOP 且各调用一次停止；并发 announce/stop 冒烟无异常。
- 接线：注入 `OptInPlayer(fake)` 验证未武装 fail-closed → `arm_player()` 后 PLAYED → `shutdown_player()` 后拒绝；默认构造 `wire_cached_voice_runtime` 得到未武装 `OptInPlayer`，播放被拒绝且 `play_calls==0`。

`tests/runtime/test_voice_service_tts.py`（6 项含参数化）：
- 服务正常流：澄清触发真实 bank 播报（fake 播放器进入 playing）→ `request_stop("user")` 后 `is_playing=False`、`player.stop_calls>=1`、pending=0、无新播报、`flush_announcements` 空。
- 服务空闲时入队两条 → `request_stop` 清空 pending（不开始任何播放）。
- 慢 ASR（blocking）期间 `request_stop`：停止后释放 ASR，迟到“顶给我”澄清不得触发播报（`play_calls==0`）、`dropped_late_results>=1`、halted=False。
- TTS stop 失败经服务路径 → `halted=True`、`last_error` 含 `player stop failed`、source 已关闭、sink 仍停止。
- `reason` 参数化（`user` / `context_exit`）下 TTS stop 语义一致。

验证：全量 `pytest` **534 passed, 2 skipped**；`ruff check .` **All checks passed**；`compileall` 退出码 0。既有 513 项测试全部保留通过。

## 4. 真实设备探测与基准

**运行命令（opt-in）：**

```powershell
.\.venv\Scripts\python.exe tools\voice_bench\run_tts_stop_bench.py --real-audio --trials 5
```

**环境探测（`probe`，本次实际运行）：**

- Windows 11（Python 3.12.16，`platform=Windows-11-10.0.26100-SP0`）；`winsound` 可用；`sounddevice 0.5.6` 可用，检测到 **13 个输出设备**，默认输出索引 4：`扬声器 (Realtek(R) Audio)`（MME）。
- SAPI 合成（`Microsoft Huihui Desktop`，volume=60）**可用**：4 句全部生成成功。
- 未加 `--real-audio` 的默认运行已验证：不触碰声卡，`real_player.used=false`，`real_audio_error="real audio not requested ..."`；fake 部分照常输出。

### 4.1 真实 SAPI 合成 / 缓存（临时目录，不入库）

| 指标 | 结果 |
|---|---|
| 合成句数 | 4（干得漂亮 / 请确认口令 / 当前只识别不执行 / 长句） |
| 合成耗时（单句，含 PowerShell/SAPI 启动） | p50 **944.881 ms**，p95 977.058 ms，mean 946.115 ms，min 912.547 ms，max 982.152 ms |
| 建库总墙钟 `build.wall_ms` | **3846.323 ms** |
| 清单重载 `manifest_reload_ms` | 13.319 ms |
| 冷解码 `prepare_playback` | p50 **1.022 ms**，p95 1.507 ms |
| 热解码（命中内存） | p50 **0.068 ms**，p95 0.126 ms |

说明：合成只在离线/预生成 cache 时发生，实时热路径不合成；以上耗时用于估算缓存预生成成本，不代表运行时延迟。

### 4.2 真实扬声器播放与停止延迟（`--real-audio`，本机默认输出）

播放器为 `OptInPlayer(WinsoundPlayer())`，显式 `arm_player()`；长句（约 6–7 s）播放 **150 ms** 后用真实 `VoiceRuntime.handle_transcript("停")` 停止，重复 5 trials：

| 指标（5/5 trials 成功） | 结果 |
|---|---|
| `tts_stopped` / `sink_stopped` | 5/5 全 True |
| **Win `PlaySound(None,0)` stop API 调用墙钟** | p50 **34.658 ms**，p95 **35.075 ms**，mean 33.770 ms，min 31.964 ms，max 35.142 ms |
| 完整 runtime 停止路径（清队列 + sink.stop + bank.stop + 播放器 stop） | p50 **34.771 ms**，p95 **35.195 ms**，mean 33.875 ms，min 32.066 ms，max 35.269 ms |
| 长句 `play_call`（异步 `PlaySound` 返回） | p50 0.182 ms，p95 0.196 ms |
| 停止后 `is_playing` 为 False | 5/5 |
| 停止期间新增 play 调用 | **0** |
| 停止后队列残留 `pending_after_stop` | **0** |
| 一次性的第一发 stop 观测 | 首句短播报播放 100 ms 后 stop API 187.39 ms（单次；后续稳态 32–35 ms），见限制 |

队列两条场景（真实播放器）：`enqueue_announcement("请确认口令")` + `enqueue_announcement("当前只识别不执行")` → 显式 `flush_announcements(max_items=1)` 播放第一条（真实 playing=True）→ 播 150 ms 后 `handle_transcript("停")`：

- `queue_cleared = 1`（清掉尚未播的第二条）、`pending_after_stop = 0`、`tts_stopped = True`、`is_playing` 变 False；
- 停止后 `flush_announcements` 得到 0 条、`play_calls` 增量为 **0**（后续条目不播）。

门控与收尾：

- 未 `start()` 时 `runtime.announce(...)` → `PLAYBACK_ERROR`，底层 `inner.play_calls == 0`、`rejected_by_gate == 1`（未触达硬件播放）。
- 结束后 `shutdown_player()`：`armed=False`、`is_playing=False`；之后 `bank.play_phrase(...)` 被门控拒绝且 `inner.play_calls` 不变（`post_shutdown_play_blocked=True`）。
- `silence_restored = True`（播放器停止、门控解除）；`human_hearing_verified = False`。

### 4.3 Fake 播放器（服务层，非硬件数值）

同一真实 SAPI 缓存 bank + `VoiceRuntime` + 内存 `_InspectPlayer`（不触发硬件）：

| 场景 | 结果 |
|---|---|
| 播放中 stop | `tts_stopped=True`、`sink_stopped=True`、`is_playing=False`、stop 调用 1 次、停止后 `flush` 0 条；runtime 停止路径 0.1145 ms（fake 内存播放器） |
| 两条排队后 stop | 入队 2 条均为 `queued`；stop `queue_cleared=2`、pending 0、播放器 play 调用增量 0、`flush` 后仍 0 条 |
| 缓存 miss | `CACHE_MISS`、`cache_hit=False`、`played=False`、播放器调用增量 0；直接 `bank.play_phrase` 抛 `TTSError("phrase not cached ... hot path refuses synthesis")` → `fail_closed=True` |
| 播放器 play 异常 | `PLAYBACK_ERROR`、`played=False`、`error="playback failed: fake player play failure"`、play 调用 0；随后 stop 仍 `tts_stopped=True`/`sink_stopped=True` |
| 播放器 stop 异常 | action `stop`、`sink_stopped=True`、`tts_stopped=False`、`errors=["tts_bank.stop: RuntimeError: fake player stop failure"]`、队列已清空 → `fail_closed=True` |
| 重复 stop | 两次均 `stop`、`tts_stopped=[True, True]`、play 调用无新增 |

**重要：** 4.3 的毫秒数（~0.04–0.11 ms）只是内存 fake 播放器的服务层编排开销，**不是**硬件数值；硬件相关结果只看 4.2（且仍只是 API 调用墙钟，不是物理静默时间）。

## 5. 限制与诚实说明

1. **不是物理静默/人耳验收**：4.2 测的是 `PlaySound(None,0)` 调用返回的墙钟以及停止路径返回时间；没有回环录音/声级计，也没有人耳听感结论。`human_hearing_verified=false`。
2. **真实麦克风仍未验证**：本任务只覆盖 TTS 合成/缓存/播放/停止；未采集麦克风，`real_microphone_verified=false`，不宣称 E6 音频门禁通过。
3. **默认输出设备**：`WinsoundPlayer` 使用系统默认输出（本次为 `扬声器 (Realtek(R) Audio)` MME）；不支持按设备选择/多设备路由。`sounddevice` 探测到 13 个输出仅作环境记录，未用于实际播放。
4. **首发 stop 暖机**：首次短句播放后 stop 观测到 187 ms，随后 5 trials 稳态 32–35 ms；可能来自首次 `PlaySound` 停止路径的初始化，未进一步归因。停止延迟存在一次性的暖机差异。
5. **`WinsoundPlayer.play` 异步**：`play_call_ms` 仅 API 返回（~0.2 ms 稳态），不代表声音开始时间；SAPI 合成耗时 ~0.9 s/句仅发生在离线缓存生成。
6. **停止临界区**：runtime 的 `RLock` 使播报/停止串行；`bank.stop` 期间若播放器 stop 阻塞，停止路径会等待该调用返回（实测 32–35 ms）。播放器 stop 失败时 `tts_stopped=False`、错误进入 `VoiceRuntimeResult.errors`；在服务路径会令 service `halted=True`，需人工/上层重建。
7. **停止后语义**：停止会清空停止前已入队的播报并且不开始新播报；停止之后由**新的**用户口令触发的播报仍可正常进行（这是设计行为）。
8. **基准为单次本机运行**（5 trials，CPU/Windows 单机），非多机/多设备统计；结果 JSON 已脱敏（无路径/用户名），但不含音频。

## 6. 下一步

1. 如需要“物理静默”证据，增加 opt-in 回环采集/声级阈值验证（仍属 PC 本地、非手机）。
2. 真实麦克风连续采集 + 噪声/距离条件下复测 E6；当前仍未通过。
3. 播放器设备选择/音量控制与真实 TTS 缓存预生成流程（离线）接入应用启动流程。
4. 评估首次 stop 暖机差异（187 ms）的原因并考虑预初始化。

## 7. 产物

- `src/qiuqiu/speech/tts_engine.py`（`OptInPlayer`、`WinsoundPlayer` 状态/异常封装、`CachedPhraseBank` 锁与 `stop_calls`）
- `src/qiuqiu/runtime/voice_loop.py`（`RLock` 串行化、`player` 属性）
- `src/qiuqiu/runtime/voice_wiring.py`（新增：`WiredVoice`、`wire_cached_voice_runtime`、`wire_voice_stream_service`）
- `tests/speech/test_tts_playback_stop.py`（新增 15 项）
- `tests/runtime/test_voice_service_tts.py`（新增 6 项含参数化）
- `tools/voice_bench/run_tts_stop_bench.py`（新增 opt-in 基准）
- `tools/voice_bench/results/tts_stop_bench.json`（新增，脱敏）
- `docs/workstreams/m4g-tts-playback-stop.md`（本文件）
