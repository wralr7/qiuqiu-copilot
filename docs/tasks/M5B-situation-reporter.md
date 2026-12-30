# M5B — 确定性局势播报器（WorldSnapshot → 中文只读建议）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

`commands.zh.yaml` 的 `report_situation` 要求基于最新有效 `WorldSnapshot` 简述自身、队友、可见敌人与危险区，过期/低置信必须报未知，不编造屏外信息；M6 的 observe→advise 也需要这一层。当前 M3M 只生成实体为空的页面级快照，尚未有确定性播报/建议生成器。本卡不产生任何控制动作、不调用 LLM、不伪造实体。

## 目标

1. 新增 `src/qiuqiu/planning/__init__.py` + `src/qiuqiu/planning/situation_report.py`（或等价新文件）：
   - `SituationReportConfig`：`max_age_ms`（默认 500，>=0）、`min_confidence`（默认 0.60）、可选 `position_space`（`"normalized_screen"`/`"pixels"`/`None`）及屏幕宽高（仅用于方向/距离换算；`None` 时禁止输出方向/距离）。非法配置显式拒绝。
   - `SituationReport`（frozen/Pydantic 均可）：`text`（中文确定性短句）、`status`（fresh/stale/unknown 等）、`facts`（结构化事实，如计数/最近距离/方向/忽略低置信数量）、`limitations`（明确“仅画面内可见实体/无屏外信息/方向为屏幕相对方向”等）和计数摘要。
   - 输入 `WorldSnapshot` + `now_ms`（以及可选配置）：先用 `WorldSnapshot.is_stale(now_ms,max_age_ms)`/内部年龄检查；`stale`、未来时间戳、`ui_state UNKNOWN`、低置信或快照 `confidence<min_confidence` → fail-closed 的 unknown/stale 文本（不声称任何实体/存活信息）。若快照为 accepted 页面但实体为空 → 如实说“未检测到可见实体”，不得假装存活/安全。
   - 仅统计 `confidence>=min_confidence` 且有 cell 的 own/teammate/enemy/spike/edible 实体；低于阈值的实体计入忽略数量、不纳入最近敌人/方向；不得凭 `entity_uid` 猜测赛季/内吐/身份；不得输出 UID/昵称。方向仅当 `position_space` 明确且坐标合法时，用自身可见 cell 与最近可见敌方 cell 的几何计算八方向屏幕相对方向与距离（写明非朝向/非屏外）；缺自身或位置非法则省略该事实并写 limitation，不能编造。
   - 播报文本模板保持确定性（同输入同输出），简洁中文，不调用 LLM/网络/设备；若快照有 `mode="unknown"`，文本要说明模式未知，不推断模式。可另提供 `report_from_observation`/`SituationReporter` 包装，但不得修改 `WorldSnapshot` 语义或产生任何动作。
2. 测试 `tests/planning/test_situation_report.py`：
   - fresh 已知快照的 counts/nearest enemy/八方向/距离（归一化与像素两种）；空实体不等于安全/存活；stale/future/超时边界（<=最大年龄接受、超 1ms 拒绝）、未知 UI、快照/实体低置信、忽略低置信计数、非法/缺失位置、mode unknown、UID 不泄漏、确定性文本、无网络/设备/LLM 导入（monkeypatch/ AST 断言）；全仓 1098+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m5b-situation-report.md`：API、字段/模板语义、几何/方向前提、fail-closed 表、与 `report_situation`/未来语音接线的边界（本卡不接 TTS/不改 intent 状态）。不提交音频/截图/模型/个人数据。

## 验收

- 只对新鲜已知快照生成确定性中文局势播报；stale/未知/低置信绝不编造实体/安全结论；方向/距离仅在显式坐标空间下计算。
- 无设备/网络/LLM/动作执行，测试/lint 通过并本地提交。

