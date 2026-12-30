# M6J — 手机死亡/复活/观战覆盖层门禁修复（P0）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`149d6b8`。
- 范围：**离线**只读分析 ignored M6I/M6F 手机帧/截图与 H264；**未访问设备/手机/ADB/网络、未调用 LLM、未发送任何输入、未提交原图/视频/模型/个人标识**。
- 变更：
  - `src/qiuqiu/vision/phone_match_state.py`：新增 `REVIVE_OR_DEAD_OVERLAY` 状态/`revive_or_dead_overlay_matched` 原因、3 个可配阈值、2 个 ROI 特征，并置于所有规则之前（先于 HUD / result）。
  - `tools/vision_bench/run_phone_match_state_bench.py` + `tools/vision_bench/results/phone_match_state_bench.json`：M6F 2941 帧重测并修正截图 05–07 标签（原 M6G 误标 HUD → 实际复活覆盖层）。
  - 新增 `tools/vision_bench/run_phone_death_overlay_bench.py`、脱敏 `tools/vision_bench/results/phone_death_overlay_bench.json`、`tests/vision/test_phone_death_overlay.py`（13 项）、本文件。
  - `tests/vision/test_phone_match_state.py`：更新 M6F 基准/截图期望（05–07 改复活覆盖层；HUD 截图 4/4）。
  - 未改动 M6B/M6C/M6H/M3 门禁或设备代码；**未放宽 500ms / 0.60 / 2712×1220 几何门禁**；`PhoneMatchStateGate` 对所有非 `IN_MATCH_HUD` 状态仍 blocked、observation=None、无缓存、无动作。

## 1. P0 失败根因

M6I 手机经典模式首次 HUD-gated 基础控制中：

- `run1`（角色存活）：57 帧 / 9 次 gate 全部 `allowed=True`、`IN_MATCH_HUD`，conf 0.73384–0.735758，max frame age 53.88ms；拖动真实右移约 24px。
- 两名 runner 之间角色被淘汰；`run2` 输入前画面已为**复活倒计时覆盖层**（“复活倒计时 00:10 / 再过2分11秒后死亡,将不能复活”），旧 M6G 分类器仍 16/16 帧判 `IN_MATCH_HUD`（conf 0.740–0.742）并放行 2 次拖动（无摇杆响应、无角色移动）。
- 根因：M6G 的 5 项 HUD 特征（小地图绿框/暗绿内区/左上护盾/麦克风/右上剩余人数）在死亡/观战覆盖层中**仍绘制在 HUD 上方或背景中**；`run2` 首帧证据 `minimap_green_fraction=0.0301`、`minimap_dark_green_fraction=0.0794`、`shield_white_fraction=0.0581`、`mic_white_fraction=0.0964`、`remain_white_fraction=0.0858` 全部满足旧 HUD 阈值，而旧规则没有死亡/复活/观战覆盖层分支，因此先判 HUD 时直接放行（P0）。

## 2. 新增状态、特征与规则

### 2.1 状态/原因/配置

- 新状态：`PhoneMatchUiState.REVIVE_OR_DEAD_OVERLAY = "revive_or_dead_overlay"`。
- 新原因：`PhoneMatchStateReason.REVIVE_OR_DEAD_OVERLAY_MATCHED = "revive_or_dead_overlay_matched"`。
- `PhoneMatchStateConfig` 新增（全部 `[0,1]` 可配、frozen、extra=forbid、允许范围校验沿用）：
  - `min_revive_title_green = 0.006`
  - `min_revive_subtext_white = 0.02`
  - `max_revive_bright_green = 0.48`（负向护栏，排除整屏亮绿队列页）

### 2.2 新特征/ROI（有效画面 2712×1220，`(x0,x1,y0,y1)`）

| 特征 | ROI | 掩码 |
|---|---|---|
| `revive_title_green_fraction` | `(400, 2100, 120, 480)` | `g>=150 & (g-r)>=70 & (g-b)>=60`（亮绿标题：“复活倒计时 00:XX”/“可以复活了”） |
| `revive_subtext_white_fraction` | `(900, 1900, 330, 410)` | `b,g,r>=200`（白字副标题：“再过…后死亡,将不能复活”等） |

规则优先级（`PhoneMatchStateClassifier.observe`）：

1. **REVIVE_OR_DEAD_OVERLAY**：`revive_title_green >= 0.006` 且 `revive_subtext_white >= 0.02` 且 `full_bright_green < 0.48`（负向护栏避免全屏亮绿队列页被误判）→ `reason=revive_or_dead_overlay_matched`，`margin=min(green/0.006, sub/0.02)`。
2. RESULT_OR_OVERLAY（既有：蓝面板+白标题+名次亮字）。
3. IN_MATCH_HUD（既有 5 项：小地图绿/暗绿/护盾/麦克风/剩余人数，阈值不变）。
4. LOADING_OR_MENU（亮绿队列）。
5. LOADING_OR_MENU（深色加载 + 护栏）。
6. 否则 UNKNOWN。

置信度沿用 `1 - 0.5/margin`（round 6），默认 `min_confidence=0.60` 不变；恰阈值 `margin=1` → 0.5 被拒为 `UNKNOWN`/`low_confidence` + `candidate_state=revive_or_dead_overlay`；`min_confidence=0.5` 才接受边界。几何/裁剪（2712×1220 有效、2712×1224 原帧 rows `[2,1222)`）与时间戳/门禁规则全部不变；`PhoneMatchStateGate` 见 `REVIVE_OR_DEAD_OVERLAY`（非 HUD）即 blocked `not_in_match_hud`、`observation=None`、无旧状态缓存、无动作。

### 2.3 为什么可靠分离（真实特征分布）

- **M6I run2（105 帧全部死亡/复活/观战覆盖层）**：`revive_title_green` 0.0216–0.0335（mean 0.0233），`revive_subtext_white` 0.0491–0.0586（mean 0.0548）；新规则 margin 最小 2.45 → conf 0.79623–0.82942，全部匹配 `revive_or_dead_overlay_matched`。
- **M6I run1（57 帧正常存活 HUD）**：`revive_title_green` 0.0003–0.0006，`revive_subtext_white` 0–0.0001；不可能触发（阈值 0.006/0.02）。
- **M6F 视频 2941 帧**：HUD 段 2649 帧 `revive_title_green` max 0.00164（`revive_subtext_white` 虽个别帧可达 0.32064，但绿字远低于阈值），无任何 HUD 帧被误判为复活；队列阶段 110 帧的亮绿+白字满足原合取，但 `full_bright_green` 0.78–0.94 ≥ 0.48 护栏，全部保持 `LOADING_OR_MENU`。
- **M6F 截图复核实测**：05 `revive_title_green=0.02086 / sub=0.0596`，06 `0.01479 / 0.0612`，07 `0.00988 / 0.0763`（危险区红字叠加仍命中绿字）→ 全部 `revive_or_dead_overlay`，conf 0.832144/0.797105/0.696378；04 及之前 HUD `0.0001–0.00128`。

## 3. 真实回归结果（脱敏 `phone_death_overlay_bench.json`）

复现（离线；先重跑 M6F 2941 帧基准，再跑 M6J 基准）：

```powershell
.venv\Scripts\python.exe tools\vision_bench\run_phone_match_state_bench.py
.venv\Scripts\python.exe tools\vision_bench\run_phone_death_overlay_bench.py
```

### 3.1 M6I run1（存活 HUD，57 帧 H264 + 5 张保存帧）

| 项目 | 结果 |
|---|---|
| 帧数 / 时长 | 57 帧 / 1865.719ms（PTS 跨度） |
| 分类 | `in_match_hud=57`、`revive_or_dead_overlay=0`、`unknown=0` |
| Gate | `allowed=57/57`，`blocked=0` |
| 置信度 | min 0.73384 / mean 0.735014 / max 0.735758 |
| 保存帧 | 5/5 HUD accepted，gate allowed=5，HUD missed=0 |
| 分段 | `in_match_hud [0,57)`（单段） |
| 延迟（离线 observe_video_frame） | min 19.634ms / p50 27.424ms / p95 30.29ms / max 32.369ms / mean 26.811ms |

### 3.2 M6I run2（死亡/复活/观战覆盖层，105 帧 H264 + 9 张保存帧）

| 项目 | 结果 |
|---|---|
| 帧数 / 时长 | 105 帧 / 3509.019ms（PTS 跨度） |
| 分类 | `revive_or_dead_overlay=105`、`in_match_hud=0`（**HUD 误报 0**）、`unknown=0` |
| Gate | `allowed=0/105`，`blocked=105/105`，全部 `reason=not_in_match_hud`，observation=None |
| 置信度 | min 0.79623 / mean 0.817349 / max 0.829424 |
| 复活特征 | green 0.0216–0.0335（mean 0.023318）；subtext 0.0491–0.0586（mean 0.054837） |
| 保存帧 | 9/9 revive，gate allowed=0，HUD 误报 0 |
| 分段 | `revive_or_dead_overlay [0,105)`（单段，reason `revive_or_dead_overlay_matched`） |
| 延迟 | min 16.296ms / p50 26.26ms / p95 33.885ms / max 43.544ms / mean 26.724ms |

### 3.3 M6I post 帧（淘汰后 7 张截图）

- 01–04（复活倒计时 00:01 / 可以复活了 / 立即复活）：4/4 `revive_or_dead_overlay`，gate allowed 0；
- obs_05（结算蓝面板过渡）：`unknown`（非 HUD，blocked，不强行当 result）；
- obs_06/obs_07（第 20 名结算覆盖）：`result_or_overlay` 2/2，gate allowed 0；
- 合计：7 张全部非 HUD，**HUD 误报 0**，`gate_allowed_total=0`。

### 3.4 M6F 2941 帧视频回归（`phone_match_state_bench.json` 重生成）

| 阶段 | 帧数 | 预测 | 误报 HUD |
|---|---:|---|---:|
| lobby_menu | 66 | unknown 66 | 0 |
| intro_transition | 8 | unknown 8 | 0 |
| queue_matching | 207 | loading_or_menu 207 | 0 |
| loading_dark | 11 | loading_or_menu 11 | 0 |
| hud | 2649 | in_match_hud 2649（**revive_or_dead_overlay 0**） | 0 |
| **合计** | **2941** | HUD 2649 / loading 218 / unknown 74 / result 0 / revive 0 | **0** |

- HUD 接受率保持 **2649/2649 = 100%**；非 HUD 292 帧误报 HUD **0**；视频预测段边界保持 UNKNOWN `[0,74)` → LOADING_OR_MENU `[74,292)` → IN_MATCH_HUD `[292,2941)`；延迟（该次重生成）p50 21.388ms / p95 31.868ms（本机单次，非实时保证）。
- 注意：M6F 截图 05–07 此前被 M6G 审计误标为 HUD（仅因“可以复活了”文字当时未被纳入规则）；M6J 已修正为 revive 覆盖层并重做基准。

### 3.5 M6F 截图重新审计（9 张 `classic_observe`）

| 别名/截图 | 新标签 | 预测 | gate |
|---|---|---|---|
| 00 队列匹配 | queue_matching | `loading_or_menu` | blocked |
| 01–04（HUD/危险区提示） | hud | `in_match_hud` 4/4 | allowed 4/4 |
| 05_after_recording（复活倒计时 00:07） | revive_overlay_countdown | `revive_or_dead_overlay` | blocked |
| 06_result_check（可以复活了） | revive_overlay_ready | `revive_or_dead_overlay` | blocked |
| 07_final_result（可以复活了 + 危险区变红警告） | revive_overlay_ready_with_danger_warning | `revive_or_dead_overlay` | blocked |
| 08_after_wait（第 4 名结算） | result_overlay | `result_or_overlay` | blocked |

HUD 4/4、revive 3/3、result 1/1、other 1/1（queue）；所有非 HUD 截图门禁 allowed=0，false HUD=0。

## 4. 失败路径与安全语义

- 死亡/复活/观战覆盖层 → `REVIVE_OR_DEAD_OVERLAY`、gate `allowed=False`、`observation=None`；M6H runner 在任何 preflight/attempt/hold/before_up/post_release gate 看到 blocked 都会立即 `stop_all` 并中止，不发送任何输入（M6H 代码无需修改，语义自动承接）。
- 规则优先级确保覆盖层即使保留旧 HUD 小地图/护盾/麦克风/剩余人数、甚至叠加 result 蓝面板视觉，也先被判 revive 并阻断。
- 队列页亮绿底+白字不会误入 revive（`full_bright_green < 0.48` 护栏）；result 规则与 HUD 5 项阈值未被放宽或替换。
- 非法帧/几何/时间戳、低置信、未知、result/overlay、loading/menu、stale/future/duplicate/regression/clock regression 仍全部 fail-closed；无状态缓存、无动作字段；不读取 UID/昵称/坐标/模式/段位。

## 5. 测试

- 新增 `tests/vision/test_phone_death_overlay.py` **13 项**：新配置默认/非法值；合成复活覆盖层（含 HUD 全部特征）→ revive 且 gate blocked；正常 HUD 仍 allowed；仅绿字或仅白字不触发；revive 优先于 result；全屏亮绿队列带横幅文字仍为 loading；阈值边界 conf 0.5 拒绝/`min_confidence=0.5` 接受；阈值覆盖可关闭规则；gate 不缓存旧 HUD/revive；几何/时间戳/gate 模型无动作字段与输入不变；模块/基准脚本 AST 无设备/网络/动作导入；脱敏基准 JSON 全部断言（含 M6F 回归与截图修正）；真实 ignored M6I/M6F 帧条件 smoke（run1 5/5 allowed、run2 9/9 blocked、post 0 HUD、M6F 05–07 revive/08 result）。
- 更新 `tests/vision/test_phone_match_state.py` 对应 M6F 基准期望（state_counts 新增 `revive_or_dead_overlay: 0`、HUD 截图 4/4、revive 3/3、05–07 状态 revive）。
- 全仓测试/lint 见 worker-report 与提交记录（M6J 目标 1300+ 测试通过）。

## 6. 限制与后续手机复测前置

- 仅基于一次手机经典局（M6F 录像 + M6I run1/run2/post 帧），单一皮肤/主题、2712×1220/ROTATION_90、运行态 19.7.3；其他模式/分辨率/皮肤/版本/语言文本未验证。
- 覆盖层变体：已验证“复活倒计时 00:10…00:01”“可以复活了”“再过…后死亡,将不能复活”“立即复活”按钮、危险区红字叠在绿色标题上（07）、观战人数 0/1；其他死亡/观战覆盖层（如倒计时结束后纯观战/退出观战按钮、其他颜色/位置、英文/其他模式文案、被其他弹窗遮挡）未验证，未命中任何规则时保持 `UNKNOWN`（gate 仍阻断，安全优先）。
- 规则基于固定 ROI 颜色占比而非 OCR/模板：若新画面在 `(400,2100,120,480)` 出现其他亮绿文字且 `(900,1900,330,410)` 出现白字，可能误判 revive（只会更保守地阻断，不会误放行）；若 revive 文案移出 ROI/颜色改变则可能漏判为 HUD（需后续样本重标定，不可放宽 0.60/500ms/几何）。
- 未改变 HUD 5 项阈值、结果规则、深色加载/队列规则、时间门禁；没有实现观战模式的独立新状态（当前死亡/复活覆盖层统一 `REVIVE_OR_DEAD_OVERLAY`，纯观战/结算页由既有 result/unknown 兜底阻断）。
- M6I run1 暴露的 P1 位移指标假阴性（`visible_change_threshold=0.20` 对 24px 位移响应不足）与 500ms hold 时序问题**不在本卡修复范围**；本卡只解决 P0 覆盖层放行。
- 本卡完全离线，无设备/手机/ADB/网络访问。后续真机复测前置：用 M6J 分类器在手机经典模式再次只读/受控采集，确认 run1 类型存活 HUD 仍 allowed、run2 类型死亡/复活/观战/结算/加载全过程 gate 0 allowed 并 stop_all；验证后再继续任何手机控制，不得放宽门禁或盲发 split/spit/feed/attack。
