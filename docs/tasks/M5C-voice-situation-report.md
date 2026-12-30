# M5C — `report_situation` 语音运行时接线（只读播报）

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音，**禁止访问手机/ADB/游戏**；只在 `src/qiuqiu/runtime/`、`src/qiuqiu/speech/`、测试、`tools/voice_bench/`、文档内改动，不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M5B 已实现 `qiuqiu.planning.SituationReporter`：只消费新鲜 `WorldSnapshot`，生成确定性中文只读播报；stale/unknown/低置信 fail-closed。M4D 的 `report_situation` 口令目前仍走 `VoiceRuntime` 的通用非可执行 INFO 回复（`decision.response_text`），没有接入真实快照；本卡让“报点/现在什么情况”在语音运行时中返回只读局势播报，仍不派发任何动作、不调用 LLM/网络。

## 目标

1. 扩展 `src/qiuqiu/runtime/voice_loop.py`（及必要小工具/文档，不改 M5B 模块语义）：
   - `VoiceRuntime` 增加可选注入（构造参数或 setter）`situation_provider: Callable[[], WorldSnapshot | None] | None` 与可选 `situation_config`（M5B 配置）；未注入时保持既有行为或返回明确的“无可用视觉快照，无法报点”只读回复（选择一种并写清）。
   - 当解析为 `report_situation` 的非 stop、非执行命令（`execution_status: planned` 仍保持，不升级为可执行动作）时：
     - 若注入 provider，调用它取得快照；非 None 则用 `SituationReporter` 以当前 `now_ms` 生成 `text` 作为 `text_response`，不伪造实体/不调用 LLM/网络；
     - provider 返回 None/抛异常 → 安全的只读“无法报点/视觉不可用”文本，不泄漏异常细节、不中断其它语音功能；
     - stale/unknown/低置信由 M5B reporter 负责生成 fail-closed 文本；不得把旧已知状态或 `decision.response_text` 当成实时局势。
   - 仅影响 `report_situation` 的 INFO 文本，不改变 stop 最高优先级/清队列/TTS stop、不派发 CommandEnvelope、不更改其它意图/研究态/确认门禁。TTS 动态文本如需播报，保持缓存 miss fail-closed（可只填 text_response 不再播固定旧句；不要联网合成）。
2. 测试 `tests/runtime/test_voice_situation_report.py`（fake provider/snapshot/sink/bank/player）：
   - fresh 有实体快照 → `VoiceAction.INFO`、text_response 等于 M5B deterministic text、无 dispatch、无旧 generic 文案；stale/future/unknown/low-confidence → 对应 fail-closed 文本；provider None/抛异常/非法返回 → 安全未知文本；stop 仍抢占停播/不走 provider 或异常前不污染；其他 intent/研究态/确认行为不变；缓存 miss 不联网/不伪造播报。
   - 保留全仓 1098+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m5c-voice-situation-report.md`：API/接线、文本来源、fail-closed 与限制（当前真实视觉仍无实体/模式；语音仍为合成/文本测试，真实麦克风 E6 阻塞；无控制动作）。不提交音频/模型/日志。

## 验收

- `report_situation` 在语音运行时中只读接上 M5B 播报器；stale/unknown/provider 失败均安全拒报，stop 仍最高优先级；无新增动作派发/网络/LLM。
- 全仓测试/lint 通过，本地提交并汇报。

