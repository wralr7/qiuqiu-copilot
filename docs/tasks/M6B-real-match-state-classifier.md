# M6B — 真实对局状态分类器（离线，基于 M6A 真实帧）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只读 ignored M6A 真实帧作分析/基准，不提交原图/视频；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6A 已获首局真实对局（`极限大逃杀` 单人，`artifacts/m6a/run3/`，ignored）：1920×1080 H.264 1774 帧，其中 HUD 可见约 606 帧、约 20.6 s，包含入场前/匹配、HUD、结算覆盖、稳定结算页；原始帧/视频均不入库。下一步真实对局受控输入前，需要可靠的 **对局内 HUD / 结算页 / 非对局面** 状态门禁，防止在结算/加载/大厅发送游戏动作；分类器只能保守输出，未知即拒。

## 目标

1. 新增 `src/qiuqiu/vision/match_state.py`（或等价独立文件）：
   - `MatchUiState`（至少 `IN_MATCH_HUD`、`RESULT_OR_OVERLAY`、`LOADING_OR_MENU`/`OTHER`、`UNKNOWN`）与 `MatchStateObservation`（timestamp、state、confidence、evidence/feature 摘要；不返回原图、不输出 UID/昵称）。
   - `ConservativeMatchStateClassifier.observe(frame_bgr, timestamp_ms)`：只依赖 1920×1080 / 0 旋转 E0 画面，优先用可解释的固定 HUD 区域颜色/布局特征（如右上安全区小地图绿色边框、左上防护盾/麦克风区、右下动作按钮、结算面板/段位积分布局等；由实际 M6A 帧分析确定，不能靠猜）。`UNKNOWN`/低置信/分辨率不符/非法帧必须 fail-closed，不能把结算页/大厅/加载误判为 `IN_MATCH_HUD`；置信度阈值显式可配。
   - `MatchStateGate`/adapter：只消费 M3J/M3Q 的 accepted `LiveVisionFrameResult`/`ScreenObservation` 或显式时间戳；`IN_MATCH_HUD` 也须 fresh；任何 rejected/stale/unknown/低置信输出 `UNKNOWN`/blocked，**不产生任何动作**。
2. 以 ignored M6A run3 H.264/帧做离线基准（如可读）：
   - 至少对 606 个 HUD 帧与结算/入场前/匹配/其他页面帧验证：HUD 接受率、result/other 误报为 IN_MATCH_HUD 必须为 0 或如实报告；输出脱敏汇总 JSON 到 `tools/vision_bench/results/`（或 `artifacts` ignored？可提交聚合 JSON，不能含原图/路径），记录规则/阈值、帧数、混淆/拒绝原因；若规则不够可靠，保持保守并报告限制，不要硬凑 100%。
   - 样本只有 1 局短局，不能宣称泛化到其他模式/皮肤/主题；文档明确。
3. 测试 `tests/vision/test_match_state.py`：合成/真实帧（若存在则条件 skip）正负例、HUD vs result 混淆、合法/非法帧、阈值边界、timestamp、gate/fresh/stale/rejected/unknown 全 fail-closed、无设备/网络/原图返回；全仓 1145+ 测试通过；ruff 通过。
4. 文档 `docs/workstreams/m6b-match-state-classifier.md`：特征/规则、阈值、基准表、失败模式、为何下一步设备安全门可接入；不提交截图/视频/模型/个人数据。

## 验收

- 有真实 M6A 帧上的保守状态分类基准（HUD/result/非对局不混报，误报清楚）；gate 无 stale/unknown 放行。
- 无设备/网络/动作执行；测试/lint 通过并本地提交。
