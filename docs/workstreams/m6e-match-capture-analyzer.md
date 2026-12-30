# M6E — 真实对局录像自动分段与 E7 观察摘要（离线）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`4d9d784`。
- 范围：**离线**只读分析 H.264 + 包时间线并生成脱敏 E7 观察摘要；**未访问设备/模拟器/ADB/网络、未调用 LLM、未执行或发送任何动作**；只读 ignored `D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\` 做真实基准；**未提交原图/视频/模型/个人数据**。
- 新增：`src/qiuqiu/review/match_capture.py`、`tools/review/analyze_match_capture.py`、`tests/review/test_match_capture_analyzer.py`（21 项）、脱敏聚合 JSON `tools/vision_bench/results/match3_e7_summary.json`、本文件。未改 M6B/M6D/M3 系列门禁、`knowledge/*.yaml`、共享文件或设备/语音代码。
- 依据：M6A run3 真实对局捕获（`match3_capture.h264` + `match3_capture_packets.jsonl`），M6B HUD/结算/其他分类器，M6D 可选背景位移估计器。

## 1. 定位与不声称的内容

本模块把一次原始捕获（H.264 + 逐包时间线）自动转成**页面级状态分段与聚合观察摘要**，供 E7 复核与后续工作流复用，不再逐帧人工翻看。它：

- 只调用 M6B `ConservativeMatchStateClassifier` 产出每帧页面状态（`IN_MATCH_HUD` / `RESULT_OR_OVERLAY` / `LOADING_OR_MENU` / `UNKNOWN`），按连续状态切段；
- 可选对相邻高置信 HUD 帧调用 M6D `estimate_playfield_motion`，只汇总**背景像素平移**统计（`claim_scope="background_translation_only"`），**不是角色/相机绝对位移**；
- 不检测实体、球体、玩家、队友/敌人、UID、昵称、坐标、血量；**不从 HUD 猜模式、体重/分数、身份、段位积分、死亡原因或技巧评级**，这些字段在 `unknown_items` 中显式标为未知；
- 不返回/保存原图，不输出本机路径、UID、昵称或原始包值；不做任何输入、控制、语音、网络或 LLM 调用；
- 自动摘要**不替代 E5 双标注、人工复核、技巧验证或授权**。

## 2. 输入格式契约

### 2.1 H.264 文件

- 原始 Annex-B H.264 捕获文件（只读），由现有严格解码器 `iter_h264_file(..., strict=True)` 解码；不猜测 fps。
- 文件必须存在且为普通文件、字节数 `>0`；文件字节数必须等于时间线所有包 `size` 之和。

### 2.2 包时间线 JSONL（或显式包元数据列表）

每行一个 JSON 对象，允许空行；字段（`CapturePacket`，`extra="forbid"`）：

| 字段 | 类型 | 约束 |
|---|---|---|
| `index` | int（非 bool） | `>=0`，从首个包的 index 起严格连续递增（允许起点非 0，但必须连续） |
| `pts_us` | int（非 bool） | `>=0`，微秒；非 config 帧的外源时间戳为 `pts_us/1000.0` ms |
| `size` | int（非 bool） | `>0`，字节数；所有包（含 config）`size` 总和 == H.264 文件字节数 |
| `is_config` | bool | 严格 JSON 布尔；config 包不产生画面帧 |
| `is_key_frame` | bool | 严格 JSON 布尔；`is_config=True` 与 `is_key_frame=True` 互斥 |
| `header_elapsed_ms`（可选） | 有限数 | `>=0`，仅记录于包元数据，不用于帧时间戳 |
| `payload_done_elapsed_ms`（可选） | 有限数 | `>=0`，同上 |

严格性：重复 JSON key、`NaN`/`Infinity`、坏 UTF-8、非 JSON 对象、非精确 int/bool、额外字段、负数等一律拒绝并报 `MatchCaptureError`（CLI `status="invalid"`，exit 2）。空/缺失/不可读文件同样 fail-closed。

校验规则：

1. 包 `index` 严格连续，否则 `packet_index_not_sequential_at_<position>`；
2. `sum(size)` 必须等于 H.264 文件长度，否则 `packet_size_total_mismatch`；
3. 至少存在一个非 config 帧包，否则 `no_frame_packets`；
4. 非 config 包 `pts_us` 必须**严格递增**：重复 → `duplicate_frame_pts`，回退 → `regressed_frame_pts`；
5. config 包的 `pts_us` 不参与帧时间戳序列，也不产生画面帧/分类调用；只计入 `packet_count`、`config_packet_count` 与字节总长度；
6. 解码采用 `timestamps_ms = [p.pts_us / 1000.0 for p in frame_packets]`；解码帧必须与非 config 包**严格 1:1**：
   - 解码帧数 `>` 非 config 包数 → `decoded_frame_count_exceeded`；`<` → `decoded_frame_count_mismatch`；
   - `DecodedFrame.index` 必须等于 0-based 帧序号，否则 `frame_index_mismatch`；
   - `DecodedFrame.timestamp_ms` 必须等于 `pts_us/1000.0`（`abs_tol=1e-6`），否则 `frame_timestamp_mismatch`；
   - `frame.bgr` 必须是 `uint8`、三维、3 通道 ndarray，否则 `invalid_decoded_frame`；
   - 解码异常 → `decode_error`（生成器在 `finally` 中关闭）。

## 3. API 与数据模型

模块：`qiuqiu.review.match_capture`（`__all__` 导出下列对象）。

### 3.1 输入/校验

- `CapturePacket`（frozen、`extra="forbid"`、`allow_inf_nan=False`）：单包元数据模型；构造时即校验 index/pts/size/标志互斥/可选耗时。
- `load_capture_packets(path) -> tuple[CapturePacket, ...]`：严格读取 JSONL。
- `validate_capture_packets(packets, h264_size) -> (all_packets, frame_packets)`：校验顺序/字节总长/标志/PTS 并返回全部包与非 config 帧包。
- `MatchCaptureError(errors: Sequence[str])`：`.errors` 为脱敏错误码元组；空列表回退 `("match_capture_invalid",)`；不携带路径/原值/图像。

### 3.2 分段与摘要模型（均 frozen、`extra="forbid"`）

- `MatchCaptureSegment`
  - `state: MatchUiState`
  - `start_frame`, `end_frame`（**半开区间** `[start_frame, end_frame)`，`end_frame - start_frame == frame_count`）
  - `frame_count`
  - `start_pts_ms`, `end_pts_ms`：该段首帧/末帧的外源 PTS（`pts_us/1000`）
  - `start_elapsed_ms`, `end_elapsed_ms`：相对整段捕获首帧（首个非 config 帧）的 elapsed
  - `duration_ms = end_pts_ms - start_pts_ms`：**该段首帧到末帧的观测跨度**（不含末帧到下一段的间隔）
  - `confidence_min/mean/max`（round 4）
  - `reasons: tuple[str, ...]`：段内出现过的分类原因（去重排序）
  - `unresolved: bool`：仅 `state == UNKNOWN` 时为 `True`
- `MatchStateTransition`
  - `from_state`, `to_state`
  - `from_frame`, `to_frame`：相邻最大段边界帧（`from_frame = 前段.end_frame - 1`，`to_frame = 后段.start_frame`）
  - `from_pts_ms`, `to_pts_ms`, `from_elapsed_ms`, `to_elapsed_ms`
  - `gap_ms = to_pts_ms - from_pts_ms`（相邻边界帧的 PTS 间隔）
- `MotionValueStats`：`count/min/p50/mean/p95/max`（round 3；`p95` 用线性插值分位）
- `BodyMotionSummary`
  - `claim_scope = "background_translation_only"`
  - `evaluated_pairs`：仅“相邻两帧均为 `IN_MATCH_HUD`”的对数
  - `valid_pairs`, `invalid_pairs`, `valid_rate`（round 6）
  - `zero_motion_pairs`, `nonzero_motion_pairs`
  - `reason_counts`：**仅无效对的拒绝原因**（如 `low_correlation`、`scene_change_or_low_similarity`）
  - `dx_px`, `dy_px`, `magnitude_px`：仅对有效对统计；无有效对时为 `None`
  - `direction_counts`：有效对的方向标签计数（含“静止”）
- `MatchObservationSummary`（`status="ok"`、`schema_version="m6e-match-observation-v1"`）
  - 捕获：`h264_bytes`, `packet_count`, `config_packet_count`, `frame_packet_count`, `keyframe_packet_count`, `decoded_frames`, `first_pts_ms`, `last_pts_ms`, `total_span_ms`
  - 分段：`segments`, `transitions`, `state_counts`（四种状态全键）
  - HUD：`hud_segment_count`, `hud_frames`, `hud_total_duration_ms`（所有 HUD 段 `duration_ms` 之和）, `hud_frame_ratio`（`hud_frames/decoded_frames`, round 6）, `hud_confidence_min/mean/max`（无 HUD 时 `None`）
  - Result：`result_segment_count`, `result_frames`, `result_start_frame/pts/elapsed`, `result_end_frame/pts/elapsed`（首个 Result 段首帧与末个 Result 段末帧；无 Result 时 `None`；`result_end_frame` 为半开末端）
  - 其他：`loading_or_menu_frames`, `unknown_frames`, `other_frames = loading_or_menu_frames + unknown_frames`, `known_state_frames = decoded_frames - unknown_frames`, `known_state_ratio`
  - 未知与限制：`unknown_items`（`mode`, `weight_or_score`, `entities_or_players`, `uid_or_nickname`, `rank_points_or_skill_rating`, `death_cause`, `character_displacement`）, `limitations`
  - 可选位移：`motion_enabled`, `body_motion`（关闭时 `None`）
- `InvalidMatchObservationSummary`（`status="invalid"`, `schema_version`, `errors`, `limitations`）与 `build_invalid_match_summary(errors)`：CLI 在 fail-closed 时输出，不含路径/原值。

### 3.3 分析函数

```python
analyze_match_capture(
    h264_path: str | Path,
    packets: str | Path | Sequence[CapturePacket | Mapping[str, Any]],
    *,
    classifier=None,          # 默认 ConservativeMatchStateClassifier(match_config)
    match_config: MatchStateConfig | None = None,
    with_motion: bool = False,  # 默认关闭；仅对相邻高置信 HUD 帧调用 M6D
    motion_config: PlayfieldMotionConfig | None = None,
    frame_decoder=None,       # 测试可注入；默认 iter_h264_file(strict=True)
) -> MatchObservationSummary
```

- 每帧调用 `classifier.observe(frame.bgr, expected_pts)`；返回值必须是 `MatchStateObservation` 且 `timestamp_ms` 与期望 PTS 一致（`abs_tol=1e-6`）；异常/错类型/错时间戳 fail-closed。
- `with_motion=True` 时仅对 `previous_state == IN_MATCH_HUD and observation.state == IN_MATCH_HUD` 的相邻对调用 `estimate_playfield_motion(prev_bgr, curr_bgr, round(expected_pts), motion_config)`；调用后不保留旧图像引用。分类器本身只在 confidence ≥ 阈值时输出 `IN_MATCH_HUD`，因此两端均为高置信 HUD。
- 解码器/分类器异常、帧数/序号/时间戳/帧格式不符、包结构非法均抛 `MatchCaptureError`，**不返回部分摘要**。
- 结构合法但画面全为 `UNKNOWN` 的捕获如实返回 `status="ok"`（计数为 0、置信度 `None`、`UNKNOWN` 段 `unresolved=True`），不伪造信息。

### 3.4 CLI

```powershell
.venv\Scripts\python.exe tools\review\analyze_match_capture.py `
  --h264 <ignored>\match3_capture.h264 `
  --packets <ignored>\match3_capture_packets.jsonl `
  [--out <path>.json] [--with-motion]
```

- 成功：输出 `MatchObservationSummary` JSON 到 stdout；若指定 `--out` 同时原子写入该 `.json` 文件；返回码 0。
- fail-closed：捕获 `MatchCaptureError` → 输出 `InvalidMatchObservationSummary`（`status="invalid"`，仅错误码/限制）到 stdout 与可选 `--out`，返回码 2；不输出路径/原图/个人数据。
- `--out` 仅接受 `.json` 后缀；非 `.json` 不写文件、返回 2、`errors=["output_path_must_end_with_json"]`。
- CLI 不访问设备/ADB/网络/子进程，不导入 LLM/控制/语音/解码模块（解码仅经 `match_capture` → `video_decode`）。

## 4. M6A run3 真实摘要（脱敏，`match3_e7_summary.json`）

实跑命令（离线、只读 ignored 捕获；本机单次约 27.5s，含可选位移；非实时保证）：

```powershell
.venv\Scripts\python.exe tools\review\analyze_match_capture.py `
  --h264 D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\match3_capture.h264 `
  --packets D:\QiuQiuCopilot-wt-device\artifacts\m6a\run3\match3_capture_packets.jsonl `
  --out tools\vision_bench\results\match3_e7_summary.json --with-motion
```

捕获级：

| 项目 | 值 |
|---|---|
| `status` | `ok` |
| `h264_bytes` | 20511005 |
| `packet_count` | 1775（1 config + 1774 frame；keyframe 2） |
| `decoded_frames` | 1774 |
| `first_pts_ms` / `last_pts_ms` | 546870.549 / 607712.622 |
| `total_span_ms` | 60842.073 |

状态分段（5 段，4 次转换）：

| state | frames `[start,end)` | frame_count | elapsed 起–止 ms | duration_ms | conf min/mean/max | unresolved |
|---|---|---:|---|---:|---|---|
| `UNKNOWN` | `[0,197)` | 197 | 0.0 – 7211.199 | 7211.199 | 0.0 / 0.0 / 0.0 | True |
| `LOADING_OR_MENU` | `[197,327)` | 130 | 7243.548 – 11611.437 | 4367.889 | 0.6381 / 0.6882 / 0.7137 | False |
| `UNKNOWN` | `[327,346)` | 19 | 11711.348 – 12799.305 | 1087.957 | 0.0 / 0.0 / 0.0 | True |
| `IN_MATCH_HUD` | `[346,953)` | 607 | 12844.965 – 33402.579 | 20557.614 | 0.6602 / 0.6681 / 0.6733 | False |
| `RESULT_OR_OVERLAY` | `[953,1774)` | 821 | 33435.083 – 60842.073 | 27406.99 | 0.6282 / 0.6365 / 0.649 | False |

状态转换边界：

| 边界 | from → to | 帧（前段末 → 后段首） | to_elapsed_ms | gap_ms |
|---|---|---|---:|---:|
| 1 | UNKNOWN → LOADING_OR_MENU | 196 → 197 | 7243.548 | 32.349 |
| 2 | LOADING_OR_MENU → UNKNOWN | 326 → 327 | 11711.348 | 99.911 |
| 3 | UNKNOWN → IN_MATCH_HUD | 345 → 346 | 12844.965 | 45.66 |
| 4 | IN_MATCH_HUD → RESULT_OR_OVERLAY | 952 → 953 | 33435.083 | 32.504 |

摘要聚合：

- `state_counts`: `in_match_hud=607`, `result_or_overlay=821`, `loading_or_menu=130`, `unknown=216`
- HUD：`hud_segment_count=1`, `hud_frames=607`, `hud_total_duration_ms=20557.614`, `hud_frame_ratio=0.342165`，置信度 `min=0.6602 / mean=0.6681 / max=0.6733`
- Result：`result_segment_count=1`, `result_frames=821`，起 `frame=953, pts=580305.632, elapsed=33435.083`，止（半开末端）`frame=1774, pts=607712.622, elapsed=60842.073`
- Other：`other_frames=346`（`loading_or_menu=130` + `unknown=216`）；`known_state_frames=1558`, `known_state_ratio=0.878241`

可选位移（`--with-motion`，仅相邻 HUD 对）：

- `claim_scope="background_translation_only"`；`evaluated_pairs=606`, `valid_pairs=583`（`valid_rate=0.962046`）, `invalid_pairs=23`
- 拒绝原因：`low_correlation=17`, `scene_change_or_low_similarity=6`
- 有效对：`zero_motion_pairs=569`, `nonzero_motion_pairs=14`；方向 `右=14`, `静止=569`
- 统计（round 3）：`dx_px` min 0.0 / p50 0.0 / mean 0.178 / p95 0.0 / max 12.76；`dy_px` min -0.13 / p50 0.0 / mean 0.023 / p95 0.0 / max 2.61；`magnitude_px` min 0.0 / p50 0.0 / mean 0.18 / p95 0.0 / max 13.03
- 14 个非零对集中在 frames ~901–947（对手/球体可见窗口），M6A 全程无输入，**不得解释为角色或相机位移**；前景/动画会偏置全局相位相关（与 M6D 基准一致并如实披露）。

与 M6B/M6D 基准一致性：

- M6B `match_state_bench.json`：HUD 607/607、核心 606/606、Result 821/821、Other 346、误报 HUD 0；HUD 置信度 0.6602/0.6681/0.6733、Result 0.6282/0.6365/0.649 与摘要一致。
- M6D `playfield_motion_bench.json` HUD 子集：pairs 606、valid 583、invalid 23、zero 569、nonzero 14、方向 `右=14/静止=569`、dx/dy/magnitude 统计与摘要一致（摘要 `reason_counts` 仅统计无效对，去除基准中含的 `ok` 计数）。
- 边界口径沿用 M6B 视觉审计：frame 346 为首个 HUD（含），frames 347..952 为核心 606 帧，frame 953 为结算覆盖首帧；半开区间下 HUD 段为 `[346,953)`。

## 5. 与 M6B / M6D / E7 的关系

- **复用 M6B**：每帧调用 `ConservativeMatchStateClassifier`，不复制/改写其规则与阈值；`match_config` 可注入阈值，`classifier` 可注入等价实现（测试用）。M6B 规则仍是唯一状态来源，UNKNOWN 保持 fail-closed。
- **可选复用 M6D**：仅在相邻两帧都被分类为 `IN_MATCH_HUD` 时调用 `estimate_playfield_motion`；M6D 自身 fail-closed 结果（valid=False）只进入 `invalid_pairs/reason_counts`；有效位移只汇总为背景平移统计。不修改 M6D、不将其接入 M6C runner 或任何控制路径。
- **E7**：本摘要是自动化前置分段/复核材料，提供阶段区间、起止时间、帧数、置信度与可选背景位移统计；**不替代 E5 双标注、人工复核或技巧验证**。严格格式、fail-closed 与脱敏字段保证可复核且不泄漏原图/个人数据。

## 6. Fail-closed 错误码与 CLI 行为

| 场景 | `MatchCaptureError.errors` | CLI |
|---|---|---|
| H.264 缺失/非文件/不可读 | `h264_unreadable_or_missing` | status invalid, exit 2 |
| H.264 为空 | `h264_empty_or_unreadable` | status invalid, exit 2 |
| 时间线缺失/不可读 | `packets_unreadable` | status invalid, exit 2 |
| 时间线空 | `packets_empty` | status invalid, exit 2 |
| 非法 UTF-8 / 坏 JSON / 重复 key / NaN/Inf | `packets_invalid_utf8` / `packets_invalid_json` | status invalid, exit 2 |
| 非对象行 | `packet_not_object_line_<n>` | status invalid, exit 2 |
| 包字段非法/额外字段 | `packet_metadata_invalid_line_<n>` / `packet_metadata_invalid_item_<i>` | status invalid, exit 2 |
| 显式包列表类型非法 | `packets_invalid_input` | — |
| index 不连续/重复 | `packet_index_not_sequential_at_<pos>` | status invalid, exit 2 |
| config 与 keyframe 同时为真 | `packet_config_keyframe_conflict` | status invalid, exit 2 |
| size 总和 != H.264 长度 | `packet_size_total_mismatch` | status invalid, exit 2 |
| 无帧包 | `no_frame_packets` | status invalid, exit 2 |
| 非 config PTS 重复/回退 | `duplicate_frame_pts` / `regressed_frame_pts` | status invalid, exit 2 |
| 解码打开/迭代异常 | `decode_error` | status invalid, exit 2 |
| 解码帧多于/少于时间线 | `decoded_frame_count_exceeded` / `decoded_frame_count_mismatch` | status invalid, exit 2 |
| 帧对象/帧格式非法 | `invalid_decoded_frame` | status invalid, exit 2 |
| 帧序号/PTS 不一致 | `frame_index_mismatch` / `frame_timestamp_mismatch` | status invalid, exit 2 |
| 分类器异常/返回非法/时间戳不符 | `classifier_error` / `invalid_observation` / `observation_timestamp_mismatch` | status invalid, exit 2 |
| `--out` 非 `.json` 或写入失败 | — | `output_path_must_end_with_json` / `output_write_failed`, exit 2 |

以上任一失败均不返回部分 `ok` 摘要；invalid 摘要只包含 `schema_version/status/errors/limitations`，不携带路径、原值、原图或个人信息。

## 7. 限制与边界

- **仅页面级状态分段**：不识别实体/球体/玩家/队友/敌人/UID/昵称/坐标/血量，不读取或推断模式、体重/分数、段位积分、死亡原因、赛季、内吐、技巧评级；这些字段保持 `unknown_items`。
- **样本局限**：真实基准只覆盖 M6A run3 单局（约 20.6s HUD，单个皮肤/主题，`极限大逃杀（迷雾危机）` 单人、1920×1080 / 0 旋转 clean-E0、运行态 19.7.3）；不能宣称泛化到其他模式、分辨率、旋转、皮肤/主题、版本或长局；规则未覆盖缩圈/复活/观战/弹窗/其他结算变体等。
- **背景平移 ≠ 角色位移**：`body_motion` 只是相邻高置信 HUD 帧的背景像素平移统计；相机跟随行为未实测，前景/对手/球体动画会偏置相位相关（M6A 的 14 个非零对即证据）；安全 crop 仍含中央前景。不得将其单独作为移动成功/角色位移证据。
- **离线、无动作**：分析过程不访问设备/ADB/网络/子进程/LLM，不产生动作字段或输入；`with_motion` 仅用于离线统计。
- **人工复核**：自动摘要不替代 E5 双标注、人工复核或技巧验证/授权；后续真实对局录像可追加运行本 CLI 生成新的脱敏摘要，但新样本的阈值/模式泛化仍需按 M6B/M6D 流程重新验证。
