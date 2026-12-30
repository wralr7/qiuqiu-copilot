# M6J — 手机死亡/复活/观战覆盖层门禁修复（P0）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/手机/ADB/网络**；只读 ignored M6I/M6F 手机帧做离线分析，不提交原图/视频/个人标识。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景（真实失败证据）

M6I 手机经典模式首次 HUD-gated 基础控制：
- run1 存活时 9/9 门禁 allowed（conf~0.734–0.736，age≤53.9ms），(1356,878)→(1844,878) 拖动有动态摇杆并实测角色右移约 24px；
- 两名 runner 之间角色被淘汰；run2 输入前画面已显示“复活倒计时 00:10 / 再过 2 分 11 秒后死亡”（ignored `D:\QiuQiuCopilot-wt-device\artifacts\m6i\`），但 M6G `PhoneMatchStateClassifier` 仍将 16/16 帧判为 `IN_MATCH_HUD` conf~0.740–0.742 → 门禁 allowed，导致两次输入发生在死亡/观战状态。**必须先把死亡/复活/观战覆盖层 fail-closed 阻断，不能只靠 HUD 颜色特征放行。**

## 目标

1. 用 ignored M6I run2/run1 帧（及 M6F 手机录像）分析死亡/复活倒计时/观战覆盖层与正常 HUD 的稳定可解释差异（颜色/区域/布局/暗化/中央面板/倒计时元素等；不依赖 OCR 也可，若做固定模板/形状阈值须可复核）。扩展 `src/qiuqiu/vision/phone_match_state.py`：
   - 新增明确状态（如 `REVIVE_OR_DEAD_OVERLAY`）或将其可靠归入非 HUD（`RESULT_OR_OVERLAY`/`UNKNOWN` 均可，但必须 `PhoneMatchStateGate.allowed=False`）；在规则优先级中**先判死亡/复活/观战覆盖层再判 HUD**，避免原 HUD 边框仍存在导致误放行；
   - 保持对正常手机 HUD 的既有识别（M6F 2941 帧 HUD 2649 正常接受、M6I run1 存活帧仍 accepted），不破坏既有本机 M6B/其他门禁；非法几何/低置信/未知 fail-closed；不缓存旧状态/不产生动作；`allowed` 仅 HUD 门信号。
2. 离线基准回归（脱敏 JSON 更新或新增 `phone_death_overlay_bench.json`）：
   - M6I run2 的死亡/复活/观战帧全部 blocked（HUD 误报 0）；M6I run1 存活 HUD 接受率按真实标签列出；M6F 手机经典录像 2941 帧复测 HUD/other 混淆是否保持（HUD 2649 接受、非 HUD 误报 0，若因新增规则有变化如实记录）。列出规则阈值/特征值/边界帧/延迟；无原图/路径。
3. 测试 `tests/vision/test_phone_match_state.py` 扩展或新增 `test_phone_death_overlay.py`：合成/真实 run2 帧负例、正常 HUD 正例、gate 拒绝死亡/复活/观战、优先级/置信度/几何/异常/无动作/AST 无设备；全仓既有测试通过；ruff 通过。
4. 文档 `docs/workstreams/m6j-phone-death-overlay-gate.md`：失败根因（为什么原 5 项 HUD 特征在死亡覆盖层仍满足）、新增特征/阈值、真实回归表、限制（单局/单皮肤/覆盖层变体）与后续手机复测前置。**不要放宽原有 500ms/0.60 或几何门禁。**

## 验收

- M6I run2 死亡/复活/观战帧被 100% 阻断（HUD false positive 0），正常存活 HUD 不受破坏；门禁无状态缓存/无动作；测试/ruff 通过并本地提交。
