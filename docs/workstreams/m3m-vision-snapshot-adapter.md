# M3M — 视觉页面观察 → WorldSnapshot 的 fail-closed 适配（离线）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：离线适配层；**未访问设备/模拟器/ADB/网络、未启动子进程/线程/语音**；未提交截图/视频/模型。
- 新增：`src/qiuqiu/vision/snapshot_adapter.py`、`tests/vision/test_snapshot_adapter.py`、本文件；未修改 `world/models.py`、`screen_state.py`、`live_state.py`、`scrcpy_adapter.py`、`knowledge/*.yaml` 或共享文件。
- 复用：`WorldSnapshot` / `GameProfileRef` / `GameUiState` / `StateProviderKind`、`ScreenObservation` / `ScreenPage` / `ui_state_for_page`、`LiveVisionFrameResult` / `LiveFrameReason`。

## 1. 定位与边界

M3J/M3K 已产出带外源 PTS、帧龄、几何、置信度与未知状态门禁的页面级 `ScreenObservation` / `LiveVisionFrameResult`，但尚未接入 `WorldSnapshot`。本适配层只做一件事：

> 仅当视觉结果是 **accepted 的已知页面观察**、时间/帧龄通过、置信度不低于阈值且可选 profile 校验通过时，输出无实体、页面级的 `WorldSnapshot`；其余一切情况输出 `UNKNOWN` + `stale=True` 的 fail-closed 快照与明确 reason，绝不回退或泄漏旧状态。

本适配层**不产生**任何 Entity/Cell、`entity_uid`、坐标、血量、队友/敌人/豆子/刺球判断、模式猜测、HUD 识别或游戏动作；不接真实设备、线程、语音或宏。

## 2. 公开 API

### 类型

- `VisionSnapshotConfigError(ValueError)`：`VisionSnapshotAdapter` 静态配置非法。
- `VisionSnapshotReason(str, Enum)`：`ok` 以及各拒绝原因（见 §5）。
- `VisionSnapshotResult`（frozen dataclass）：`snapshot: WorldSnapshot`、`accepted: bool`、`reason: VisionSnapshotReason`、`detail: str`。无论接受或拒绝，`snapshot` 始终是一个合法的 `WorldSnapshot` 对象。
- `VisionStateProvider`（runtime-checkable Protocol）：只暴露 `observe(source, *, now_ms=None) -> VisionSnapshotResult` 与 `snapshot(source, *, now_ms=None) -> WorldSnapshot`，不包含设备/线程/语音接口。

### 纯函数

```python
observation_to_world_snapshot(
    source: ScreenObservation | LiveVisionFrameResult,
    *,
    now_ms: int,
    max_age_ms: int = 500,
    min_confidence: float = 0.60,
    profile: GameProfileRef | None = None,
    expected_profile: GameProfileRef | None = None,
    require_profile: bool = False,
) -> VisionSnapshotResult
```

- 对非法 `source`/`now_ms`/`max_age_ms`/`min_confidence`/`require_profile`/profile 类型**不抛异常**，返回 `accepted=False` 的 fail-closed 快照与 reason。
- 接受条件（缺一不可）：
  1. `source` 是 `ScreenObservation` 或结构有效、`accepted=True` 且 `reason=ok` 的 `LiveVisionFrameResult`（Live 结果须内部一致：`pts_ms`/`now_ms`/`frame_age_ms` 相互一致、观察时间戳与帧 PTS 一致）。
  2. 观测时间戳有限非负；`now_ms` 为非负整数；`max_age_ms` 为非负整数；`min_confidence ∈ [0,1]`。
  3. `frame_age_ms` 非负且 `<= max_age_ms`；按传入 `now_ms` 计算的原始帧龄与取整后的 `WorldSnapshot` 帧龄均通过（`0 <= age <= max_age_ms`）。
  4. 页面与 UI 状态均已知且一致：`page != UNKNOWN`、`ui_state != UNKNOWN`、`ui_state == ui_state_for_page(page)`（只允许 `lobby→LOBBY`、`modes/rules/settings/training_tab→MENU`；不一致的 `alive/dead/spectator` 等一律拒绝）。
  5. `observation.confidence >= min_confidence`。
  6. `require_profile=True` 时必须有 `profile`；`profile` 必须 `validated=True`；若提供 `expected_profile`，`profile_id`/`game_version`/`mode`/`ui_layout_hash` 必须全部匹配，否则拒绝。

### `VisionSnapshotAdapter`

```python
adapter = VisionSnapshotAdapter(
    *, max_age_ms=500, min_confidence=0.60,
    profile=None, expected_profile=None, require_profile=False,
    now_ms: Callable[[], int] | None = None,
)
result = adapter.observe(source, *, now_ms=None)   # VisionSnapshotResult
snapshot = adapter.snapshot(source, *, now_ms=None) # 等价结果的 WorldSnapshot
```

- `now_ms` 可显式传入 `observe/snapshot`，或由构造时注入的 `now_ms()` 提供；显式参数优先。
- 构造时校验并缓存静态配置（`max_age_ms` 非负 int、`min_confidence` 有限 `[0,1]`、`require_profile` bool、profile/expected_profile 为 `GameProfileRef|None`、`now_ms` 可调用或 `None`）；非法配置抛 `VisionSnapshotConfigError`（`now_ms` 非可调用抛 `TypeError`）。
- 适配器仅保留 `now_ms` 的**单调高水位**（防时钟倒退），**不缓存任何观察或旧快照**；每次 `observe` 只根据当前 source 与当前时钟生成新结果。
- `now_ms()` 抛异常/返回非法值 → `INVALID_NOW` 拒绝快照；`now_ms < last_now_ms` → `CLOCK_REGRESSION` 拒绝快照（不更新高水位、不调用/复用旧状态）。
- 只读属性：`max_age_ms`、`min_confidence`、`profile`、`expected_profile`、`require_profile`、`last_now_ms`。

## 3. 字段映射表

| WorldSnapshot 字段 | 接受时（accepted=True） | 拒绝时（accepted=False） |
|---|---|---|
| `timestamp_ms: int` | 来自观察 `timestamp_ms` / Live 帧 `pts_ms`，按 `round(ms)` 转整数（`>=0`） | 尽量取源时间戳取整；源时间戳非法时回退 `now_ms`（若合法）否则 `0` |
| `ui_state` | `observation.ui_state`（仅已知且与 page 映射一致的 `LOBBY`/`MENU`） | 恒为 `GameUiState.UNKNOWN` |
| `mode` | `"unknown"`（未提供 profile）；或已验证 `profile.mode`（显式来自 profile，不由像素猜测） | 恒为 `"unknown"` |
| `game_profile` | `None`（未提供 profile）或通过校验的 `profile` | 恒为 `None`（拒绝快照不挂未受信 profile，且避免 mode/profile 约束冲突） |
| `entities` | `[]`（绝不创建 Entity/Cell/UID/坐标/血量等） | `[]` |
| `confidence` | `observation.confidence` 原值 | `0.0` |
| `provider` | `StateProviderKind.VISION` | `StateProviderKind.VISION` |
| `provider_verified` | `False`（视觉基线未验证） | `False` |
| `stale` | `False` | `True` |
| `VisionSnapshotResult.accepted` | `True` | `False` |
| `VisionSnapshotResult.reason` | `ok` | 见 §5 的明确拒绝原因 |
| `VisionSnapshotResult.detail` | `""` | 诊断文本（含具体阈值/原始 reason/偏差等） |

- `WorldSnapshot` 校验器约束：`game_profile is not None` 时 `mode` 必须等于 `game_profile.mode`；接受路径按 profile.mode 填写；拒绝路径 `game_profile=None`、`mode="unknown"`，无冲突。
- 视觉从未检测出模式，因此**无已验证 profile 时 `mode` 恒为 `"unknown"`**；只有调用方显式提供已验证且（若给出）匹配 `expected_profile` 的 `GameProfileRef` 时，才把其 `mode` 作为显式 profile 元数据写入快照，绝不从画面推断模式。
- `provider_verified=False` 表示结果来自未验证的视觉基线；空实体保证不涉及 UID 来源约束（模型禁止 vision 提供 UID）。

## 4. 时间/帧龄一致性

- `WorldSnapshot.timestamp_ms` 是整数毫秒，而观察/PTS 可能是小数毫秒（如 scrcpy `pts_us/1000.0`）。适配器使用 `round(ms)` 取最近整数毫秒并在快照中使用；接受判定同时检查**原始浮点帧龄**与**取整后的整数帧龄**：
  - 负帧龄（`now_ms - timestamp < 0`）→ `future` 拒绝；
  - 原始帧龄或取整帧龄 `> max_age_ms` → `stale` 拒绝；
  - 等于阈值接受（与 `WorldSnapshot.is_stale` 的 `age > max_age_ms` 语义一致）。
  - 例：`pts=999.6, now=1500, max=500` 原始帧龄 500.4ms → 拒绝（即便取整后会看似 500ms）；`pts=1000.4, now=1500, max=500` 原始 499.6ms、取整后 `timestamp_ms=1000`、快照帧龄 500ms → 接受且 `is_fresh=True`。
- Live 帧结果额外检查源 `frame_age_ms`：必须有限、非负、`<= max_age_ms`，且与 `source.now_ms - source.pts_ms` 一致；观察 `timestamp_ms` 必须与 `pts_ms` 一致（容差 1e-6），否则 `timestamp_mismatch`/`invalid_input` 拒绝。
- 接受快照 `stale=False` 且 `WorldSnapshot.is_stale(now_ms, max_age_ms)` 为 `False`、`is_fresh` 为 `True`；所有拒绝快照 `stale=True`，因此对任意合法 `(now,max_age)`（包括 `now` 等于源时间戳）`is_stale` 恒为 `True`、`is_fresh` 恒为 `False`。

## 5. 拒绝语义（全部 fail-closed）

所有拒绝均返回 `VisionSnapshotResult(accepted=False, reason=..., detail=...)` 且 `snapshot` 为 `ui_state=UNKNOWN`、`stale=True`、`confidence=0.0`、`entities=[]`、`mode="unknown"`、`game_profile=None`、`provider=VISION`、`provider_verified=False`。

| 输入/拒绝场景 | `VisionSnapshotReason` | 说明 |
|---|---|---|
| `source` 非 `ScreenObservation`/`LiveVisionFrameResult` 或字段类型非法 | `invalid_input` | 不抛异常；时间戳尽量回退 |
| 非法 `now_ms`（缺失/负数/bool/float/字符串） | `invalid_now` | 源时间戳合法时快照仍用源时间戳，否则回退 0 |
| 非法 `max_age_ms`（非整数/负数/bool） | `invalid_max_age` | |
| 非法 `min_confidence`（非有限/越界/bool/字符串） | `invalid_min_confidence` | |
| 非法 `require_profile`/profile/expected_profile 类型 | `invalid_input` | |
| `LiveVisionFrameResult.accepted=False` | 按 M3J reason 映射：`frame_stale→stale`、`future_pts→future`、`geometry_mismatch/rotation_mismatch→geometry`、`decode_error/decoder_failed/no_frame_decoded/unexpected_frame_count→decode_error`、`pts_duplicate/pts_regression→pts_error`、`clock_regression→clock_regression`、`low_confidence→low_confidence`、`unknown_state→unknown_state`，其余 `classification_error/invalid_observation/observation_timestamp_mismatch→live_rejected` | `detail` 包含原始 `LiveFrameReason.value` |
| Live 结果 `accepted=True` 但 `reason != ok` 或字段不一致 | `live_rejected` / `invalid_input` / `timestamp_mismatch` | 防止伪造 accepted 结果 |
| 观察 `ui_state`/`page` 为 UNKNOWN | `unknown_state` | 不返回已知页面 |
| 观察 `page` 与 `ui_state` 不一致（如 `lobby`+`menu`/`alive`） | `inconsistent_observation` | 不把 `alive/dead/spectator` 泄漏进快照 |
| `confidence < min_confidence` | `low_confidence` | 默认阈值 0.60，边界等于接受 |
| 原始/取整帧龄 `> max_age_ms` | `stale` | 含 Live 源 `frame_age_ms > max_age_ms` |
| 源时间戳晚于 `now_ms`（负帧龄） | `future` | |
| `require_profile=True` 但未提供 profile | `profile_required` | |
| profile 未 validated / 与 expected_profile 不匹配 / 提供 expected 但无 profile | `profile_mismatch` | 比较 `profile_id`、`game_version`、`mode`、`ui_layout_hash` |
| 适配器时钟倒退（`now_ms < last_now_ms`） | `clock_regression` | 适配器高水位不更新、不泄漏旧快照 |
| 适配器时钟抛异常/返回非法值/未提供时钟 | `invalid_now` | 不崩溃，返回拒绝快照 |

- **无旧状态复用**：纯函数无状态；`VisionSnapshotAdapter` 除时钟高水位外不保存任何观察/快照。任何拒绝快照的 `ui_state` 必为 `UNKNOWN`、`stale=True`、`confidence=0.0`，不会把上一次接受的 `LOBBY`/`MENU` 或 profile 带入。
- 拒绝快照的 `timestamp_ms` 仍为合法非负整数（源时间可用则用源，否则回退合法 `now_ms`，再否则 0），且因 `stale=True`，`WorldSnapshot.is_stale(now,max_age)` 对合法参数恒为 `True`。

## 6. 证据边界：实体 / 模式仍为 unknown

- 视觉基线（M3C `ConservativeScreenStateClassifier`）只做颜色/布局页面分类：`lobby/modes/rules/settings/training_tab/unknown`；它来自少量 clean E0 1920×1080 截图的手工阈值 smoke baseline，泛化能力未验证。
- 没有实体/球体/队友/敌人/刺球/豆子检测，没有 OCR/HUD/血量/UID/坐标/队友标识/模式识别；因此本适配层：
  - `entities=[]` 永远为空，`own/teammate/enemy/spike/edible` 实体与 cells 全为空；
  - 不写 `entity_uid`、不写坐标、不写血量/质量、不写队友/敌人关系；
  - `mode="unknown"`，除非调用方显式提供已验证 `GameProfileRef`（其 `mode` 是调用方/标定配置提供的元数据，不是视觉识别结果）；
  - `provider_verified=False` 永远不把视觉结果标成已验证；`ui_state` 只可能是 `LOBBY`/`MENU`，绝不输出 `ALIVE`/`DEAD`/`SPECTATOR`（且 page 与 ui_state 不一致会被拒绝）。
- 任何 `accepted=False` 结果必须驱动下游进入停手/unknown，不得用上一次已知状态继续观察、语音或仲裁。

## 7. 测试与验证

- `tests/vision/test_snapshot_adapter.py`：**85 passed**。
- 覆盖：
  - 接受已知 lobby/5 个已知页面映射 → 精确 `WorldSnapshot` 字段：`timestamp_ms` 来自观察/PTS、`ui_state` 页面状态、`confidence` 原值、`mode="unknown"`、`game_profile=None`、`entities=[]`（所有 own/teammate/enemy/spike/edible 实体与 cells 为空）、`provider=VISION`、`provider_verified=False`、`stale=False`；`WorldSnapshot.is_stale/is_fresh` 一致。
  - 接受 Live accepted 帧结果；时间戳舍入与原始/取整帧龄双重门禁；年龄边界（`=max` 接受、`max+1` 拒绝、`max=0`）；分数时间戳 1000.4/999.6/1000.6；未来时间戳；分数未来时间。
  - unknown 观察、`page`/`ui_state` 不一致（含伪造 `alive`）、低置信度（0.5999/0.60 边界、自定义 0.79/0.80 阈值、非法阈值）。
  - Live 全部 `LiveFrameReason` 拒绝映射（stale/future/geometry/decode/pts_error/clock/low/unknown/live_rejected），`accepted=True` 但 reason 非 ok、观察时间戳不匹配、frame_age 不一致、源过期/未来、源字段非法（observation 非对象、accepted/reason/pts/now/age 非法）。
  - profile：无 profile 保持 `mode="unknown"`；已验证 profile 接受并显式设置 `mode=profile.mode`/`game_profile`；匹配 expected 接受；`profile_id/game_version/mode/ui_layout_hash/validated` 任一不匹配拒绝 `profile_mismatch`；`require_profile=True` 缺 profile → `profile_required`；expected 无 profile → `profile_mismatch`；profile 类型非法 → `invalid_input`；拒绝快照不挂 profile、mode 恒 `unknown`。
  - 非法 source/`now_ms`/`max_age_ms`/`min_confidence`/`require_profile` 全部返回拒绝快照而非抛异常；拒绝时间戳回退安全（合法 now/源或 0）；拒绝快照对多组 `(now,max_age)` 均 `is_stale=True`/`is_fresh=False`。
  - `VisionSnapshotAdapter`：注入时钟与显式 `now_ms` 覆盖；`now_ms` 单调高水位与 `clock_regression` 拒绝；时钟返回非法值/抛异常/无时钟 → `invalid_now`；接受→低置信/未知/时钟倒退→再接受→非法输入序列中拒绝快照不泄漏旧 lobby/menu 状态、不缓存旧快照；profile/threshold 配置透传；构造非法静态配置 `VisionSnapshotConfigError`/`TypeError`；`VisionStateProvider` 协议与 `snapshot()`/`observe()`。
  - 结果与快照不可变（frozen dataclass / frozen pydantic 模型）；monkeypatch 禁止 `socket.socket/create_connection`、`subprocess.Popen/run`、`time.sleep`、`AdbClient/ScrcpySession/ScrcpyTouchController` 构造后接受/拒绝/适配器流程均通过。
- 全仓：`.venv\Scripts\python.exe -m pytest --tb=short` → **917 passed, 2 skipped**；`.venv\Scripts\ruff.exe check src tests tools` → **All checks passed!**。

## 8. 后续 M6 观察前置条件 / 未实现

本卡仅完成离线页面观察 → 实体-free `WorldSnapshot` 适配；后续真实观察/语音/仲裁消费前仍需：

1. **真实视觉输入链路**：M3L 设备任务在 clean emulator 上用 M3K→M3J 已验证真实 scrcpy 包流与门禁；真实 socket/线程/延迟未在本卡实现或验证。
2. **模式与 profile**：当前视觉无法识别模式；M6 必须提供经过标定的 `GameProfileRef`（`validated=True`、匹配当前 `game_version`/目标模式/`ui_layout_hash`）并由调用方传入，或在无 profile 时接受 `mode="unknown"` 的页面级状态；不能用本适配层猜模式/UID/坐标。
3. **实体/UID/坐标/HUD 检测**：未来独立任务卡实现并验证球体/队友/敌人/刺球/豆子/UID/HUD 检测与内部状态 provider；它们需要自己的证据等级、版本绑定与 `provider_verified` 规则；本适配层明确 `entities=[]`，不替代。
4. **下游消费契约**：观察/语音/仲裁只接受 `accepted=True` 的快照；任何 `accepted=False`（含未知/低置信/过期/未来/几何/解码/时钟/profile/输入异常）都必须进入停手/unknown，不能回退旧状态；还需接入 `MacroStateMachine` 的 snapshot 门禁与超时/取消。
5. **实测与泛化**：M3C 分类器仅是 clean E0 单会话小样本 smoke baseline；不同分辨率/主题/语言/UI 热更/模式需扩展采集与独立标注复验；本卡不声称模式/实体/实时观测已泛化。

## 9. 已知限制

- 适配器不会重新解码/重新分类，只验证 `LiveVisionFrameResult`/`ScreenObservation` 一致性与门禁；上游必须由 M3J/M3K 或等价可信 provider 产生。直接传入 `ScreenObservation` 时由调用方保证它是“accepted”观察（适配器仍执行已知页面/置信度/帧龄测试）。
- 不提供持久化、线程安全或跨进程共享；`VisionSnapshotAdapter` 非线程安全，仅保存时钟高水位，不保存旧快照。
- `timestamp_ms` 为整数毫秒，分数 PTS 按最近整数取整；接收门禁同时使用原始分数帧龄与取整后帧龄，避免舍入把过期帧放行。
- `GameProfileRef` 匹配只比较调用方提供的参考值，不做路径/文件读取或真实模式检测；不允许从画面推断 profile。
