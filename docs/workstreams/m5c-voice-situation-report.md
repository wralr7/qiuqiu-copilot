# M5C — `report_situation` 语音运行时接线（只读播报）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `030cd4e`
- **范围：** PC 本地语音运行时只读接线；**未访问手机/ADB/游戏；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **性质：** 纯离线确定性文本播报接线；无 LLM、无网络、无设备、无任何动作派发。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 运行时注入 | `VoiceRuntime` 新增可选构造参数 `situation_provider`（可调用，返回 `WorldSnapshot` 或 `None`）与 `situation_config`（M5B `SituationReportConfig`）；只读属性 `situation_provider` / `situation_config` |
| 文本来源 | 注入 provider 返回 `WorldSnapshot` 时，用 M5B `SituationReporter(config).report(snapshot, now_ms).text` 作为 `VoiceRuntimeResult.text_response`（`now_ms` 为本次口令的运行时时间） |
| 安全拒报 | provider 缺失/返回 `None`/抛异常/返回非 `WorldSnapshot`，以及 reporter 异常/空文本，均返回固定只读中文“无法报点/视觉快照不可用”文本，不泄漏异常细节 |
| stale/unknown/低置信 | 全部由 M5B `report_situation` 生成 fail-closed 文本（过期/未来时间/界面未知/低置信），不把旧状态或 `decision.response_text` 当实时局势 |
| 动作/门禁 | `report_situation` 仍 `execution_status=planned`、`executable=False`、`VoiceAction.INFO`、`envelope=None`、不 `dispatch`、不 `stop_all` |
| stop 优先级 | stop 判定在 report 分支之前；stop 不走 provider，仍清空播报队列并停止 sink/TTS（原语义不变） |
| TTS | `report_situation` 返回 `announcement=None`：不播固定旧句“当前只识别不执行”，不合成动态文本（缓存 miss fail-closed）；其它意图/澄清/研究态播报不变 |
| 测试 | `tests/runtime/test_voice_situation_report.py` **20 项**（含 pipeline 流式接线 1 项） |
| 验证 | 全量 `pytest` **1147 passed**（快进基线 1127 + 20）；全仓 `ruff check .` **All checks passed**；compileall 退出码 0 |

## 2. API 与接线

```python
from qiuqiu.planning.situation_report import SituationReportConfig
from qiuqiu.runtime.voice_loop import VoiceRuntime

runtime = VoiceRuntime(
    tts_bank=bank,
    sink=sink,
    parser=parser,
    player=player,
    # 可选；None 时 report_situation 返回“未接入视觉快照，无法报点。”
    situation_provider=lambda: latest_snapshot,   # () -> WorldSnapshot | None
    situation_config=SituationReportConfig(       # 可选；M5B 配置
        max_age_ms=500,
        min_confidence=0.60,
        position_space=PositionSpace.NORMALIZED_SCREEN,
        screen_width=1920,
        screen_height=1080,
    ),
)
```

- 构造时即校验：`situation_provider` 非 callable 抛 `TypeError`；`situation_config` 非 `SituationReportConfig|None` 由 M5B `SituationReporter` 抛 `TypeError`；配置数值约束沿用 M5B（`max_age_ms>=0`、`0<=min_confidence<=1` 等）。
- 调用方也可通过现有 `VoiceStreamService` / `VoicePipeline` 的 `runtime` 路径接入；pipeline 调用 `runtime.handle_transcript(asr_text, decision_now_ms)`，`decision_now_ms` 随每次口令传入。
- provider 在 `VoiceRuntime` 的 `RLock` 内同步调用；应只做快速本地快照读取，不联网、不阻塞。

## 3. `report_situation` 路由与文本来源

`IntentParser` 解析 `report_situation`（别名：报点 / 现在什么情况 / 周围有人吗 / 报情况；`execution_status: planned`，`confirmation_required: false`）→ `decision.status=MATCHED`、`decision.executable=False`。`_handle_text` 在 stop 与 dispatch 判定之后、通用非执行 INFO 分支之前增加：

```python
if decision.status is IntentStatus.MATCHED:
    if decision.intent_id == "report_situation" and not decision.executable:
        return self._handle_situation_report(raw_text, decision, now, asr_result)
    # 其它 research-only / planned 意图保持原 INFO + “当前只识别不执行” 播报
```

`_handle_situation_report` 返回 `VoiceAction.INFO`、`text_response=_situation_text(now_ms)`、`announcement=None`、`decision` 原样（不改 `executable`/`execution_status`/`reason`）、`envelope=None`、`asr` 原样；不调用 `sink`、不调用 `tts_bank`、不触碰 `decision.response_text`。

`_situation_text(now_ms)` 分支：

| 情形 | `text_response` |
|---|---|
| 未注入 provider | `未接入视觉快照，无法报点。` |
| provider 返回 `None` | `无可用视觉快照，无法报点。` |
| provider 抛异常 | `视觉快照不可用，无法报点。`（异常类型/消息不进入文本） |
| provider 返回非 `WorldSnapshot` | `视觉快照无效，无法报点。` |
| reporter 抛异常或返回空白文本 | `无法生成局势播报，请稍后再试。` |
| provider 返回快照且 M5B fresh | `SituationReporter(config).report(snapshot, now_ms).text`（确定性格中文只读局势文本） |
| 快照 stale 标记/未来时间/超过 `max_age_ms` | M5B fail-closed 文本（“当前局势已过期/未知…无法确认可见实体、存活或安全状态。”） |
| 界面状态未知 / 快照置信度低于阈值 | M5B fail-closed 文本（“界面状态未知…” / “快照置信度低于阈值0.60…”） |

- M5B 的 `text` 只基于可见实体与阈值（不输出 UID/昵称/屏外信息）；stale/unknown/低置信时 `facts` 不给出实体计数，文本不包含“画面内可见：”之类的计数断言。
- 未注入 provider 时选择明确返回“未接入视觉快照，无法报点。”，不退回 generic 文案，也不伪造任何状态。

## 4. 安全不变量

1. **stop 最高优先级**：`decision.is_stop` 在 `_handle_text` 最先处理；stop 不调用 `situation_provider`，仍清空播报队列、调用 `sink.stop_all()` 与 `tts_bank.stop(player)`（两者都尝试、异常记录）。测试覆盖 `停/取消/别动` 且 provider 调用计数为 0。
2. **只读无动作**：`report_situation` 返回 `envelope=None`，`sink.dispatched==[]`，`sink.stop_calls==0`；不升级为可执行（`decision.executable is False`，`execution_status=="planned"`）。
3. **无 LLM/网络/设备**：该路径仅调用注入 provider 与 M5B 纯函数；无 socket/LLM/ADB/音频设备调用。
4. **其它行为不变**：clarification（如 `全喂我`）、research-only INFO（如 `中吐`）、角色切换 dispatch（如 `你辅助`）的判定、播报与门禁不变；重复折叠/确认门禁不变。
5. **TTS 不伪造**：`report_situation` 不再播固定旧句（避免把“当前只识别不执行”误当报告），也不对动态文本合成；`announcement=None`。其它意图的公告仍走 cache-only，缓存 miss 返回 `CACHE_MISS` 且不合成/不联网。
6. **不泄漏异常**：provider/reporter 异常只返回固定安全文本；测试断言异常消息与 token 不出现在 `text_response`。
7. **线程安全**：沿用 `VoiceRuntime` 的 `RLock`（整句路由/播报/停止串行）。

## 5. 测试（`tests/runtime/test_voice_situation_report.py`，20 项）

- **fresh 与别名**：`报点/现在什么情况/周围有人吗/报情况` → `INFO`，`text_response == SituationReporter(cfg).report(snapshot, now).text`（含 `模式：巨星大逃杀`、`不能据此判定存活或安全`），无 dispatch/stop_all/announcement/bank/player 调用；provider 调用 1 次。
- **now_ms 传入**：同一快照在 `now=1200` 得到 fresh 文本、`now=1600` 得到 M5B 过期文本（`max_age_ms=500`），证明使用本次 `now_ms`。
- **provider 不可用/异常/非法返回**：缺失、`None`、抛 `RuntimeError("secret-token-xyz ...")`、`object()/dict/str` 全部安全文本、无异常细节、无派发；provider 恢复后下一次 `报点` 恢复正常 fresh 文本。
- **reporter 异常**：monkeypatch 抛异常 → 固定安全文本，无泄漏。
- **stale/future/age/low-confidence/unknown-UI**：四种与 M5B `SituationReporter` 输出的文本逐字一致；不含实体计数断言、无派发、`executable=False`。
- **空实体 fresh 快照**：`画面内未检测到可见实体`、`模式未知`，诚实只读。
- **stop 优先级**：`停/取消/别动` 均 `STOP`，`queue_cleared=2`、pending 0、sink/tts 停止、provider 调用 0、无派发。
- **其它意图不变**：`全喂我` → CLARIFICATION + “请确认口令”播报；`中吐` → INFO + “当前只识别不执行”播报；`你辅助` → DISPATCH；之后 `报点` 才调用 provider。
- **不触达缓存/TTS/decision.response_text**：报告路径 `bank.get_calls==[]`、`bank.play_calls==[]`、`player.played==[]`、`announcement is None`，`text_response != decision.response_text`。
- **构造参数校验**：非 callable provider/非 config 抛 `TypeError`；`situation_provider`/`situation_config` 属性可用。
- **VoicePipeline 流式接线**：fake VAD + fake ASR(“报点”) → `PipelineResult.voice_result` 为 `INFO`，`text_response` 等于 M5B 文本，`announcement=None`、无派发、无 bank/player 调用、`asr.calls==1`、`error=None`。

**验证：** 全量 `pytest` **1147 passed**（快进基线 1127 + 本工作 20；快进后主线引入的 vision 测试需要 `requirements-vision.txt` 中 `av==19.1.0`，已在本地 `.venv` 安装，未改仓库依赖文件）；全仓 `ruff check .` **All checks passed**；`compileall` 退出码 0。

## 6. 限制与下一步

1. **真实视觉仍无实体/模式数据**：当前没有生产 provider 接入；未注入时明确返回“未接入视觉快照，无法报点。”。M5B 的可见实体/模式仍取决于后续真实 `WorldSnapshot` 来源，未验证实时视觉实体识别。
2. **语音输出仅为 `text_response`**：`report_situation` 不播动态 TTS（避免动态合成/联网/缓存 miss 风险）；如需语音播报，应离线预生成/缓存安全固定句或另立缓存策略，当前不宣称真实 TTS 播报。
3. **真实麦克风 E6 仍阻塞**（M4I 结论）：本任务为文本/确定性测试与 fake 输入，未做真实声学验证；`human_hearing_verified=false`。
4. **无任何控制动作**：`report_situation` 只读；不派发 `CommandEnvelope`、不改变 `execution_status=planned` 与非执行门禁；不涉及游戏/手机/ADB。
5. provider 在 runtime 锁内同步调用，需保持快速本地读取；若未来 provider 阻塞，应评估异步快照缓存或超时策略（当前不引入线程/网络）。
6. stale/future/unknown/低置信的判定与文本完全复用 M5B `SituationReporter`，本次未修改 M5B 语义。

## 7. 产物

- `src/qiuqiu/runtime/voice_loop.py`（`situation_provider`/`situation_config`、`_handle_situation_report`、`_situation_text`、安全拒报常量、文档）
- `tests/runtime/test_voice_situation_report.py`（新增 20 项）
- `docs/workstreams/m5c-voice-situation-report.md`（本文件）
