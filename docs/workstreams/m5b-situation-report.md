# M5B — 确定性局势播报器（WorldSnapshot → 中文只读建议）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`55be9f9`。
- 范围：**离线**只读播报；**未访问设备/模拟器/ADB/网络、未调用 LLM/TTS/语音运行时/子进程、未执行任何动作**；未提交音频/截图/模型/个人数据。
- 新增：`src/qiuqiu/planning/__init__.py`、`src/qiuqiu/planning/situation_report.py`、`tests/planning/test_situation_report.py`、本文件。未改 `WorldSnapshot`、`knowledge/commands.zh.yaml`、intent 状态机、TTS/语音运行时或共享文件。
- 依据：`knowledge/commands.zh.yaml` 的 `report_situation`（“基于最新有效 WorldSnapshot 简短播报自身、队友、可见敌人和危险区；不编造屏幕外信息”）、M3M/M3Q 的页面级快照契约、[validation-plan.md](../research/validation-plan.md) E7 只读观察边界。

## 1. 定位与边界

本模块把一份 `WorldSnapshot` 渲染为**确定性的中文只读播报**，供未来 `report_situation` 语音/文本接线使用。它不产生控制动作、不写 `WorldSnapshot`、不修改 intent 状态、不调用 LLM、不访问设备或网络，也不解码截图/视频。

关键边界：

- 只报告**画面内可见实体**；屏外目标、隐藏信息、未检测内容未知，绝不编造。
- 空实体结果如实说“画面内未检测到可见实体”，**不等同于存活或安全**。
- 过期、未来时间戳、未知 UI、低置信快照一律 fail-closed 报 unknown/stale，不报告任何实体/存活/安全结论。
- 方向/距离**只在显式 `position_space` 且屏幕宽高有效时计算**；方向是屏幕相对八方向，不是角色朝向，也不代表屏外信息。
- 不读取/推断 `entity_uid`、不猜赛季/内吐/身份，不输出 UID、昵称、entity_id 或 cell_id。
- 同输入同输出（纯函数，无随机性、无时间副作用、无隐藏状态）。

## 2. 公开 API

### 配置 `SituationReportConfig`（frozen Pydantic，`extra="forbid"`）

| 字段 | 默认 | 约束/语义 |
|---|---|---|
| `max_age_ms` | `500` | 严格整数且 `>= 0`；仅年龄等于此值仍新鲜，超过 1ms 即 stale |
| `min_confidence` | `0.60` | 有限数且在 `[0, 1]`；快照/实体/cell 阈值均为 `>=` 接受、`<` 拒绝 |
| `position_space` | `None` | `None` / `"normalized_screen"` / `"pixels"`；`None` 时禁止输出方向与距离 |
| `screen_width` | `None` | 正有限数；与 `screen_height` 必须同时给出或同时为 `None`；仅在显式 `position_space` 下允许提供；用于坐标合法性校验、方向与像素距离换算 |
| `screen_height` | `None` | 同上 |

非法配置在构造/`model_validate` 时显式抛出 `ValidationError`（负年龄、布尔/字符串/浮点冒充整数、NaN/Inf、越界置信度、只给一边宽高、未声明坐标空间却给宽高、非法 `position_space`、额外字段等）。`position_space` 已声明但宽高为 `None` 是合法配置，但方向/距离会被省略并写入 limitation。

### 函数与包装

- `report_situation(snapshot: WorldSnapshot, now_ms: int, config: SituationReportConfig | None = None) -> SituationReport`
  - 纯函数：只读快照，不变更快照或配置。
  - `now_ms` 非法（非 int、`bool`、负数等）→ `UNKNOWN` + `invalid_now_ms`（不抛异常，安全降级）。
  - `snapshot` 非 `WorldSnapshot` → `UNKNOWN` + `invalid_snapshot`（安全降级）。
  - `config` 非 `None` 且非 `SituationReportConfig` → `TypeError`（配置类型错误显式拒绝）。
- `SituationReporter(config=None)`
  - 持有不可变配置；`reporter.report(snapshot, now_ms)` 等价于 `report_situation(snapshot, now_ms, config)`；`reporter.config` 只读返回配置；无状态、无线程/设备/语音依赖。
  - 本卡不提供 `report_from_observation`：M3M 的观察必须先经既有 fail-closed 适配器变成 `WorldSnapshot`，播报器只消费经门禁的快照，不绕过视觉门禁或直接消费原始观察。

### 输出 `SituationReport`（frozen Pydantic，`extra="forbid"`）

| 字段 | 类型 | 语义 |
|---|---|---|
| `claim_scope` | 常量 `"visible_entities_only"` | 明确只是画面内可见实体的只读播报，不是 E5/动作/安全结论 |
| `text` | `str` | 确定性中文短句（见 §5） |
| `status` | `ReportStatus` | `fresh` / `stale` / `unknown` |
| `reason` | `ReportReason` | `ok`、`snapshot_stale_flag`、`future_timestamp`、`age_exceeded`、`ui_state_unknown`、`snapshot_low_confidence`、`invalid_now_ms`、`invalid_snapshot` |
| `facts` | `SituationFacts` | 结构化事实；fail-closed 时所有评估字段为 `None`（不冒充实测计数） |
| `limitations` | `tuple[str, ...]` | 始终包含“仅画面内可见实体/屏外未知”“屏幕相对方向非朝向非屏外”“不能据此判定存活或安全”等限制，并按场景追加几何/模式/空结果限制 |
| `counts_summary` | `str` | 新鲜时固定中文计数摘要 `自身X、队友X、可见敌人X、刺球X、可吃目标X`；fail-closed 时为 `未评估（当前无有效新鲜快照）` |

`SituationFacts` 字段（默认 `None`，新鲜时填充）：

- `mode: str | None`（新鲜时原样来自快照，可为 `"unknown"`；fail-closed 时 `None`）
- `ui_state: GameUiState | None`（仅新鲜时填充）
- `age_ms: int | None`（`now_ms - timestamp_ms`；now 或快照无效时 `None`）
- `counts: EntityCounts | None`（`own`/`teammate`/`enemy`/`spike`/`edible_target` 及 `.total`）
- `total_visible_entities: int | None`
- `ignored_low_confidence: int | None`、`ignored_no_cells: int | None`、`ignored_unknown_kind: int | None`
- `invalid_position_cells: int | None`（仅在已声明空间/宽高且存在可见敌方时实际检查坐标；未检查时为 `None`，检查且合法为 `0`）
- `nearest_enemy: NearestEnemyFact | None`
- `position_space: PositionSpace | None`（来自配置；默认 `None`）

`NearestEnemyFact`：

- `direction: ScreenDirection`（`right/down_right/down/down_left/left/up_left/up/up_right`）
- `direction_zh: str`（`右/右下/下/左下/左/左上/上/右上`，与 `direction` 强校验一致）
- `distance_px: float`（`>= 0`，像素单位，四舍五入到 1 位小数）
- `distance_unit: "px"`（常量）
- `position_space: PositionSpace`（实际计算所用的声明空间）
- `basis: "own_centroid_to_nearest_enemy_cell_center"`（明确几何基准）

## 3. 实体计数与忽略规则

对快照 `entities` 按输入顺序逐项处理：

1. 只接受实体种类 `own` / `teammate` / `enemy` / `spike` / `edible_target`；`EntityKind.UNKNOWN` 计入 `ignored_unknown_kind`，不参与计数/几何。
2. 实体 `confidence < min_confidence` → `ignored_low_confidence += 1`，不参与计数/几何。
3. 实体置信度达标但没有 `cells` → `ignored_no_cells += 1`。
4. 实体的 cell 中没有任何 `cell.confidence >= min_confidence` → `ignored_low_confidence += 1`（fail-closed 的 cell 级低置信过滤）。
5. 否则该实体计入对应计数一次；其高置信 cells 参与几何（`own` 的全部高置信 cells 用于自身位置；`enemy` 的全部高置信 cells 用于最近敌方 cell）。同一实体的多个 cells 不重复计实体数。

**不读取** `entity_uid`、`uid_provider`、`uid_verified`、`entity_id`、`cell_id` 进行身份/赛季/内吐推断，也不将它们写入任何输出字段或文本。`WorldSnapshot` 的 provider/provider_verified 不影响播报事实；已验证 UID 与无 UID 的相同几何快照产生完全相同的报告。

## 4. 几何、方向与距离前提

仅当同时满足：`counts.enemy > 0`、`position_space` 非 `None`、`screen_width` 与 `screen_height` 均为正有限数时，才尝试几何计算：

1. **坐标校验与像素化**
   - `normalized_screen`：每个参与 cell 的 `(x, y)` 必须有限且在 `[0, 1]` 闭区间；像素坐标 `(x * screen_width, y * screen_height)`（因此方向/距离已考虑屏幕宽高比）。
   - `pixels`：每个参与 cell 必须有限且在 `[0, screen_width] × [0, screen_height]` 闭区间；像素坐标即原值。
   - 任一参与 cell 坐标越界/非法 → 不跳过该 cell，而是整体省略最近敌方事实，`invalid_position_cells` 记录越界 cell 数，并追加 limitation；计数仍保留（计数不依赖位置）。
2. **自身位置**：所有合格 `own` cells 的像素坐标**算术平均值**（质心）。无合格 own cell → 省略最近敌方事实并写 limitation（`缺少有效的自身可见 cell 位置`）。
3. **最近敌方 cell**：所有合格 `enemy` cells 中到自身质心欧氏距离最小者；距离相同保留快照/实体/cell 输入顺序中先出现者（确定性 tie-break）。距离四舍五入为 1 位小数像素值。
4. **八方向**：以像素差 `(dx, dy)` 用 `atan2(dy, dx)` 取顺时针角度（屏幕原点左上，`+x` 向右，`+y` 向下），每 45° 一个半开扇区，扇区中心为右/右下/下/左下/左/左上/上/右上；恰好 22.5° 边界归顺时针下一个扇区（例：22.5° 为右下，337.5° 为右）。`|dx|,|dy| <= 1e-9` 视为距离为零，方向无定义，整体省略该事实并写 limitation。
5. **输出语义**：`direction`/`direction_zh` 是**屏幕相对方向**，不是角色朝向、不是移动方向、不是地图/对局朝向；不代表屏外信息。距离是声明坐标空间换算后的像素估计，不是官方地图距离或真实世界距离。`limitations` 始终声明“仅画面内可见实体/屏外目标未知/方向为屏幕相对八方向不是角色朝向/不能据此判定存活或安全”。

几何缺失时不编造：仅在 `counts.enemy > 0` 时文本追加“最近敌方方向与距离不可用。”并在 `limitations` 写入具体原因（未声明空间/缺宽高/缺自身/坐标非法/距离为零/缺敌方位置）。

## 5. 确定性中文模板与 limitations

文本无随机、无时间依赖，片段顺序固定：

- 模式前缀：`snapshot.mode == "unknown"` → `模式未知。`；否则 `模式：{mode}。`（不推断模式；未知模式时 limitations 追加“模式未知且未推断模式”）。
- 计数：总数为 0 → `画面内未检测到可见实体。`；否则 `画面内可见：自身{n}个、队友{n}个、敌人{n}个、刺球{n}个、可吃目标{n}个。`
- 忽略低置信：若 `ignored_low_confidence > 0` → `已忽略低置信实体{n}个。`（忽略计数同时完整写入 `facts`）。
- 最近敌方：`nearest_enemy` 存在 → `最近可见敌方细胞位于屏幕相对{方向}方向，约{距离:.1f}像素。`；否则若 `counts.enemy > 0` → `最近敌方方向与距离不可用。`
- 安全边界：结尾固定 `不能据此判定存活或安全。`

基础 limitations（始终）：

1. `仅统计画面内可见实体；屏外目标、隐藏信息与未检测内容未知。`
2. `方向为屏幕相对八方向，不是角色朝向，也不代表屏外信息。`
3. `画面内可见实体与空结果均不能用于判定自身存活或是否安全。`
4. `只使用置信度达到阈值且具有可见 cell 的实体；低置信、无可见 cell 或未知类型已忽略。`

按场景追加：模式未知、空实体不等同于存活/安全、未声明 `position_space`、缺屏幕宽高、未检测到可见敌人、坐标非法、缺自身位置、距离为零等。

示例：

- 新鲜、空实体、模式未知：
  `模式未知。画面内未检测到可见实体。不能据此判定存活或安全。`
- 新鲜、模式已知、1 个自身 + 1 个可见敌人（正常屏幕相对方向）：
  `模式：巨星大逃杀。画面内可见：自身1个、队友0个、敌人1个、刺球0个、可吃目标0个。最近可见敌方细胞位于屏幕相对右方向，约192.0像素。不能据此判定存活或安全。`

## 6. Fail-closed 表

| 条件 | `status` | `reason` | `facts` 评估字段 | 文本行为 |
|---|---|---|---|---|
| 非法配置（负年龄、越界置信度、width/height 不成对、dims 无 space、额外字段等） | — | 构造时 `ValidationError` | — | 显式拒绝 |
| `now_ms` 非 int / bool / 负数 | `unknown` | `invalid_now_ms` | 全部 `None` | “时间参数无效…无法确认可见实体、存活或安全状态” |
| `snapshot` 非 `WorldSnapshot` | `unknown` | `invalid_snapshot` | 全部 `None` | “快照无效…” |
| `snapshot.stale=True` | `stale` | `snapshot_stale_flag` | counts/nearest/ignored/`None` | 过期；不报告实体/存活/安全结论 |
| `now_ms < timestamp_ms`（age < 0，未来/时钟倒退） | `stale` | `future_timestamp` | 同上 | “快照时间晚于当前时间…” |
| `age > max_age_ms` | `stale` | `age_exceeded` | 同上，`age_ms` 为实际超时值 | “超过最大时效{N}毫秒…” |
| `ui_state == UNKNOWN` | `unknown` | `ui_state_unknown` | 全部 `None` | “界面状态未知…” |
| `snapshot.confidence < min_confidence` | `unknown` | `snapshot_low_confidence` | 全部 `None` | “快照置信度低于阈值{阈值:.2f}…” |
| 新鲜且其余通过 | `fresh` | `ok` | 完整计数/忽略/几何字段 | 见 §5；空实体不声称存活/安全 |

边界：`age == max_age_ms` 接受，`age == max_age_ms + 1` 拒绝；`now_ms == timestamp_ms` fresh；`snapshot.confidence == min_confidence`、`entity.confidence == min_confidence`、`cell.confidence == min_confidence` 均接受（低于则拒绝/忽略）。所有 fail-closed 报告的 `facts.counts/total_visible_entities/ignored_*/nearest_enemy` 均为 `None`，`counts_summary` 为 `未评估（当前无有效新鲜快照）`，文本不出现任何实体计数句或最近敌方句；limitations 明确不可用原因。

## 7. 与 `report_situation` 命令及未来语音接线的边界

- 本卡**不接入** `IntentParser`/`VoiceRuntime`/TTS/播报队列；`knowledge/commands.zh.yaml` 中 `report_situation` 仍为 `planned`，不修改 intent 状态或任何其他知识/共享文件。
- 后续语音/文本接线任务必须自行保证：`停/取消/别动` 仍最高优先级并中断播报；TTS 缓存 miss 继续 fail-closed（不联网/不调用 LLM）；播报冷却/去重；只消费新鲜报告；`unknown/stale` 只播报未知提示、不播报旧状态或实体信息。
- 当前 M3M/M3Q 页面级快照 `entities=[]`，因此播报器会如实输出“画面内未检测到可见实体”并说明模式未知（如 `mode="unknown"`），不声称存活/安全；未来实体/模式检测连接后必须继续遵守本卡的可见性与坐标声明约束，不绕过视觉门禁。
- 本模块不产生控制动作、不参与 M6 observe→advise 的决策放行，也不改变 M5/M6 的授权/阻塞状态。

## 8. 测试与验证

- 新增 `tests/planning/test_situation_report.py`：**27 passed**，覆盖：
  - 配置默认值/合法组合与全部非法配置显式拒绝；
  - 新鲜空实体 ≠ 存活/安全、模式未知前缀、计数摘要；
  - 计数只含合格 kind/实体置信度/cell 置信度，覆盖低置信实体、低置信 cell、全低置信 cells 实体、无 cells、未知 kind 的忽略计数；
  - 阈值边界（快照/实体/cell 置信度等于阈值接受、低于忽略）、stale/future/超时 `<= max` 接受与 `+1ms` 拒绝、`stale=True`、`max_age_ms=0` 边界、与 `WorldSnapshot.is_fresh` 一致；
  - `ui_state UNKNOWN`、低置信快照不泄漏实体/最近敌方/模式；
  - 归一化 1920×1080 八方向与像素八方向、宽高比对方向的影响（避免直接按归一化 atan2 误判）、22.4°/22.6°/67.4°/67.6°/337.4°/337.6° 扇区边界、像素/归一化闭区间边界；
  - 多 own cell 质心、多 enemy cell 最近选择、等距先到先得 tie-break、低置信 cell 不参与几何；
  - 缺自身/缺敌方/未声明 `position_space`/缺宽高/坐标越界/零距离的省略事实与 limitation；缺自身但敌方存在、无敌方时不输出“不可用”；
  - 已验证 UID/entity_id/cell_id 不泄漏且不改变报告（UID 与无 UID 快照报告相等）；
  - 确定性同输入同输出、快照/配置不被修改、输出 frozen 且无动作字段；
  - `SituationReporter` 包装与类型校验、`now_ms`/快照非法 fail-closed；
  - AST 检查规划模块与 `__init__` 不导入 socket/subprocess/urllib/http/requests/httpx/openai/anthropic/transformers/torch/onnxruntime/llama/llm/设备/视觉/语音/运行时/技能/`qiuqiu.review`/winsound/sounddevice/pyttsx3/adb/scrcpy；monkeypatch 禁止 socket/subprocess/time.sleep 后全功能通过。
- 全仓 `pytest --tb=short`：**1125 passed, 2 skipped**；`ruff check src tests tools`：**All checks passed!**；未访问设备/网络，未调用 LLM/TTS，未执行任何动作，未提交音频/截图/模型/个人数据。

## 9. 已知限制与后续

- 播报依赖上游 `WorldSnapshot` 的 `entities`/`mode`/`confidence`/`ui_state` 正确性；本模块不做视觉/实体检测，当前真实链路仍只有页面级快照（无实体/无模式识别）。
- 方向只基于声明坐标空间中的自身可见 cell 质心与最近敌方 cell 中心；不做朝向/速度/屏外预测，不处理遮挡/多帧跟踪/地图坐标。
- cell 级置信度过滤是对“可见 cell”的 fail-closed 收紧；若实体仅有低置信 cell，它会被记入 `ignored_low_confidence` 而不参与计数/几何。
- 模式字段原样回显快照字符串（`"unknown"` 明确报未知），不猜测/不校验业务模式名称；游戏版本/profile 校验由上游快照负责。
- 无 TTS/语音/意图接线，无播报冷却/去重/停止抢占；这些属于后续语音运行时任务，不能把本模块的离线报告等同于实机语音验收。
