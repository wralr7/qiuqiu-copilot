# M5A — E5/E7 回放标注与双标注一致性工具（离线）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`c65f508`。
- 范围：**离线**回放标注模型、外部 PTS 事件对齐、模板、双标注一致率判定与 JSON CLI；**未访问设备/模拟器/ADB/网络、未启动子进程/游戏输入、未解码或写入任何视频/截图、未执行/验证任何技巧动作**；未提交原始素材或个人数据。
- 新增：`src/qiuqiu/review/__init__.py`、`src/qiuqiu/review/replay_annotation.py`、`tools/review/__init__.py`、`tools/review/replay_annotate.py`、`tests/review/test_replay_annotation.py`、本文件。未改 `knowledge/*.yaml`、`STATE.md`、`AGENTS.md`、`pyproject.toml` 或其他已合并门禁。
- 依据：[validation-plan.md](../research/validation-plan.md) §7 E5（统一阶段、逐帧标注、双标注 ≤2 帧 / ≥80%）与 §9 E7（结构化只读观察记录）。

## 1. 定位：只是标注工具，不是动作验证或对局授权

本工具只回答一个本地工具问题：**两份对同一匿名回放的独立阶段标注，是否足够一致，可供后续人工复核/因果复现流程使用**。`AnnotationAgreement.eligible == true` 只表示通过了 `≤2 帧` 与 `≥80%` 的标注一致性门（`claim_scope = "annotation_consistency_only"`），**不代表**：

- 某个高阶动作（勾球/外包/弓箭等）已被验证、可执行或可写入 `verified_for_version`；
- E5 已完成（E5 还需要真实样本、成功/失败案例、冻结 hypothesis/证据等级）；
- M5 或 M6 已获授权、可进入真实对局、可自动操作账号或发送输入；
- 任何社区假说升级为事实。

本包不包含任何动作执行器、设备接口、网络接口、视频解码或游戏输入代码；所有不确定/缺失字段保持 `None`（unknown），不猜测、不推断。

## 2. 模型与字段

全部模型为严格 Pydantic 模型（`extra="forbid"`、frozen）：

| 模型 | 字段 | 约束/语义 |
|---|---|---|
| `StageLabel` | `PREP/S1/S2/S3/FEED/MERGE/RESULT/ABORT` | 与 validation-plan §7.2 一致的统一阶段词表；`STAGE_ORDER` 为 `PREP,S1,S2,S3,FEED,MERGE,RESULT,ABORT` |
| `ReplayFrameRef` | `frame_index: int`、`pts_ms: float` | `frame_index >= 0`、`pts_ms >= 0` 且有限；仅引用显式外部 PTS |
| `StageInterval` | `stage`、`start_frame`、`end_frame` | **半开区间 `[start_frame, end_frame)`**；`0 <= start_frame < end_frame <= frame_count`；区间内所有帧归属该 stage |
| `FrameTimingSummary` | `frame_count`、`first_pts_ms`、`last_pts_ms` | 没有完整 PTS 表时的摘要；单帧须 `first == last`，多帧须 `last > first`；`duration_ms` 为派生属性 |
| `ReplayMetrics` | `relative_angles_deg`、`relative_distances_norm`、`tap_count`、`long_press_count`、`press_duration_ms`、`stop_to_spit_frame_gap`、`key_input_frame_gap`、`duration_ms`、`remaining_cells`、`target_consumed`、`landmarks_norm` | 对应 E5 §7.3 可解释指标；全部可缺省且默认 `None`（未测/未知），**不会从其他字段推断**；角度限 `[-360,360]`，次数/间隔/时长/距离非负，归一化点 `landmarks_norm` 限 `[0,1]²`；`target_consumed` 为 `true/false/null` 三态 |
| `ReplayEvent` | `timestamp_ms`、`kind`、可选 `x`/`y`/`pointer`/`label` | 外部结构化事件；`timestamp_ms >= 0` 有限；`kind` 小写 token（`touch_down`/`input`/`observation` 等）；`x/y` 必须同时给出或同时为 `null`，均为 `[0,1]` 归一化坐标；`pointer >= 0`；`label` 限长 128 且做敏感内容检查 |
| `AlignedReplayEvent` | `event_index`、`event`、`frame_index`、`frame_pts_ms`、`offset_ms`、`status`、`is_future` | 对齐结果；`status` 为 `aligned`/`before_first_frame`/`after_last_frame`；`is_future` 仅 `after_last_frame` 为真 |
| `ReplayAnnotation` | `schema_version`、`source_id`、`frame_count`、`frame_pts_ms`、`frame_timing_summary`、`intervals`、`annotator_id`、`success`、`metrics`、`notes`、`aligned_events` | 严格标注；`schema_version="m5a-replay-annotation-v1"`；`source_id`/`annotator_id` 为匿名小写别名（`^[a-z][a-z0-9_-]{2,63}$` 且禁止 `uid/nickname/account/serial/phone/mobile/qq` 等身份标记）；`success` 为 `true/false/null` 三态（`null`=unknown）；`metrics` 严格 `ReplayMetrics`；`notes` 可空、最长 2000 且敏感检查；`aligned_events` 可由 `align_events_to_frames` 生成并在校验时按 `frame_pts_ms` 重算比对 |

`ReplayAnnotation` 校验规则：

1. `frame_count` 在 `[1, 1_000_000]`；若给出 `frame_pts_ms`，长度必须等于 `frame_count`，非负有限且**严格递增**（重复/倒退拒绝）；若同时给出 `frame_timing_summary`，其 `frame_count`/首末 PTS 必须与帧表一致；PTS 表与摘要可二选一或同时提供，二者都缺时仅能按帧号比较（不能做事件对齐）。
2. `intervals` 非空；按给定顺序必须不重叠（允许相邻，`prev.end <= next.start`）、均在 `[0, frame_count)` 内、每个 stage 最多出现一次。
3. 非 ABORT 阶段必须按 `PREP → S1 → S2 → S3 → FEED → MERGE → RESULT` 严格递增；首段必须是 `PREP`。
4. 必须以 **恰好一个** 终态结束：`RESULT` 或 `ABORT`；二者**互斥**，缺终态拒绝；`ABORT` 只能作为最后一段。
5. `success=true` 只能与 `RESULT` 同用且不得有 `ABORT`；`success=false/null` 可与 `RESULT` 或 `ABORT` 同用。未知结果用 `RESULT + success=null` 表示，不猜测。
6. 允许阶段之间存在未标注帧（`stage_sequence` 中为 `None`）；双标注一致率会把这些帧按 `None` 参与逐帧比较。
7. `aligned_events` 非空时必须提供 `frame_pts_ms`，`event_index` 从 0 连续，且必须与按 `frame_pts_ms` 重新对齐的结果完全一致（防伪造/过期对齐）。

JSON 往返：`ReplayAnnotation.model_validate_json(annotation.model_dump_json()) == annotation`，`AnnotationStore.save/load` 亦保持等价；枚举序列化为字符串值，元组序列化为数组后无损恢复。

## 3. 敏感字段与输入边界（fail-closed）

- **任意额外字段**均被拒绝：`ReplayAnnotation`、`StageInterval`、`FrameTimingSummary`、`ReplayMetrics`、`ReplayEvent`、`AlignedReplayEvent`、`ReplayFrameRef`、`NormalizedPoint` 全部 `extra="forbid"`；`uid`、`nickname`、`local_path`、`path`、`device_serial`、`player_name`、`openid` 等键即使值为空也拒绝。
- **别名字段**（`source_id`/`annotator_id`）只允许小写匿名 token，自动拒绝数字 UID、中文昵称、空格、斜杠/反斜杠路径、点号、邮箱样式、大小写混合及 `uid/nickname/account/serial/...` 标记；不存在“原图路径”字段。
- **自由文本**（`notes`/`label`）做保守启发式扫描，拒绝 Windows 盘符路径、UNC、`~/`、`/home/` `/users/` `/tmp/` 等 Unix 路径、`file://`、相对 `../`、`screenshots/`/`captures/`/`videos/` 路径、`@handle`、带标签的 `uid/account/nickname/serial/phone`、中文 `账号/昵称/设备序列号/序列号/玩家id`、以及 9 位以上连续数字。
- 说明：无法从任意匿名自由文本中识别**没有标签的绰号**；因此流程要求标注者使用匿名别名、不写昵称或任何个人身份信息，这是工具边界而非自动匿名化保证。
- **错误脱敏**：`ReviewValidationError.errors` 只含字段位置、错误类型与固定消息；`extra_forbidden` 不回显额外键名，不包含被拒绝的值、原始路径、notes、metrics 数值。CLI 输出同样只给脱敏摘要。
- **严格 JSON 读取**：UTF-8（允许 BOM）、最多 4 MiB、拒绝重复键、拒绝 `NaN`/`Infinity`/`-Infinity`、拒绝非对象根；写入仅接受 `.json` 后缀并原子替换，避免写出图片/视频类资产。
- **数值严格性**：整数字段拒绝 `bool`/字符串/浮点；布尔字段拒绝 `0/1`/字符串；PTS/度量接受 JSON 数字（int/float）但拒绝 `bool`、字符串、非有限值。

## 4. 外源 PTS 事件对齐

`align_events_to_frames(frame_pts_ms, events)`（以及 `ReplayAnnotation.align_events(events)`）：

- 帧 PTS 必须由调用方显式给出（非空、非负、有限、**严格递增**）；重复/非单调/负数/非数字一律 `ReviewValidationError`，不自动排序/去重、**不假设固定 FPS**。
- 使用 `bisect_right(pts, timestamp) - 1` 精确定位最近前帧；帧 `i` 的时间区间为 `[pts[i], pts[i+1])`（半开）。
  - 事件时间戳**恰好等于**某帧 PTS → 归属该帧，`offset_ms = 0`（包括最后一帧）。
  - 位于两帧之间 → 归属前一帧，`frame_index=i`、`frame_pts_ms=pts[i]`、`offset_ms=timestamp-pts[i] >= 0`。
  - 早于首帧 PTS → `before_first_frame`，`frame_index/frame_pts_ms/offset_ms=None`，`is_future=False`。
  - **严格晚于**末帧 PTS → `after_last_frame`，无帧映射，`is_future=True`（未来事件不被硬塞给末帧）。
- 事件保持输入顺序；每个结果携带 `event_index`、原始事件（含 `kind`/归一化 `x,y`/`pointer`/`label`）及对齐信息。空事件返回空元组；非法事件逐项报错（错误定位 `events[i]`，不回显敏感值）。
- `ReplayAnnotation` 没有 `frame_pts_ms` 时调用 `align_events` 直接报错（不能猜 FPS 或伪造帧表）。

## 5. 模板生成

`build_annotation_template(source_id, *, frame_pts_ms=None, frame_count=None, annotator_id=None, events=None, include_e5_metrics=True) -> dict`：

- 纯函数、**不写任何文件、不读取任何原图**；只由显式帧 PTS 或帧数（至少给一个；二者都给时长度必须一致）生成模板。
- 输出与 `ReplayAnnotation` 同 schema 的 JSON 对象：`schema_version`、`source_id`、`frame_count`、`frame_pts_ms`（或 `null`）、`frame_timing_summary`（有 PTS 时自动由首末 PTS 生成，否则 `null`）、`annotator_id`（未指定时 `null`，需填写）、`success: null`、`metrics`（全部 E5 指标键为 `null`；`include_e5_metrics=False` 时为 `{}`）、`notes: null`、`intervals`（按 `STAGE_ORDER` 的 8 个空阶段槽，`start_frame`/`end_frame` 为 `null`）、`aligned_events`（仅当给出事件且同时给出帧 PTS 时按上节对齐填入）。
- 模板**有意不是最终合法标注**：空阶段槽/空 `annotator_id` 会被 `validate` 按 fail-closed 拒绝；填写者需为实际使用的阶段填入区间并删除未用空槽。
- 不生成 contact sheet、不解码/输出图像；CLI 只允许 `.json` 输出路径，所有输出应由调用方放在临时或 ignored 目录，绝不写入仓库素材。

## 6. 双标注一致性判据（validation-plan §7.3）

`compare_annotations(a, b) -> AnnotationAgreement`（`AnnotationStore.compare_files` 读取文件后调用）：

1. **输入合法性**：任一侧空、损坏、缺字段、额外/敏感字段或类型错误 → `eligible=False`，`reasons` 含 `invalid_annotation_a`/`invalid_annotation_b`，`errors` 为脱敏错误；不抛异常、不宣称通过。
2. **同源**：`source_id` 必须一致，否则 `source_mismatch`。
3. **独立双人**：`annotator_id` 必须不同，否则 `same_annotator`（不允许同一别名自我比较）。
4. **帧数一致**：`frame_count` 必须相同，否则 `frame_count_mismatch`；此时 `agreement_rate=None`、`boundary_passed/sequence_agreement_passed=False`，不做伪比较。
5. **时间线一致**：两侧都有 `frame_pts_ms` 时须逐项完全相等；否则若都有 `frame_timing_summary` 须完全相等；两侧都无 PTS/摘要时以 `frame_count` 为基准（`timeline_basis="frame_count"`）；一侧有另一侧缺或值不等 → `timeline_mismatch`。`agreement_rate` 仍可作诊断计算，但 **eligible 恒 False**。
6. **阶段集合**：报告 `shared_stages`、`only_in_a`、`only_in_b`；任一非空 → `stage_mismatch`（缺失/多出 stage 即使帧一致率很高也不 eligible）。
7. **终态互斥**：一侧 `RESULT` 另一侧 `ABORT` → `terminal_mismatch` 且 `mutually_exclusive_stages=(RESULT, ABORT)`；不 eligible。
8. **边界 ≤2 帧**：对每个共同 stage 计算 `start_frame` 与 `end_frame` 的绝对差（`StageBoundaryDiff`），`boundary_max_diff = max(所有 start_diff/end_diff)`；要求 `boundary_max_diff <= 2`，否则 `boundary_exceeds_limit`。
9. **阶段序列一致率 ≥80%**：由半开区间构造逐帧阶段序列（未标注帧为 `None`），`matching_frames / frames_compared` 为一致率；用整数精确判定 `matching_frames * 5 >= frames_compared * 4`（避免浮点边界误差；例如 `4/5` 恰好 0.80 通过、`7/10` 失败）；否则 `sequence_agreement_below_threshold`。
10. `eligible = (reasons == ())`；所有条件同时满足才为 `True`。报告同时给出 `agreement_rate`、`matching_frames`、`frames_compared`、`boundary_diffs`、`boundary_max_diff`、`boundary_passed`、`sequence_agreement_passed`、`shared_stages/only_in_a/only_in_b/mutually_exclusive_stages`、`terminal_mismatch`、`timeline_basis`、`unlabeled_frames_a/b` 及阈值常量；`claim_scope` 恒为 `"annotation_consistency_only"`。

判定公式与 [validation-plan.md](../research/validation-plan.md) §7.3 一致：**阶段边界帧差 ≤2 帧且阶段序列一致率 ≥80%** 才进入后续因果复现；否则重标或判为不可用。本工具不声称 E5 已通过。

## 7. `AnnotationStore` 与 CLI

`src/qiuqiu/review/replay_annotation.py` 提供：

- `AnnotationStore.validate_data(data) -> ReplayAnnotation`、`load(path)`、`save(annotation, path)`、`compare_files(a_path, b_path) -> AnnotationAgreement`。
- `load_strict_json_file(path, max_bytes=...)` / `write_json_file(path, payload, ...)`：只读/只写 JSON，4 MiB 上限、重复键/非有限值拒绝、`.json` 后缀与原子写。

CLI `tools/review/replay_annotate.py`（纯标准库 + `qiuqiu.review`，不导入 `socket/subprocess/urllib/http/requests/qiuqiu.device/qiuqiu.vision/qiuqiu.skills/qiuqiu.speech/qiuqiu.runtime`）：

```powershell
# 1) 模板：显式帧 PTS 文件 + 可选事件文件；只写到调用方指定的临时/ignored 目录
.venv\Scripts\python.exe tools\review\replay_annotate.py template `
  --source-id clip-001 --annotator-id annotator-a `
  --frame-pts .\tmp\frames.json --events .\tmp\events.json `
  --output $env:TEMP\qiuqiu-review\template.json

# 或不提供原图/PTS、仅按帧数生成（没有帧 PTS 时事件对齐不可用）
.venv\Scripts\python.exe tools\review\replay_annotate.py template `
  --source-id clip-002 --frame-count 300 --no-e5-metrics

# 2) 严格校验（空模板/错误字段/敏感字段 fail-closed）
.venv\Scripts\python.exe tools\review\replay_annotate.py validate `
  --input $env:TEMP\qiuqiu-review\annotation-a.json

# 3) 双标注一致性（输出结构化 JSON；可同时写入 --output）
.venv\Scripts\python.exe tools\review\replay_annotate.py compare `
  --a $env:TEMP\qiuqiu-review\annotation-a.json `
  --b $env:TEMP\qiuqiu-review\annotation-b.json `
  --output $env:TEMP\qiuqiu-review\agreement.json
```

- 输入辅助文件：`--frame-pts` 为 JSON 数组或 `{"frame_pts_ms":[...]}`；`--events` 为 JSON 数组或 `{"events":[...]}`。均使用严格 JSON 读取。
- 退出码：`template` 成功 0 / 输入错误 2；`validate` 合法 0 / 非法 2；`compare` 合法且 eligible 0 / 合法但不 eligible 1 / 输入损坏或非法 2。
- 输出：`template` 无 `--output` 时 stdout 直接输出模板 JSON；有 `--output` 时 stdout 输出脱敏摘要（不包含路径）。`validate` 输出 schema/source/annotator 别名/帧数/阶段序列/终态/success/事件数摘要，不输出 notes 或 metrics 数值。`compare` 输出完整 `AnnotationAgreement` JSON（无路径、无 notes/原始值）。
- 所有写操作仅接受 `.json` 后缀并原子替换；工具不会自动创建图片/视频/contact sheet，也不会写入仓库资产或 ignored 目录以外的位置（由调用方显式指定路径）。

## 8. 测试与验证

- 新增 `tests/review/test_replay_annotation.py`：**153 passed**，覆盖：
  - StageLabel/STAGE_ORDER；合法字段与 JSON/Store 往返；半开区间；非法区间/顺序/重叠/越界/重复/缺失终态/RESULT-ABORT 互斥/ABORT 非末段/success 三态及非法布尔；metrics 未知默认 `None` 与范围/额外字段拒绝；
  - 别名与 notes/label 敏感路径/身份标记拒绝、匿名中文备注允许、错误脱敏不回声；严格 JSON 重复键/NaN/Infinity/非法 UTF-8/非对象根/超限/缺失；
  - frame PTS 严格递增/有限/长度/类型检查；summary 一致性/边界；
  - 事件对齐精确边界（等于帧 PTS、帧间、早于首帧、等于末帧、晚于末帧/future）、无固定 FPS 的不规则 PTS、输入顺序保留、重复/非单调帧 PTS 拒绝、非法事件拒绝、对齐结果与标注重算防篡改；
  - 模板（PTS/事件/仅帧数/无 E5 指标/无原图、无文件写入）、填充后校验与对齐复算；
  - 双标注一致：完全相同 eligible、**0.80 恰好通过 vs 低于失败**、**边界差 2 通过 vs 3 失败**、缺失/多出 stage、RESULT/ABORT 互斥、帧数/时间线不一致、source/annotator 不一致、空/损坏/敏感输入脱敏 fail-closed；
  - CLI 三子命令临时目录往返、退出码与脱敏输出；monkeypatch 禁止 `socket/subprocess/time.sleep` 后全部功能正常；AST 检查 review 模块与 CLI 不导入设备/网络/动作包。
- 全仓 `pytest --tb=short`：**1091 passed, 2 skipped**；`ruff check src tests tools`：**All checks passed!**；未访问设备/网络，未执行任何动作。

## 9. 已知边界与后续

- 这是**离线标注基础设施**，不是实机采集、动作执行或验证结论；没有任何对局、触摸、ADB、scrcpy、语音或网络行为。
- 尚未生成 contact sheet / 缩略图，未解码任何视频或截图；模板只处理调用方提供的帧 PTS/事件 JSON。后续如确需 contact sheet，必须在独立任务卡中实现并只写调用方指定的临时/ignored 目录，禁止写入仓库素材。
- 自由文本敏感扫描是保守启发式，不能保证识别任意未加标签的昵称；流程要求使用匿名别名并人工避免个人信息。
- 真实 E5/E7 仍需后续采集与人工双标注：至少 10 个成功 + 10 个失败案例（validation-plan §7.1）、E7 只读观察记录、以及受控复现/授权门禁；本工具不改变 M5/M6 的阻塞状态，也不把社区假说升级为事实。
