# M4E — 实时语音服务：后台采集线程、有界队列与抢占式停止

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `b796f31`
- **范围：** PC 端本地语音服务层；**未访问手机/ADB/游戏；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **数据性质：** 全部为合成 TTS 夹具 + 内存白噪声/静音间隔；无麦克风/声卡/音频硬件访问。**真实麦克风仍未验证**；真实 TTS 播报未验收。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 新服务 | `src/qiuqiu/runtime/voice_service.py` — `VoiceStreamService`（producer + worker 双 daemon 线程、有界队列、可抢占 `request_stop`、线程安全快照、上下文管理器） |
| 管线线程安全改造 | `src/qiuqiu/runtime/voice_pipeline.py` — `RLock` + `_preempt_event`；慢 ASR 在锁外执行；`stop()`/`_emergency_stop()` 可并发抢占；ASR 后若已停则返回 `stopped_before_decision` 且不调用 runtime（不派发） |
| 测试 | `tests/runtime/test_voice_service.py` **15 项**（fake 源/慢 ASR barrier/sink/TTS；并发/幂等/背压/异常/快照/参数校验） |
| 服务层基准 | `tools/voice_bench/run_service_bench.py` → `tools/voice_bench/results/service_bench.json`（脱敏） |
| 验证 | 全量 `pytest` 见第 11 节；全仓 `ruff check .` 通过 |
| 兼容性 | 既有 `VoicePipeline` 同步 API 语义不变；M4D 443 passed 基线保留 |

## 2. API

```python
class VoiceServiceState(str, Enum):
    IDLE, RUNNING, STOPPING, STOPPED

@dataclass(frozen=True)
class ServiceSnapshot:
    state, running, stopping, stopped, halted, stop_requested, stop_reason,
    received_chunks, processed_chunks, processed_segments, dispatched_commands,
    dropped_late_results, queue_depth, queue_peak, queue_capacity,
    last_error, source_closed, stop_duration_ms, worker_alive, producer_alive

class VoiceStreamService:
    def __init__(self, *, pipeline: VoicePipeline, source: AudioChunkSource,
                 queue_capacity: int = 16, overflow_policy: str = "block",
                 read_timeout_s: float = 0.1, check_source_drops: bool = True,
                 on_result: Callable[[PipelineResult], None] | None = None) -> None
    def start(self) -> None                  # IDLE -> RUNNING；RUNNING 幂等；STOPPING/STOPPED 抛 VoiceServiceError
    def request_stop(self, reason: str = "user") -> bool   # 任意线程；首个调用者 True，重复/并发 False
    def join(self, timeout: float | None = None) -> bool   # 等 producer/worker 退出
    def wait_stopped(self, timeout: float | None = None) -> bool
    def snapshot(self) -> ServiceSnapshot
    # 属性：state / halted / last_error / last_exception / stop_reason / pipeline_stop_result
    # 上下文管理器：__enter__ -> start()；__exit__ -> request_stop("context_exit") + join(5s)
```

- `AudioChunkSource`（`runtime_checkable` Protocol）：`read(timeout_s=...) -> AudioChunk | None`、`close()`；可选 `is_started`（实时源，`None` 表示读超时而非 EOF）与 `dropped_chunks`（源丢块计数）。
- `on_result` 仅对**未被停止丢弃**的 `PipelineResult` 回调（基准收集用）；回调异常按 worker 异常 fail-closed。
- 服务只负责采集/调度/停止编排，**不新增任何游戏动作/对局执行**；决策与派发仍由 `VoiceRuntime` / `CommandSink` 门禁控制。

## 3. 线程模型

| 线程 | 职责 |
|---|---|
| producer（daemon） | 循环 `source.read(timeout_s)`；校验 `AudioChunk`；把 `now_ms` 钳制为单调不减（`max(last_now, chunk.now_ms)`）；把块放入有界 `deque` + `Condition` 队列；满时按 overflow 策略阻塞或紧急停止。有限源 `read()` 返回 `None` 时标记 `_source_eof`；带 `is_started=True` 的实时源 `None` 视为超时继续轮询。每轮检查 `source.dropped_chunks` 是否增加（增加即 `source_dropped_chunks` fail-closed）。 |
| worker（daemon） | 从队列取块，顺序调用 `pipeline.feed(samples, sample_rate, now_ms)`；`feed` 返回后若停止已请求，把本次结果计入 `dropped_late_results` 并丢弃（不派发）；否则 `_handle_results` 处理：`result.error` → `pipeline_error`；`VoiceAction.ERROR` → `runtime_error`；`VoiceAction.DISPATCH` 计数；累计段数；调用 `on_result`。有限源 EOF 且队列排空后 `pipeline.flush()`，随后 `request_stop("source_exhausted")`。 |
| 任意线程（主线程/UI/测试） | `request_stop()` 立即置 `_preempt_event`/`_stop_event`、清队列、唤醒队列、调用 `pipeline.stop(now_ms)`（清 pending/VAD/历史 + runtime `停` 路径 → `sink.stop_all()`/TTS stop）、关闭 source；记录 `stop_duration_ms` 并转 `STOPPED`。 |

**慢 ASR 不阻塞停止的机制：**
1. `VoicePipeline._finalize_segment` 只在短锁内做状态检查/取 ASR 窗口；`asr.recognize_samples(...)` 与短文本 stop 复核均在**锁外**执行。
2. `VoicePipeline.stop()` 先 `_preempt_event.set()`，再拿锁清 pending/音频缓冲、调用 runtime `停`（sink/TTS stop）、关源。
3. ASR 返回后 worker 在锁内检查 `_stopped`/`_preempt_event`：若停止已发生，返回 `PipelineResult(error="stopped_before_decision", voice_result=None)`，**不调用 `runtime.handle_transcript`**；服务侧再将结果计入 `dropped_late_results` 丢弃。
4. 限制：runtime 的 `handle_transcript` 决策本身在管线锁内执行（毫秒级，非 ASR）；若停止恰在决策临界区内到达，会等该次决策完成再停手——停止后不会再开始新的决策/派发。

## 4. 停止时序与幂等

- `request_stop(reason)`：首个调用者 `True`；并发/重复调用 `False` 并等待 `_stop_done`（最多 5s；同线程重入直接返回 `False` 避免自锁）。`request_stop` 返回时 sink/TTS 已停、source 已关闭（或错误已记录）。
- 未启动（IDLE）可直接 stop → STOPPED；已停止后再次 `start()` 抛 `VoiceServiceError("cannot restart ...")`（需新建实例）；RUNNING 时 `start()` 幂等 no-op。
- 停止原因示例：`user`、`context_exit`、`source_exhausted`（有限源正常结束，`halted=False`）、`queue_overflow`、`source_dropped_chunks`、`source_error`、`pipeline_error`、`runtime_error`、`worker_error`。
- stop 路径自身错误（pipeline.stop 异常、`VoiceRuntime` stop 结果 errors（如 `sink.stop_all` 失败）、source.close 异常）→ 记录 `last_error`、`halted=True`、仍转 STOPPED。

## 5. 队列与背压（fail-closed）

| `overflow_policy` | 队列满时行为 | 是否丢音频 | 测试 |
|---|---|---|---|
| `"block"`（默认） | producer 在 `Condition` 上等待队列空间；`request_stop` 清队列并唤醒，等待循环退出。 | **不丢块**（背压）；生产者阻塞是有界的（队列容量固定） | `test_block_overflow_backpressure_never_drops_and_stop_wakes_producer` |
| `"emergency_stop"` | 满队列立即 `_fail("queue/source overflow", reason="queue_overflow")` → 停止 + 关源；不继续入队。 | 未入队块随停止丢弃；服务已进入紧急停止（sink/TTS 停），fail-closed | `test_emergency_stop_overflow_policy_stops_while_asr_blocked` |

- 源自身报告 `dropped_chunks` 增加（如 sounddevice 溢出计数）→ 无论哪种策略都 `source_dropped_chunks` fail-closed（不静默丢弃可能含 stop 的音频）。
- 有界队列容量 `queue_capacity>=1`；`queue_peak` 在快照中可见；服务不静默丢块，所有丢弃都有计数（`dropped_late_results`）或停止原因。

## 6. 异常与 fail-closed

| 异常点 | 行为 |
|---|---|
| source.read / 类型 / now_ms 非法 | producer `_fail`：`halted=True`、`last_error="source: ..."`、`last_exception`、`request_stop("source_error")`、关源、线程退出 |
| ASR 异常 | pipeline `_emergency_stop`（runtime 停 + 关源）标记 failed，返回 error 结果；worker `_handle_results` 见 `result.error` → `pipeline_error`、halted |
| VAD 异常 | pipeline `_emergency_stop` + failed，抛 `VoicePipelineError`；worker 捕获 → `pipeline_error`、halted |
| runtime 返回 `VoiceAction.ERROR` | `_fail("runtime error: ...", reason="runtime_error")`、halted；不派发不确定命令 |
| worker 未知异常 | `_fail("worker: ...", reason="worker_error")`、halted |
| 停止路径错误 | 计入 `errors` → `halted=True`、`last_error` |

所有异常路径均停 sink/TTS、关源、线程退出；`join`/`wait_stopped` 返回明确状态，错误可经 `snapshot()`/`last_error`/`last_exception` 查询。未派发任何不确定命令（`test_asr_exception_fails_closed_no_dispatch`、`test_vad_exception_fails_closed`、`test_runtime_error_result_halts_service`、`test_source_exception_fails_closed`）。

## 7. 测试覆盖（`tests/runtime/test_voice_service.py`，15 项）

- 正常有限流：3 块 → 1 段 → `VoiceAction.DISPATCH`（`switch_role_support`）；`source_exhausted`；`halted=False`；收/处理块数、段数、派发数、queue_peak、stop 时长、线程退出、`source.close_calls==1`、`sink.stop_calls>=1`、`bank.stop_calls>=1`。
- `start()` RUNNING 幂等 no-op（LiveSource）；已停止后不可重启。
- **慢 ASR barrier**：`request_stop()` 在 ASR 未返回时返回（`< 500ms` 断言），sink/TTS 停止时间早于 ASR 释放；释放后迟到 `"你辅助"` 结果被丢弃（`dropped_late_results>=1`），`sink.dispatched==[]`、`dispatched_commands==0`。
- block 背压：慢 ASR + 满队列时 producer 阻塞但不丢块；stop 唤醒 producer，已入队块总数守恒。
- emergency_stop 溢出：慢 ASR 阻塞时队列满触发 `queue_overflow`，sink/TTS 在 ASR 返回前停止，不派发。
- 源 `dropped_chunks` 增加：fail-closed（`source_dropped_chunks`、halted、关源）。
- 从未启动 stop、重复 stop（`False`）、并发 stop 单赢家且其它调用等待 stop 完成；`join` 等待线程退出。
- source / ASR / VAD / runtime 异常：halted、错误记录、关源、停 sink/TTS、无派发；VAD 异常在真实 `VoicePipeline` 路径下触发。
- stop 路径错误：`sink.stop_all` 失败 → runtime stop errors 汇入 → `halted=True`、`last_error` 含 `sink stop failed`、source 仍关闭。
- 上下文管理器 + 流中并发 `snapshot()` 无异常/状态一致；参数校验（非法容量/策略/timeout/回调/None）。

既有测试与 M4D 全量测试全部保留通过（见第 8 节）。

## 8. 基准（`tools/voice_bench/results/service_bench.json`）

**重要标注：** 本基准有两个不同性质的负载，数值不可混用：

- **抢占停止负载**：真实 Silero VAD + **fake 阻塞 ASR（`threading.Event` barrier，不是真实模型）** + 真实 `VoiceRuntime`/`IntentParser` + 记录型 sink/phrase-bank double（不走真实 TTS 合成/声卡播放）。
- **合成流负载**：M4D 的 SAPI 夹具 × 4 条件（相同种子）经服务队列喂入；默认 **fake 固定延迟 ASR（文本 `你辅助`，5ms；仅服务调度基准，不代表识别准确率）**；另有小规模 **真实 SenseVoiceSmall int8 ASR** 子集（2 个意图条目 × 4 条件 = 8 流）复核服务层真实模型路径。
- 全部为 CPU 本机单次运行，非真实麦克风、非真实 TTS 播报、无声卡；`real_microphone_verified: false`。

### 8.1 抢占停止（慢 ASR barrier，8 trials）

配置：`chunk_ms=20`（320 samples），`queue_capacity=16`，`overflow_policy="block"`，VAD 同 M4D（threshold 0.3 / min_silence 0.25s / min_speech 0.15s）。

| 指标 | 结果 |
|---|---|
| trials 完成 | 8/8 |
| 停止调用时 ASR 仍阻塞（未进入 `finished`） | **8/8** |
| `request_stop()` 返回时 ASR 仍未返回 | **8/8**（停止完成早于 ASR 释放） |
| `request_stop()` 调用墙钟 p50 / p95 / max | **0.296 / 0.554 / 0.648 ms** |
| 调用 `request_stop` → `sink.stop_all()` 已调用 p50 / p95 / max | **0.255 / 0.452 / 0.520 ms** |
| 调用 `request_stop` → TTS bank `stop()` 已调用 p50 / p95 / max | **0.256 / 0.456 / 0.524 ms** |
| 停止后派发数（释放 ASR 后统计） | **0** |
| 迟到结果丢弃数合计 | **8**（每 trial 1 条，全部 `dropped_late_results`） |
| halted trials | 0 |
| sink stop 调用 / TTS stop 调用合计 | 8 / 8 |

说明：上述毫秒数是**服务层调度/停止编排开销**（内存 double 的 sink/TTS），不含真实声卡/播放停止耗时；真实 TTS/音频设备未接入测试。

### 8.2 合成流·fake ASR 服务调度（152 流，明确 fake ASR）

| 指标 | 结果 |
|---|---|
| 流数 / 段数 | 152 / 152 |
| 块数（received / processed） | 19702 / 19702（无丢块） |
| 队列峰值 `queue_peak_max` | **16**（容量 16，block 背压在快速生产者下触发） |
| 错误结果 / halted 流 | **0 / 0** |
| 派发命令数 / sink 实际派发数 | 152 / 152（全部为 fake 文本 `你辅助` → `switch_role_support`） |
| **停止后 sink 派发数** | **0** |
| 迟到结果丢弃 | 0（正常 EOF 停止，无停止时在途结果） |
| 正常结束 `source_exhausted` / stopped_in_time / joined | 152 / 152 / 152 |
| 端到端 `e2e_latency_ms`（VAD ready→ASR→decision）p50 / p95 / max | 255.573 / 255.913 / 256.239 ms |
| 其中 `vad_lag_ms` p50 / p95 | 250.0 / 250.0 ms |
| 其中 `asr_ms` p50 / p95 | 5.391 / 5.685 ms（fake 5ms） |
| 其中 `decision_ms` p50 / p95 | 0.157 / 0.280 ms |
| 单流墙钟（start→stop 完成）p50 / p95 | 42.816 / 53.958 ms |
| 停止编排耗时 `stop_duration_ms` p50 / p95 | 0.158 / 0.251 ms |

解读：该 e2e 主要由 VAD 尾静音等待（250ms，Silero min_silence）主导，**不是真实识别延迟**；fake ASR 仅验证服务调度/队列/停止链路与开销，不冒充真实模型结果。

### 8.3 真实 ASR 小子集（SenseVoiceSmall int8，8 流）

条目：`stop__00`（停）与 `feed_all_to_player__00`（顶给我）× 4 条件；模型加载墙钟 3618 ms（只计一次）。

| 指标 | 结果 |
|---|---|
| 流数 / 段数 | 8 / 8 |
| 错误结果 / halted | 0 / 0 |
| 意图命中 | 7/8（87.5%） |
| stop | 4/4（含 short_gap `停停。` 折叠） |
| 高风险 feed_all | 4/4 全部确认门禁（`executable=False`、clarification；含 white_mid `顶给我→给我。` 未识别但不可执行） |
| 实际派发（sink） | 0（8 流均无派发：stop 停手 / 高风险需确认） |
| 停止后派发 | 0 |
| 停止原因 | `source_exhausted` × 8 |
| e2e p50 / p95 | 421.69 / 601.612 ms |
| ASR p50 / p95 | 187.773 / 370.331 ms |
| 单流墙钟 p50 / p95 | 229.837 / 417.769 ms |
| 队列峰值 | 16 |

剩余 1 条为 white_mid `顶给我→给我。`（未命中，但非执行、fail-closed）。该子集只覆盖 2 个意图条目，不代表 M4D 全量 152 流指标；全量仍以 M4D `pipeline_bench.json` 为准（stop 28/28、意图 144/152、高风险 40/40 fail-closed）。

## 9. 限制与未验收项

1. **真实麦克风未验证**：`SoundDeviceAudioSource` 仍只有 fake 单测；服务层基准用合成流，不是麦克风采集，不宣称 E6 音频门禁通过。
2. **真实 TTS 未验收**：基准用 cache-less phrase bank + 记录型 sink；停止耗时不含真实 TTS 合成/播放/声卡 stop 耗时；`on_result` 与播报完成回调未接真实播放器。
3. **停止 ≠ 等待 ASR 结束**：`request_stop()` 立即返回并停 sink/TTS/关源，但 worker 线程仍要等阻塞的 ASR 调用返回后才退出（`join` 会等待）；迟到结果不派发。真实 ASR 若不支持取消，后台线程可能滞留到模型返回。
4. **决策临界区**：`runtime.handle_transcript` 在管线锁内执行；停止恰逢决策时会等该次决策完成再停（毫秒级），之后不会开始新决策。
5. **源语义**：有限源 `None` = EOF；实时源需暴露 `is_started=True`（`SoundDeviceAudioSource` 已如此）。若注入源语义不符，服务可能提前 flush 或空转。
6. **`overflow_policy="block"`** 在慢 ASR 时会使 producer 阻塞（内存有界但采集端可能丢块，需源自身 `dropped_chunks` 可观测才会 fail-closed）；`emergency_stop` 策略则不阻塞但直接停手。
7. **服务层基准为单次本机运行**（Windows Python 3.12），未做多轮统计/不同 CPU 负载；毫秒级停止数值只代表本环境服务层编排开销。
8. 线程为 daemon，未提供进程级生命周期管理/持久化/日志落盘；未接入真实 `CommandSink`。

## 10. 下一步

1. 接入真实 `SoundDeviceAudioSource` 做 PC 麦克风连续采集验证（设备选择、回调溢出计数、长时间稳定性）。
2. 接入真实 TTS 缓存 bank/播放器，测量 `sink.stop_all`/TTS 真实停止延迟与播报完成回调。
3. 对真实 ASR 的取消/超时语义做评估（协作式取消或超时），降低停止后 worker 退出等待。
4. 在真实房间噪声/距离/口音条件下复测 stop 召回与误停率；在此之前保持 E6 真实麦克风门禁未通过。
5. 评估自适应 padding/复核策略降低 e2e（当前默认常驻 160ms padding + 短文本二次复核）。

## 11. 验证与产物

- 全量 `pytest`：**513 passed, 2 skipped**（其中本工作新增 `tests/runtime/test_voice_service.py` 15 项；其余为基线既有测试，含 M4D 的 443 项）。
- 全仓 `ruff check .`：**All checks passed**。
- `python -m compileall`：`src/qiuqiu/runtime`、`src/qiuqiu/speech`、`tools/voice_bench`、`tests/runtime` 退出码 0。
- 服务测试重复运行 5 轮均 15 passed（并发用例无抖动）。
- `service_bench.json` 已脱敏（无本机路径/用户名）；未提交模型、WAV/录音、日志或 `artifacts/`。
- 产物：
  - `src/qiuqiu/runtime/voice_service.py`（新增）
  - `src/qiuqiu/runtime/voice_pipeline.py`（线程安全改造，异步 ASR 锁外 + `_preempt_event`）
  - `tests/runtime/test_voice_service.py`（新增 15 项）
  - `tools/voice_bench/run_service_bench.py`、`tools/voice_bench/results/service_bench.json`（新增）
  - `docs/workstreams/m4e-voice-service.md`（本文件）
