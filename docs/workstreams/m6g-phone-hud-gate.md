# M6G — 手机 2712×1220 真实对局 HUD 分类器与门禁（离线）

> M6J P0 更新：后续真实手机 run2 发现死亡/复活覆盖层仍保留 HUD 特征，原规则误放行；`phone_match_state.py` 已新增优先于 HUD 的 `REVIVE_OR_DEAD_OVERLAY` 规则并仍阻断门禁。本文件原“截图 01–07 HUD”审计中 05–07 实为复活覆盖层，已在 `docs/workstreams/m6j-phone-death-overlay-gate.md` 修正；M6F 2941 帧 HUD 2649 接受保持不变。

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`53e243a`。
- 范围：**离线**只读分析与保守分类/门禁；**未访问设备/手机/ADB/网络、未调用 LLM、未执行或发送任何动作**；只读 ignored `D:\QiuQiuCopilot-wt-device\artifacts\m6f\` 的手机录像/截图做基准；**未提交原图/视频/模型/个人标识**。
- 新增：`src/qiuqiu/vision/phone_match_state.py`、`tools/vision_bench/run_phone_match_state_bench.py`、脱敏聚合 `tools/vision_bench/results/phone_match_state_bench.json`、`tests/vision/test_phone_match_state.py`（25 项）、本文件。未改动 M6B/M6D/M6E/M3 系列门禁、`knowledge/*.yaml`、共享文件或设备/语音代码。
- 依据：M6F 物理手机实测（Android 15、游戏运行态 19.7.3；横屏 `2712×1220` / `ROTATION_90`；scrcpy 3.3.4 视频 `2712×1224` 上下各 2 行 padding；`巨星大逃杀·经典` 2941 帧 / 100.6s、零对局输入、第 4 名结算截图）；M6B 固定 1920×1080 分类器拒绝手机几何。

## 1. 定位与安全边界

本模块为**手机有效画面 2712×1220**提供独立的、保守的、可解释的页面级状态分类器与 fail-closed gate，不修改 M6B 的 1920×1080 语义：

- 状态：`PhoneMatchUiState` = `IN_MATCH_HUD` / `RESULT_OR_OVERLAY` / `LOADING_OR_MENU` / `UNKNOWN`。
- 只回答页面级问题：真实对局 HUD、结算/覆盖页、排队/加载/菜单页、未知。**不检测**实体/球体/玩家/队友/敌人/UID/昵称/坐标/血量；**不读取或推断**模式、体重/分数、身份、段位积分、死亡原因、赛季或技巧评级。
- 不返回/保存原图，不输出路径、UID、昵称或原始包值；不做任何触摸/按键/动作、控制、语音、网络或 LLM 调用。
- `PhoneMatchStateGate.allowed=True` 只是一个**只读 HUD 页面门信号**，不是动作许可、不产生任何动作。
- 规则为单次手机真实对局/截图标定的经验阈值；其他模式、皮肤/主题、分辨率、旋转、版本与后期覆盖层变体未验证，未知/低置信一律 fail-closed。

## 2. 手机几何与裁剪契约

常量：`PHONE_WIDTH=2712`、`PHONE_HEIGHT=1220`、`PHONE_VIDEO_HEIGHT=1224`、`PHONE_PAD_TOP_ROWS=2`、`PHONE_PAD_BOTTOM_ROWS=2`。

- 有效画面：`(height=1220, width=2712, channels=3)` uint8 BGR。
- scrcpy 原帧：`(height=1224, width=2712, channels=3)`；有效内容为视频行 `2..1221`（半开区间 `[2, 1222)`），上下各 2 行为编码填充；`y_screen = y_video - 2`，`x` 相同，无需旋转。
- `crop_phone_video_frame(frame_bgr) -> np.ndarray`：仅接受 uint8 `HxWx3` 的 `2712×1224` 原帧，返回 `frame_bgr[2:1222]` 视图（`1220×2712×3`）；其他形状/dtype/类型抛 `PhoneFrameError`。**不缩放、不补齐、不静默裁剪其他尺寸**。
- `PhoneMatchStateClassifier.observe(frame_bgr, timestamp_ms)` **只接受有效画面 2712×1220**；1920×1080（模拟器）、2712×1224 原帧、2712×1200（1200p）、1220×2712 竖屏等一律返回 `UNKNOWN` / `reason=unsupported_frame_geometry`（`evidence.frame_shape=[H,W]`），不做缩放。
- `observe_video_frame(frame_bgr, timestamp_ms)` 仅接受 `2712×1224` 原帧，内部按行 `[2,1222)` 裁剪后走 `observe`；传入已裁剪的 1220 帧返回 `unsupported_frame_geometry`（调用方应先裁剪并使用 `observe`）。
- `PhoneMatchStateGate.evaluate_video_frame(...)` 同样先显式裁剪 `[2,1222)` 再分类；形状不符时 blocked `unsupported_frame_geometry`（`observation=None`）。

## 3. API、ROI/规则与阈值

### 3.1 配置 `PhoneMatchStateConfig`（frozen、`extra="forbid"`、`allow_inf_nan=False`）

全部为 `[0,1]` 比例阈值；bool/字符串/NaN/Inf/越界/额外字段/改值均在构造或赋值时拒绝。默认值（即 M6G 实测标定）：

| 配置项 | 默认值 | 说明 |
|---|---:|---|
| `min_confidence` | 0.60 | 默认置信度门槛（与 M6B 一致不低于其保守性） |
| `min_result_panel_blue` | 0.70 | 结算中央蓝面板占比 |
| `min_result_title_white` | 0.09 | 结算顶部白色标题占比 |
| `min_result_rank_white` | 0.03 | 结算中央名次亮色占比 |
| `min_hud_minimap_green` | 0.007 | 小地图亮绿边框/安全区框占比 |
| `min_hud_minimap_dark_green` | 0.004 | 小地图暗绿内部占比 |
| `min_hud_shield_white` | 0.025 | 左上护盾白字占比 |
| `min_hud_mic_white` | 0.05 | 左上麦克风/音频白标占比 |
| `min_hud_remain_white` | 0.02 | 右上“剩余人数”白字占比 |
| `min_other_bright_green` | 0.48 | 全屏亮绿/青绿队列页占比 |
| `min_loading_dark` | 0.78 | 深色加载页低亮背景占比 |
| `min_loading_center_white` | 0.015 | 深色加载页中央白色转圈/文字占比 |
| `max_loading_remain_white` | 0.02 | 深色加载规则负向护栏（HUD 有剩余人数） |
| `max_loading_shield_white` | 0.01 | 深色加载规则负向护栏（HUD 有护盾） |

### 3.2 像素 ROI（有效画面 2712×1220，左上原点；`(x0,x1,y0,y1)`）

| ROI | 框 | 掩码/阈值 |
|---|---|---|
| 小地图 | `(2170,2660,90,560)` | 亮绿 `g>=110 & g-r>=35 & g-b>=35`；暗绿 `35<=g<140 & g-r>=12 & g-b>=12` |
| 护盾 | `(80,350,20,100)` | 三通道 `>=170`（白） |
| 麦克风/音频 | `(110,250,110,330)` | 三通道 `>=170`（白） |
| 剩余人数 | `(2240,2560,10,80)` | 三通道 `>=150`（白） |
| 结算蓝面板 | `(420,2100,200,930)` | `b>=70 & b-r>=25 & b-g>=5` |
| 结算标题 | `(850,1900,40,160)` | 三通道 `>=180`（白） |
| 结算名次 | `(1050,1700,500,740)` | 三通道 `>=150`（亮） |
| 加载中央 | `(1050,1700,500,740)` | 三通道 `>=170`（白） |
| 全屏队列/暗背景 | 整帧 stride=8 采样 | 亮绿 `g>=120 & g-r>=25 & g-b>=5`；暗 `g<70` |

`PhoneMatchStateObservation`：`timestamp_ms`、`state`、`confidence`（0..1）、`reason`、`evidence`（上述 11 个特征占比，round 4；低置信时额外 `candidate_state`）。frozen/`extra="forbid"`，无原图/路径/UID/昵称/坐标/模式/权重/段位字段。

`PhoneMatchStateReason`：`hud_layout_matched`、`result_panel_matched`、`queue_or_menu_matched`、`loading_screen_matched`、`no_rule_matched`、`low_confidence`、`invalid_frame`、`unsupported_frame_geometry`、`invalid_timestamp`。

`PhoneMatchStateClassifier.observe(frame_bgr, timestamp_ms)` 规则优先级（先结算后 HUD，防止结算覆盖误判）：

1. **RESULT_OR_OVERLAY**：`panel_blue>=0.70` 且 `title_white>=0.09` 且 `rank_bright>=0.03` → `result_panel_matched`，`margin=min(各特征/阈值)`。
2. **IN_MATCH_HUD**：`mini_green>=0.007` 且 `mini_dark>=0.004` 且 `shield>=0.025` 且 `mic>=0.05` 且 `remain>=0.02` → `hud_layout_matched`，`margin=min(5 项比值)`。
3. **LOADING_OR_MENU（队列/菜单）**：`full_bright_green>=0.48` → `queue_or_menu_matched`，`margin=比值`。
4. **LOADING_OR_MENU（深色加载）**：`full_dark>=0.78` 且 `center_white>=0.015` 且 `remain<=0.02` 且 `shield<=0.01`（负向护栏排除 HUD）→ `loading_screen_matched`，`margin=min(dark/0.78, center_white/0.015)`。
5. 否则 `UNKNOWN`/`no_rule_matched`。

置信度：`1 - 0.5/margin`（clamp，round 6）；恰好等于阈值时 `margin=1.0` → `confidence=0.5`，默认 `min_confidence=0.60` 拒绝并返回 `UNKNOWN`/`low_confidence` + `candidate_state`；`min_confidence=0.5` 才接受边界值。非法帧（非 ndarray / 非 uint8 / 非 H×W×3）、非法时间戳、非 2712×1220 几何一律 `UNKNOWN`、`confidence=0`、明确 reason。`min_confidence` 可在构造覆盖，阈值/配置可注入。

### 3.3 门禁 `PhoneMatchStateGate`

构造：`PhoneMatchStateGate(*, config=None, max_age_ms=500, classifier=None)`；`max_age_ms` 必须为非负整数（拒绝 bool/float）；classifier 需实现 `observe(frame_bgr, timestamp_ms)`。

方法：

- `evaluate_observation(observation, *, now_ms)`：显式 `PhoneMatchStateObservation` + 本地 `now_ms`；**不调用分类器**。
- `evaluate_frame(frame_bgr, *, timestamp_ms, now_ms)`：有效 2712×1220 帧，显式时间戳/本地 now，调用分类器后 gate。
- `evaluate_video_frame(frame_bgr, *, timestamp_ms, now_ms)`：原始 2712×1224 帧，先裁剪 `[2,1222)` 再 gate。
- `reset()`：只清空时钟记账（`_last_timestamp_ms`、`_last_now_ms`），不保存/缓存任何 observation/state。

`PhoneMatchGateResult`：`allowed`、`state`、`confidence`、`reason`、`timestamp_ms`、`frame_age_ms`、`observation`；无 action/touch/command 字段。blocked 时恒为 `allowed=False, state=UNKNOWN, confidence=0.0, observation=None`；`allowed=True` 仅在当前 observation 为高置信 `IN_MATCH_HUD` + `hud_layout_matched` + 新鲜。

时钟/门禁规则（`reason` 取值 `PhoneMatchGateReason`）：

- `now_ms`/`timestamp_ms` 必须为有限非负数，bool/str/None/NaN/Inf/负值 → `invalid_now_ms` / `invalid_timestamp_ms`（不推进时钟）。
- 时间戳与上次相同（`abs_tol=1e-6`）→ `duplicate_timestamp`；更小 → `timestamp_regression`；`now_ms < last_now_ms` → `clock_regression`（均 blocked，不推进/回退记账）。
- 结构性合法且单调的调用会推进 last timestamp/now（即使随后因 stale/future/low/unknown/non-HUD 被 blocked）；只保存最后数值用于单调性检查，**不复用旧状态**。
- `age = now_ms - timestamp_ms`：`age < 0` → `future`；`age > max_age_ms` → `stale`；`0 <= age <= max_age_ms` 接受（`age==max_age_ms` 边界接受，+1ms 拒绝；`max_age_ms=0` 时仅 age=0 接受）。
- observation 判定顺序：reason `unsupported_frame_geometry` → blocked `unsupported_frame_geometry`；reason `low_confidence` → blocked `low_confidence`；state `UNKNOWN` → `unknown_match_state`；state 非 `IN_MATCH_HUD`（result/overlay、loading/menu）→ `not_in_match_hud`；HUD 状态但 confidence `< min_confidence` → `low_confidence`；HUD 状态但 reason 非 `hud_layout_matched` → `unknown_match_state`。
- 帧入口：classifier 异常/非 `PhoneMatchStateObservation`/返回时间戳与输入不符 → `classifier_error` / `invalid_observation` / `observation_mismatch`；非 2712×1220 帧 → `unsupported_frame_geometry`；`evaluate_video_frame` 裁剪失败同样 `unsupported_frame_geometry`。所有失败均 blocked 且 `observation=None`。

## 4. 真实 M6F 手机基准（脱敏，`phone_match_state_bench.json`）

复现命令（离线只读 ignored 录像/截图；单机本次约 92.7s 墙钟）：

```powershell
.venv\Scripts\python.exe tools\vision_bench\run_phone_match_state_bench.py
```

### 4.1 样本与标签审计

- 捕获：ignored `artifacts/m6f/classic_observe/classic_capture.h264` 48008989 字节；`classic_capture_packets.jsonl` 2942 包 = 1 config + **2941 帧**，5 keyframe；非 config PTS 严格递增，首 `213066.875ms`、末 `312470.395ms`、跨度 `99403.52ms`；strict H264 解码 2941/2941 帧，原始形状 `2712×1224`，裁剪后 `2712×1220`。
- 录像只覆盖前 100.6s（零对局输入）：**第 4 名结算不在 H.264 内**，由录像结束后的 2712×1220 ADB 截图 `08_after_wait.png` 记录（`表现不错！再接再厉 / 第4名 / 点击屏幕继续`）。
- 视觉+时间线审计的视频阶段：
  - `lobby_menu` frames `[0,66)`（66 帧，0–2380.798ms）——经典大厅/菜单；
  - `intro_transition` `[66,74)`（8 帧，2455.021–3134.694ms）——浅色入场过渡；
  - `queue_matching` `[74,281)`（207 帧，3176.556–10203.49ms）——全屏亮青绿匹配/队列；
  - `loading_dark` `[281,292)`（11 帧，10274.761–10939.81ms）——深色“加载中…”；
  - `hud` `[292,2941)`（2649 帧，11051.136–99403.52ms）——真实 HUD（含危险区/复活提示等 HUD 叠加）。
- 截图 20 张（别名脱敏）：`classic_observe` 9 张（00 队列匹配、01–07 HUD、08 第 4 名结算覆盖）；根目录 11 张（00/01 竖屏锁屏/键盘锁、02–10 大厅/菜单/模式选择/账号设置/状态页）。文件名不写入基准 JSON。

### 4.2 视频混淆矩阵（2941 帧）

| 审计阶段 | 帧数 | 预测 `in_match_hud` | `loading_or_menu` | `unknown` | `result_or_overlay` | 误报 HUD |
|---|---:|---:|---:|---:|---:|---:|
| lobby_menu | 66 | 0 | 0 | 66 | 0 | 0 |
| intro_transition | 8 | 0 | 0 | 8 | 0 | 0 |
| queue_matching | 207 | 0 | 207 | 0 | 0 | 0 |
| loading_dark | 11 | 0 | 11 | 0 | 0 | 0 |
| hud | 2649 | 2649 | 0 | 0 | 0 | 0 |
| **合计** | **2941** | **2649** | **218** | **74** | **0** | **0** |

- HUD 接受率 **2649/2649 = 100%**；非 HUD 292 帧误报 HUD **0**（其中大厅 66、过渡 8、队列 207、深色加载 11）。
- 队列 207/207 → `loading_or_menu`（reason `queue_or_menu_matched`）；深色加载 11/11 → `loading_or_menu`（`loading_screen_matched`）；大厅/过渡 74 帧如实 `UNKNOWN`（`no_rule_matched`，保守 fail-closed）。
- 视频内 `result_or_overlay` 帧 0（结算不在录像内，如实记录）。

预测连续状态段（`segments`）：

| state | frames `[start,end)` | 帧数 | elapsed 起–止 ms | duration_ms | conf min/mean/max | reasons |
|---|---|---:|---|---:|---|---|
| `unknown` | `[0,74)` | 74 | 0.0 – 3134.694 | 3134.694 | 0 / 0 / 0 | `no_rule_matched` |
| `loading_or_menu` | `[74,292)` | 218 | 3176.556 – 10939.81 | 7763.254 | 0.607838 / 0.709476 / 0.744838 | `loading_screen_matched`, `queue_or_menu_matched` |
| `in_match_hud` | `[292,2941)` | 2649 | 11051.136 – 99403.52 | 88352.384 | 0.734024 / 0.75883 / 0.883938 | `hud_layout_matched` |

状态转换：`unknown→loading_or_menu` 帧 `73→74`（gap `41.862ms`）；`loading_or_menu→in_match_hud` 帧 `291→292`（gap `111.326ms`）。注意 `queue_matching` 与 `loading_dark` 同属 `loading_or_menu`，预测段连续合并为 `[74,292)`；审计阶段边界仍分别保留。

边界帧证据（完整特征见 JSON `boundary_samples`）：帧 0/65/66/73 `unknown`；帧 74 `loading_or_menu` `queue_or_menu_matched` conf 0.73666；帧 280 `loading_or_menu` conf 0.701742；帧 281 `loading_or_menu` `loading_screen_matched` conf 0.607853；帧 291 conf 0.60843；帧 292 `in_match_hud` conf 0.755089；帧 2940 `in_match_hud` conf 0.734666。

延迟（本机离线 `observe_video_frame` 单帧，含裁剪+特征+规则）：n=2941，min 10.713ms，**p50 19.793ms**，p95 26.694ms，p99 31.107ms，max 47.011ms，mean 20.007ms；非实时/设备端到端保证。

### 4.3 截图集

| 集合 | 标签 | 数量 | 预测 | 结果 |
|---|---|---:|---|---|
| `classic_observe` | 队列匹配（00） | 1 | `loading_or_menu` | 0.73676 |
| `classic_observe` | HUD（01–07，含远离/复活/危险提示） | 7 | `in_match_hud` 7/7 | conf 0.676804–0.750728 |
| `classic_observe` | 第 4 名结算覆盖（08） | 1 | `result_or_overlay` 1/1 | conf 0.647985 |
| 根目录 | 大厅/菜单/设置/状态（02–10） | 9 | `unknown`×8，`loading_or_menu`×1（模式选择菜单） | 0 HUD 误报 |
| 根目录 | 竖屏锁屏/键盘锁（00–01，1220×2712） | 2 | `unknown`（`unsupported_frame_geometry`） | 0 HUD 误报 |

截图汇总：20 张全部可解码；HUD 7/7、结算 1/1；其他 12 张误报 HUD **0**、误报结算 **0**；2 张竖屏因几何不支持被 fail-closed 拒绝；HUD 截图误报结算 0。

## 5. 与 M6B / M6D / M6E / M6F 的关系

- **M6B 不变**：`src/qiuqiu/vision/match_state.py` 仍固定要求 1920×1080 / 0 旋转；手机模块独立命名空间/枚举/模型/规则，不改 M6B 代码、阈值或测试。模拟器 M6B 与手机 M6G 不得互相缩放套用。
- **M6F**：提供 ignored 手机经典局录像/截图与几何映射（`2712×1220` 有效、`2712×1224` 原帧上下 2 行 padding）；M6F 已验证 M6B 对手机几何返回 `unsupported_frame_geometry`，M6G 补齐手机专用分类与 gate。
- **M6D/M6E**：M6D 背景位移仅针对 1920×1080；M6E 分析器使用 M6B；本卡不修改它们，也未接入手机位移估计/手机分段分析（后续可按需另卡）。
- **M3J**：本 gate 不依赖 M3J 页面分类器认 HUD；支持显式 observation 或显式 timestamp/帧输入，避免把手机 HUD 强行塞进 1920×1080 M3J 路径。
- **设备控制**：本卡不修改 M6C runner/ScrcpyTouchController/语音/WorldSnapshot，不发送任何输入；只提供离线只读门禁。

## 6. 后续手机设备接入前置（另行任务卡）

1. 先用只读手机 scrcpy 流验证：原始 2712×1224 帧→`crop_phone_video_frame`→显式 PTS/帧 timestamp→`PhoneMatchStateGate.evaluate_observation`/`evaluate_video_frame` 的实时链路，确认帧新鲜度、`max_age_ms`、重复/回退/异常全部 blocked，记录真实端到端延迟；当前仅离线录像/截图验证。
2. scrcpy 触摸坐标映射尚未验证（M6F 仅验证 ADB 截图/输入逻辑坐标 `2712×1220`，且当时 `control=False`）；手机控制任务须先校验坐标映射/安全区/释放路径，不能把本门禁当作动作许可。
3. 任何手机受控移动前仍须保留 stop-all/释放、每次动作前与 hold 中复查新鲜 HUD、未知/低置信/非 HUD/时钟异常立即停手；禁止盲发 split/spit/feed。
4. 采集更多手机模式（含百人/团战/其他皮肤/主题/分辨率/版本/后期结算与段位页）重新标定规则阈值；不得通过放宽 gate 或静默缩放绕过几何限制。

## 7. 限制

- 仅一次手机经典 100 人局约 100.6s 录像 + 20 张截图；单一皮肤/主题、运行时 19.7.3、横屏 `2712×1220`/`ROTATION_90`；不能泛化到其他模式、分辨率、旋转、主题或版本。
- 录像止于 100.6s，HUD 仅覆盖前 ~88.4s；第 4 名结算只有 1 张 ADB 截图，无视频内连续结算帧，也无后续段位/技巧评级页；其他结算文案/名次/稳定结算页未验证。
- 大厅/菜单/浅色入场过渡被有意判为 `UNKNOWN`；深色加载置信度约 0.608 接近默认 0.60 门槛，改动阈值可能使其失效，需保持保守并重标定。
- 危险区/复活提示/掉线等例外叠加只在真实 HUD 截图 04–07 中部分覆盖；更多覆盖层变体未验证。规则为颜色/布局保守特征，不做文本 OCR、实体检测、模式/权重/段位/身份推断。
- 离线延迟是本机单线程测量，不是设备端实时延迟或帧率保证；未验证真实 scrcpy 实时连接、触摸控制或长时间运行。

## 8. 验证

- M6G 单测：`tests/vision/test_phone_match_state.py` **25 passed**（配置/阈值/几何/裁剪/合成正负例/置信度边界/gate 全 blocked 与时钟规则/真实截图条件 smoke/基准 JSON/安全 AST/阻断网络子进程运行）。
- 全仓 `pytest --tb=short`、`ruff check src tests tools`、`git diff --cached --check` 见 worker-report 与提交记录。
- 基准：`tools/vision_bench/results/phone_match_state_bench.json` 为脱敏聚合（无路径/原图/UID/昵称/个人数据）；原始录像/截图仅保留 ignored。
