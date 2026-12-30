# M6G — 手机 2712×1220 真实对局 HUD 分类器与门禁（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/手机/ADB/网络**；只读 ignored 手机 M6F 帧/H264（`D:\QiuQiuCopilot-wt-device\artifacts\m6f\`）做离线分析与基准，不提交原图/视频/个人数据；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6F 已在物理手机完成可逆清理与映射：原生屏幕 2712×1220（横屏 ROTATION_90）、ADB 截图 2712×1220、scrcpy video 2712×1224（上下各 2 行 padding，有效行 2..1221）；真实进入手机 `巨星大逃杀·经典` 100 人局，约 2941 帧录像（100.6s）含排队/加载/HUD/第 4 名结算，全程零游戏内输入。M6B HUD 分类器固定 1920×1080，手机帧全部拒绝 `unsupported_frame_geometry`，所以受控移动尚未执行。需要在手机几何上做独立、保守、可解释的 HUD/结算/非对局状态分类器与 gate。

## 目标

1. 新增 `src/qiuqiu/vision/phone_match_state.py`（或等价独立模块；不破坏现有 1920×1080 M6B 语义）：
   - 支持手机有效画面 `2712×1220`（并明确 scrcpy 原帧 2712×1224 的裁剪契约：裁掉上下各 2 行或调用方先裁；不得把 1200p/其他尺寸静默缩放）；`PhoneMatchUiState`（IN_MATCH_HUD/RESULT_OR_OVERLAY/LOADING_OR_MENU/UNKNOWN）；`PhoneMatchStateObservation`（timestamp/state/confidence/reason/特征摘要，无原图/UID/昵称/实体）；`PhoneMatchStateClassifier.observe(frame_bgr, timestamp_ms)`。
   - 规则基于真实手机帧分析：找出 HUD（例如安全区小地图/防护盾/麦克风/动作按钮等区域按 2712×1220 相对位置）、结算覆盖/稳定结算页、排队/加载页的可解释颜色/布局特征；阈值显式可配、非法帧/非 2712×1220/低置信/未知 fail-closed；不能把结算/加载/大厅误判为 IN_MATCH_HUD；门槛不少于 M6B 保守性。
   - `PhoneMatchStateGate`：support 显式 timestamp/显式观察 + 本地 now_ms/max_age（0<=age<=max_age 边界、未来/重复/时钟倒退/reason unsupported/low/unknown/not_hud 全 blocked），不缓存旧状态、不产生任何动作；allowed 仅 HUD 门信号。可提供 frame→observation 的便利入口但不依赖 M3J 页面分类器认 HUD。
2. 真实手机基准（ignored M6F 录像/截图）：
   - 读取 M6F ignored H264/frame 时间线（或截图/e7 关键帧），在全部可解码帧/分段上统计 HUD 接受率、result/other 误报 HUD 数（必须 0 或如实报告）、状态段边界/时间、置信度范围、observe p50/p95；至少验证手机 HUD 真实帧与结算块（第 4 名等）、队列/加载/大厅帧。输出脱敏聚合 JSON 到 `tools/vision_bench/results/phone_match_state_bench.json`（无路径/原图/个人数据）；若手机录像格式/帧数无法全量读取，先说明实际样本量与限制。
3. 测试 `tests/vision/test_phone_match_state.py`：配置/阈值/非法几何/非法 timestamp、HUD/result/queue/unknown 合成与实际帧正负例、置信度边界、gate 所有 blocked/fresh/stale/future/低置信/不支持帧/异常/无旧状态、无动作/AST 无设备网络；全仓 1250+ 测试通过；ruff 通过。
4. 文档 `docs/workstreams/m6g-phone-hud-gate.md`：手机 ROI/比例、规则阈值、真实 M6F 混淆/延迟表、与 emulator M6B 的区别、下一步设备接入前置（不直接改设备控制）；不提交原图/视频/模型/个人标识。

## 验收

- 手机真实帧上的 HUD/结算/非对局分类基准清楚，结算/非对局误报 HUD 受控（0 或明确说明）；gate fail-closed 无旧状态泄漏；无设备/网络/动作；测试/lint 通过并本地提交。
