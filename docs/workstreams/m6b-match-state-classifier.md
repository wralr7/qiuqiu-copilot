# M6B — 真实对局状态分类器（离线，基于 M6A 真实帧）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`e5aefaf`。
- 范围：**离线**只读视觉状态分类与 fail-closed HUD gate；**未访问设备/模拟器/ADB/网络、未执行动作、未发送任何输入、未调用 LLM**；仅只读 ignored `D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\` 的 H264/包时间线/关键帧做分析/基准；**未提交原始截图/视频/模型/个人数据**。
- 新增：`src/qiuqiu/vision/match_state.py`、`tests/vision/test_match_state.py`（23 项）、`tools/vision_bench/run_match_state_bench.py`、脱敏聚合 JSON `tools/vision_bench/results/match_state_bench.json`、本文件。未改 M3C/M3J/M3K/M3M/M3O/M3Q 既有门禁、`knowledge/*.yaml`、共享文件或设备/语音代码。
- 样本：M6A run3 真实对局（`极限大逃杀 / 迷雾危机`，单人，clean E0 1920×1080 / 0 旋转，运行态 19.7.3）H.264 共 **1774 帧**，其中真实 HUD 约 20.6 s，包含入场前/排队/加载/结算覆盖/稳定结算页。

## 1. 定位与安全边界

本模块只回答一个离线问题：**当前 1920×1080 E0 画面是真实对局 HUD、结算/覆盖页、排队/加载/其他非对局面，还是未知**。它：

- 不检测实体/球体/玩家/UID/坐标/血量/模式/HUD 文本数值，不修改 `WorldSnapshot`；
- 不调用 LLM/网络/设备/ADB/scrcpy；分类模块本身不导入 `av` 解码器；不做任何动作；
- 只返回不可变的 `MatchStateObservation`（时间戳、状态、置信度、原因、可解释特征摘要），**不返回原图、不保存帧、不输出 UID/昵称**；
- 置信度阈值与所有规则阈值显式可配；未知/低置信/非法帧/分辨率不符一律 fail-closed 为 `UNKNOWN`；
- `MatchStateGate` 的 `allowed=True` 只是一个只读 HUD 页面门禁信号，**不是动作授权或控制器**；不会产生任何触摸/按键/动作。

## 2. 状态词表与 API

### 状态/原因枚举

- `MatchUiState`: `IN_MATCH_HUD` / `RESULT_OR_OVERLAY` / `LOADING_OR_MENU` / `UNKNOWN`。
- `MatchStateReason`: `hud_layout_matched`、`result_panel_matched`、`queue_or_menu_matched`、`no_rule_matched`、`low_confidence`、`invalid_frame`、`unsupported_frame_geometry`、`invalid_timestamp`。
- `MatchGateReason`: `ok`、`invalid_input`、`invalid_now_ms`、`invalid_timestamp_ms`、`upstream_rejected`、`upstream_stale`、`upstream_future`、`upstream_observation_unknown`、`upstream_observation_low_confidence`、`upstream_timestamp_mismatch`、`stale`、`future`、`low_confidence`、`unknown_match_state`、`not_in_match_hud`、`classifier_error`、`invalid_observation`、`observation_mismatch`。

### `MatchStateConfig`（frozen Pydantic，`extra="forbid"`）

所有阈值均为 `[0, 1]` 有限数，非法类型/NaN/Inf/越界/额外字段在构造时 `ValidationError` 显式拒绝：

| 字段 | 默认 | 语义 |
|---|---|---|
| `min_confidence` | `0.60` | 低于此置信度的候选态 → `UNKNOWN/low_confidence`（gate 同样拦截低置信） |
| `min_hud_border_green` | `0.25` | 右上安全区小地图绿色边框环带亮绿占比下限 |
| `min_hud_interior_dark_green` | `0.50` | 右上小地图内部暗绿占比下限 |
| `min_hud_shield_white` | `0.02` | 左上 `防护盾:0` 区域白/亮黄占比下限 |
| `min_hud_mic_white` | `0.05` | 左上麦克风图标区域白色占比下限 |
| `min_result_title_white` | `0.12` | 顶部中央白色大字带占比下限 |
| `min_result_gold` | `0.005` | 段位积分金色文字区域占比下限（稳定结算） |
| `min_result_dark_green` | `0.50` | 结算覆盖层下仍保留 HUD 小地图暗绿时的辅助分支 |
| `min_other_full_green` | `0.50` | 全屏亮绿排队/入口画面占比下限（非 HUD 的 `LOADING_OR_MENU` 签名） |

`ConservativeMatchStateClassifier(config=None, *, min_confidence=None)`：配置可由 `MatchStateConfig` 或 `min_confidence` 覆盖；`config` 属性只读。

### `MatchStateObservation`（frozen，`extra="forbid"`）

- `timestamp_ms: float`（>=0）、`state: MatchUiState`、`confidence: [0,1]`、`reason: MatchStateReason`、`evidence: dict[str, Any]`（特征占比，保留 4 位小数；低置信时另含 `candidate_state`）。
- `is_known`（非 UNKNOWN）、`is_in_match_hud` 属性。
- 无 `frame_bgr`/图像/UID/昵称/实体字段；`model_dump_json()` 不含原图或标识。

`ConservativeMatchStateClassifier.observe(frame_bgr, timestamp_ms)`：

1. 非法帧（非 numpy 数组、dtype 非 uint8、非 HxWx3、shape 不符 1920×1080）→ `UNKNOWN`（`invalid_frame` / `unsupported_frame_geometry`），保留合法 timestamp（非法时 0.0），confidence 0；不修改输入数组。
2. 合法 1920×1080 uint8 BGR 帧 + 非法 timestamp（负数/NaN/Inf/bool/字符串）→ `UNKNOWN/invalid_timestamp`，timestamp 0.0。
3. 合法帧按固定像素区域提取特征，应用下方优先级规则；无规则命中 → `UNKNOWN/no_rule_matched`；规则命中但置信度 `< min_confidence` → `UNKNOWN/low_confidence`（evidence 中带被拒候选态，便于调试，**state 仍为 UNKNOWN**）。

### `MatchStateGate`

构造：`MatchStateGate(*, config=None, max_age_ms=500, classifier=None)`；`max_age_ms` 严格 int >= 0，`config` 类型错误/自定义 classifier 无 `observe` 抛 TypeError；默认 classifier 为 `ConservativeMatchStateClassifier(config)`。

方法：

- `evaluate(frame_bgr, *, now_ms, timestamp_ms=None, live_result=None, observation=None)`：必须**恰好一个**来源（显式时间戳 / `LiveVisionFrameResult` / `ScreenObservation`），否则 `INVALID_INPUT`。
- `evaluate_live(live_result, frame_bgr, *, now_ms)`：消费 M3J/M3Q 的 accepted `LiveVisionFrameResult`。
- `evaluate_observation(observation, frame_bgr, *, now_ms)`：消费已知页面的 `ScreenObservation`。
- `evaluate_frame(frame_bgr, *, timestamp_ms, now_ms)`：显式时间戳路径。

`MatchStateGateResult`（frozen，`extra="forbid"`）：`allowed`、`hud_gate_open` 属性、`state`（仅成功时 `IN_MATCH_HUD`，否则 `UNKNOWN`）、`confidence`（失败 0.0）、`reason`、`timestamp_ms`、`frame_age_ms`、`observation`（仅成功时为分类结果，失败为 `None`）。**无动作/命令字段**。

Gate 通过条件（全部满足才 `allowed=True`）：

1. 来源恰好一个且类型正确；`now_ms` 有限、非负、非 bool；显式时间戳合法。
2. 对 `LiveVisionFrameResult`：`accepted is True` 且 `reason is LiveFrameReason.OK`；`observation` 为 `ScreenObservation` 且 ui_state/page 均非 UNKNOWN、confidence >= `min_confidence`、observation 时间戳与 `pts_ms` 一致（abs_tol 1e-6）；`frame_age_ms` 有限且在 `[0, max_age_ms]`。
3. 对 `ScreenObservation`：ui_state/page 非 UNKNOWN、confidence >= `min_confidence`、时间戳合法且新鲜。
4. 新鲜度：`0 <= now_ms - timestamp <= max_age_ms`（边界等于最大年龄接受，+1ms 拒绝；`now < timestamp` 为 `FUTURE`）。
5. 分类器返回 `MatchStateObservation`，类型/时间戳匹配且 confidence >= `min_confidence`，state 非 `UNKNOWN`，并且**必须正好是 `IN_MATCH_HUD`**；`RESULT_OR_OVERLAY`/`LOADING_OR_MENU`/未知/低置信一律 `NOT_IN_MATCH_HUD` 或对应原因失败。
6. 分类器抛出异常 → `CLASSIFIER_ERROR`；返回非 `MatchStateObservation` → `INVALID_OBSERVATION`；时间戳不一致 → `OBSERVATION_MISMATCH`。

任何失败：`allowed=False`、最终 `state=UNKNOWN`、`confidence=0.0`、`observation=None`。Gate 不缓存任何旧状态；前一次成功不会让下一次 stale/rejected/unknown 放行。

> 说明：当前 M3C `ConservativeScreenStateClassifier` 的页面词表只有 lobby/modes/rules/settings/training_tab，不认识 HUD；因此若仍用旧页面分类器作为 M3J 上游，真实 HUD 帧会被 M3J 以 `unknown_state` 拒绝并在 gate 处 blocked（安全但不会放行）。设备任务接入安全门时须使用显式时间戳路径或显式接受 HUD 页面的上游观察 provider，**不得放宽既有门禁**。

## 3. 固定区域特征与规则

所有区域基于 1920×1080、0 旋转 E0 画面（半开像素切片 `[y0:y1, x0:x1]`），由 M6A run3 真实帧统计确定：

| 特征 | 像素区域 | 颜色条件 | HUD 实测范围（607 帧） | 其他页面观察 |
|---|---|---|---|---|
| `minimap_border_green_fraction` | 右上小地图边框环：top x1510:1908,y80:90；bottom x1510:1908,y465:475；left x1510:1520,y80:475；right x1895:1906,y80:475 | `G>=150 & G-R>=60 & G-B>=60` | 0.369–0.382 | 亮绿队列全屏也有绿色边框样占比，但内部不暗（暗绿≈0）；菜单/加载≈0 |
| `minimap_interior_dark_green_fraction` | x1540:1870, y105:450 | `30<=G<=100 & G-R>=4 & G-B>=8` | 0.979–0.980 | 队列亮绿 G≈220→0；稳定结算深青 G≈20→0；普通菜单紫红→0 |
| `top_white_fraction` | x300:1650, y20:160 | `min(R,G,B)>=200 & max-min<=40` | 0.0020–0.0024 | 队列文字/白闪可高，但缺小地图/金/暗绿分支；结算 0.161–0.171 |
| `rank_gold_fraction` | x1120:1480, y260:400 | `R>=180 & 120<=G<=225 & B<=110 & R-G>=30` | 0 | 稳定结算约 0.006–0.049；结算覆盖首帧可为 0 |
| `shield_white_fraction` | x25:300, y15:75 | `min>=180 & max-min<=80` | 0.052–0.053 | 队列/大厅也可能有文字，单独不用于判定 HUD |
| `mic_white_fraction` | x50:200, y130:270 | `min>=180 & max-min<=60` | 0.134–0.135 | 单独不用于判定 HUD |
| `overall_green_fraction` | 全帧分 96 行块 | `G>=150 & G-R>=40 & G-B>=20` | ≈0.004 | 亮绿排队/入口画面 ≥0.69；仅当 HUD/结果规则都不命中时计算 |

规则优先级（fail-closed）：

1. **`RESULT_OR_OVERLAY`（先判）**：`top_white >= min_result_title_white` 且（`rank_gold >= min_result_gold` 或 `minimap_interior_dark_green >= min_result_dark_green`）。
   - 必须先判结果：结算覆盖层（前 24 帧）叠在 HUD 背景上，仍可能满足 HUD 小地图/盾/麦克风条件；若先判 HUD 会产生误报。
   - 稳定结算靠顶部白字 + 段位积分金色字；覆盖首帧金色字尚未完全出现时靠顶部白字 + HUD 暗绿内部；队列页虽顶部白字高，但暗绿/金色均不满足。
2. **`IN_MATCH_HUD`**：`minimap_border_green >= min_hud_border_green` 且 `minimap_interior_dark_green >= min_hud_interior_dark_green` 且 `shield_white >= min_hud_shield_white` 且 `mic_white >= min_hud_mic_white`。
3. **`LOADING_OR_MENU`**：仅当前两者不命中且全屏亮绿 `overall_green >= min_other_full_green`。
4. 否则 `UNKNOWN/no_rule_matched`，confidence 0.0。

置信度公式（确定性、可解释、与阈值联动）：

```text
margin = 命中规则的各 feature / 对应 threshold 的最小比值
         （RESULT 若同时满足金色与暗绿分支，取更优分支的 min(top_ratio, branch_ratio)）
confidence = clamp(1 - 0.5 / margin, 0, 1)   # margin>=1 时落在 [0.5, 1)
```

- 默认 `min_confidence=0.60` 要求 margin ≥ 1.25，即特征明显高于阈值；真实 HUD/结算/队列在实测中均满足（HUD 最小 0.6602，结果最小 0.6282）。
- 恰好命中阈值时 confidence=0.5，默认阈值下会被判 `UNKNOWN/low_confidence`（保守）；`min_confidence=0.5` 时才接受阈值边界。
- 阈值/置信度均可用 `MatchStateConfig`/`min_confidence` 显式调整；调整只改变规则严格度，不改变时间/上游门禁逻辑。

## 4. M6A run3 离线基准结果

基准脚本：`tools/vision_bench/run_match_state_bench.py`（只读 ignored run3 H.264/包时间线/video_timeline；全量 1774 帧流式解码，逐帧 `observe`；输出脱敏 JSON，无原图/路径）。脚本要求 1774 帧；标签来自 M6A `video_timeline.json` 事件并做 ±1 帧边界审计：

- 第一个 HUD 帧为 **frame 346**（header elapsed 13193.386 ms；M6A 事件四舍五入为 13193.5 ms，差 0.114 ms）；**347..952 为核心 606 帧**，与 M6A 文档“606 HUD 帧”一致；视觉审计 HUD 共 **607 帧**（346..952）。
- 第一个结果覆盖帧为 **frame 953**（header 33780.167 ms，正好在 M6A 事件 33780.2 ms 的 ±1 帧内，视觉为结算覆盖），计入 result 而非 HUD。
- 其余：other 0..345（346 帧），result 953..1773（821 帧）；总 1774。

| 真实标签 | 帧数 | 分类结果 | 误报 HUD | 说明 |
|---|---:|---|---:|---|
| HUD（视觉审计） | 607 | `IN_MATCH_HUD` 607/607（100%） | — | confidence min 0.6602 / mean 0.6681 / max 0.6733 |
| HUD 核心 606（M6A 文档口径） | 606 | `IN_MATCH_HUD` 606/606（100%） | — | frame 347..952 |
| Result/Overlay | 821 | `RESULT_OR_OVERLAY` 821/821（100%） | **0** | 覆盖 24 帧 + 稳定结算 797 帧；confidence min 0.6282 / mean 0.6365 / max 0.649 |
| Other/非对局 | 346 | `LOADING_OR_MENU` 130 + `UNKNOWN` 216 | **0** | 队列 102 帧全 `LOADING_OR_MENU`；入场前亮绿页 28 帧 `LOADING_OR_MENU`；其余 197 前段菜单 + 19 加载过渡为 `UNKNOWN`（保守拒绝） |
| 总计 | 1774 | `IN_MATCH_HUD` 607 / `RESULT_OR_OVERLAY` 821 / `LOADING_OR_MENU` 130 / `UNKNOWN` 216 | 0 | reason：hud_layout_matched 607 / result_panel_matched 821 / queue_or_menu_matched 130 / no_rule_matched 216 |

- 单帧离线延迟（本机，仅 `observe`）：p50 **6.73 ms**、p95 **27.89 ms**、min 3.82 / max 35.83 / mean 10.06 ms（1774 帧；不是实时端到端保证，含结果/队列的全帧绿色计算时较慢）。
- 基准 JSON 包含规则阈值 `config`、标签/边界审计、混淆矩阵、分段状态/原因、置信度统计与 latency；**不含路径、原图、视频或 UID/昵称**。

## 5. 测试与验证

新增 `tests/vision/test_match_state.py`：**23 passed**，覆盖：

- `MatchStateConfig` 默认值/范围/非法类型/NaN/越界/额外字段；`min_confidence` 覆盖与错误；
- 合成 HUD 帧：`IN_MATCH_HUD`、特征 evidence、confidence 0.75、timestamp、确定性、输入数组只读、无图像/UID/字段泄漏；
- 合成结果覆盖帧（含 HUD 背景）优先判为 `RESULT_OR_OVERLAY`、稳定结算（金/白）判为结算、全屏绿排队的 `LOADING_OR_MENU`、纯暗色帧 `UNKNOWN`；
- 精确阈值边界：小地图暗绿恰 0.50（`min_confidence=0.5` 接受，默认 0.6 低置信拒绝，少 1 像素 → 无规则命中）；顶部白字恰 0.12（同样 0.5 接受/0.6 拒绝/少 1 像素拒绝）；
- 非法 timestamp（负数/bool/NaN/Inf/字符串/None）、非法帧（非数组/灰度/4 通道/float dtype/错误分辨率）全部 fail-closed 且保留合法 timestamp；
- 条件读取 ignored M6A e7 关键帧（存在才运行）：5 个 HUD 关键帧 `IN_MATCH_HUD`、3 个结算关键帧 `RESULT_OR_OVERLAY`、队列关键帧 `LOADING_OR_MENU`；
- 基准 JSON 校验（1774 帧、HUD 607/607 与 606/606、result 821/821、false HUD 0/0、阈值、无路径/原图/个人数据）；
- `MatchStateGate`：accepted fresh HUD 边界（age==max 接受、+1ms STALE、future FUTURE、max_age=0 边界）；accepted=False/非 OK reason、上游 observation UNKNOWN/低置信/时间戳不一致、frame_age 超时/负、gate stale/future、result/menu/unknown 非 HUD、低置信/未知/无效/异常 classifier、observation 时间戳不匹配全部 blocked 且 `UNKNOWN` + confidence 0 + observation None；直接 ScreenObservation 与显式 timestamp 路径；非法 now/输入/多来源/构造函数校验；成功→失败→成功无状态泄漏；无动作字段；AST 确认不导入设备/网络/LLM/解码/动作包；socket/subprocess/time.sleep 被阻断时仍可离线运行（并在测试中恢复）。

全仓 `pytest --tb=short`：**1180 passed, 2 skipped**；`ruff check src tests tools`：**All checks passed!**；未访问设备/网络，未执行任何动作，未提交原始帧/视频/模型/个人数据。

## 6. 限制、失败模式与后续

- **单局单主题样本**：仅 M6A run3 一局约 20.6 s 的 `极限大逃杀（迷雾危机）` 单人局、一个皮肤/主题、clean E0 1920×1080 / 0 旋转、运行态 19.7.3；不能宣称泛化到 `巨星大逃杀`、其他模式、皮肤/主题、分辨率、旋转、版本或长时对局。
- 未观察长对局中的缩圈/危险区变化、复活/观战/断线弹窗、击杀提示、设置/背包覆盖层、其他结算变体等；规则只覆盖本样本实际出现的 HUD/结算覆盖/结算页/排队/加载/其他；其他未命中画面保持 `UNKNOWN`（blocked，安全优先）。
- 固定像素区域与颜色阈值是经验性的，不读取 HUD 文本/数值，不做实体/玩家/UID/坐标/模式检测；未来若 UI/皮肤/分辨率变化，应新增离线样本重新标定，而不是放宽 gate。
- 分类器/ gate 不接入设备控制、`ScrcpyTouchController`、宏、语音或对局决策；`allowed=True` 只是 HUD 状态门信号，**不得当作动作许可**；下一步设备安全门须在独立任务卡接入显式时间戳或接受 HUD 页面的上游 provider，并保持 stop-all/无 blind-fire/既有视觉门禁不变。
- 离线延迟数据仅用于说明可运行性，不是实时端到端/设备实测结论；未来设备任务以只读探针复测真实链路后再讨论控制接入。
