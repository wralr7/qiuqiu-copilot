# M2B — 离线内核（workstream: M2B-core）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`
- 范围：纯本地 Python 的世界模型/几何、中文口令解析、技巧规格与安全宏状态机；**无设备/ADB/麦克风/游戏/网络/LLM**。
- 状态：离线内核与测试完成；未接入任何实机输入或实时采集。

## 公开 API

### `qiuqiu.world.geometry`

- `ensure_finite(value, name)`：拒绝 `NaN`/`Inf`/布尔/非数值。
- `Vec2(x, y)`：有限二维向量，`magnitude`、`normalized()`、`dot()`。
- `NormalizedPoint(x, y)`：归一化屏幕点，两个轴均限制在 `[0, 1]`。
- `relative_vector(target, origin)`、`distance(a, b)`。
- `angle_deg(vector)`：屏幕坐标（+x 向右、+y 向下）中自 +x 顺时针的 `[0, 360)` 角度；零向量抛 `DegenerateVectorError`。
- `angle_between_deg(a, b)`：两方向最小夹角 `[0, 180]`。
- `normalize_screen_point(x_px, y_px, width, height)`：像素转归一化点；越界/非正尺寸/非有限数一律拒绝，不做静默截断。

### `qiuqiu.world.models`

- 枚举：`Role`（`support` / `commander` / `solo_assist`）、`GameUiState`（`menu` / `lobby` / `alive` / `dead` / `spectator` / `unknown`）、`EntityKind`、`StateProviderKind`、`CommandSource`。
- `Cell`、`Entity`：不可变 Pydantic 模型；`Cell.position` 为 `Vec2`。
  - `entity_id` 是跟踪器/检测器的本地分组标识。
  - `entity_uid` 仅在 `uid_verified=True` 且 `uid_provider` 非空时允许存在；否则模型校验失败，不伪造 UID。
- `GameProfileRef`：`profile_id`、`game_version`、`mode`、`ui_layout_hash`、`validated`；`matches(version, mode)` 仅在已验证且版本/模式均匹配时为真。
- `WorldSnapshot`：`timestamp_ms`、`ui_state`、`mode`、`game_profile`、`entities`、`confidence`、`provider`、`provider_verified`、`stale`。
  - `age_ms(now_ms)`、`is_stale(now_ms, max_age_ms)`：源标记过期、未来时间戳、年龄超过上限均判过期；`max_age_ms < 0` 抛错。
  - `provider_verified=False`、或 provider 为 `vision`/`unknown` 时，快照内任何 `entity_uid` 都会被模型校验拒绝。
  - `own_cells` / `teammate_cells` / `enemy_cells` / `spike_cells` / `edible_cells` 等只读属性。
- `CommandEnvelope`：`id`、`created_at_ms`、`raw_text`、`normalized_text`、`intent`、`target`、`confidence`、`priority`、`deadline_ms`、`interruptible`、`source`、`requires_confirmation`、`executable`；`is_expired(now_ms)` 对超时和时钟倒退均判过期。

### `qiuqiu.speech.intents`

- `normalize_command_text(text)`：NFKC、转小写、移除空白/标点/符号（确定性）。
- `CommandIntentSpec`、`CommandCatalog.from_yaml(...)`：加载 `knowledge/commands.zh.yaml`，校验唯一 intent id、stop 存在且优先级严格最高、别名非空且归一化后不重复。
- `IntentParser(commands_path=None, min_confidence=0.75, enable_pinyin=True, pinyin_key=None)`：
  - 解析顺序：`stop` 别名子串抢占（最高优先级，始终 `executable=True`）→ 精确别名 → 最长子串（非 stop 单字别名仅精确匹配）→ 可选拼音同音回退（整串无调音节相等，非 stop 仅长度 ≥2 的别名）。
  - `parse(text, techniques=None, game_version=None, mode=None) -> IntentDecision`。
  - 低置信度/未知返回 `IGNORED`；别名碰撞、确认义务、聚合口令消歧返回 `CLARIFICATION`；不随机选择。
  - 研究态技巧（`research_only`）仅在被提供的 `TechniqueLibrary` 判定为当前 `game_version`/`mode` 可执行时才可能 `executable=True`，否则给出“尚未在 … 验证 / 尚未绑定已验证实现”的说明；未映射技巧一律不可执行。
  - 角色切换输出 `role`（`switch_role_support`→`support`，`switch_role_commander`→`commander`）；“你跟随/你带队/先走”按别名歧义要求确认。
  - `follow` 因 `ambiguity_policy.positioning_commands` 提升为需确认（间距/是否允许重叠，且不自动合球）。
  - 未安装 `pypinyin` 时自动禁用拼音回退；也可注入 `pinyin_key` 做离线测试。
- `IntentDecision`：`status`、`intent_id`、`priority`、`raw_text`、`normalized_text`、`target`、`confidence`、`matched_alias`、`match_kind`、`requires_confirmation`、`confirmation_prompt`、`executable`、`reason`、`response_text`、`execution_status`、`technique_id`、`technique_verified`、`role`、`candidate_intents`；`is_stop` 属性。
- `RoleSession`、`RoleSwitchEvent`：仅应用 `MATCHED && executable && role` 的显式角色切换并记录历史；不改变账号身份/UID。

### `qiuqiu.skills.spec`

- `EvidenceLevel`：`official` / `community` / `historical` / `tested` / `hypothesis`。
- `TechniquePhase`、`TechniqueSpec`：`id`、`name`、`aliases`、`evidence_level`、`verified_for_version`、可选 `modes`/`roles`、`preconditions`、`phases`、`timings`、`success`、`failures`、`sources`、`open_questions`。
  - 加载校验：唯一 id（库级）、id 格式、证据等级枚举、非空且唯一的来源、`verified_for_version` 等列表非空项/去重、禁止未知字段。
  - `execution_blockers(version, mode)` / `is_executable_for(version, mode)`：必须同时满足——版本与模式已显式验证、`evidence_level == tested`、阶段/前置/成功谓词非空且不含 `unknown`、`timings` 非空且为有限非负数值或数值字符串。
- `TechniqueLibrary`：按 id 索引，`from_yaml`/`load_techniques`、`get`、`require`、`__contains__`、`__iter__`、`all`、`is_executable_for(id, version, mode)`；重复 id 抛 `TechniqueValidationError`。

### `qiuqiu.skills.safety` 与 `qiuqiu.skills.state_machine`

- `InputBackend` 协议：`move_vector`、`split`、`spit_pulse`、`spit_hold`、`tap`、`stop_all`（实现必须使 `stop_all` 幂等）。
- `SafetyConfig`：显式 `max_snapshot_age_ms`、`min_confidence`、`timeout_ms`，无默认值。
- `AbortReason`：`cancelled`、`timeout`、`stale_snapshot`、`snapshot_missing`、`low_confidence`、`invalid_ui_state`、`profile_missing`、`profile_unverified`、`technique_not_executable`、各阶段失败、`exception`、`step_budget_exceeded`。
- `StopLatch`：正常释放后只调用一次 `backend.stop_all()`；重复触发无副作用；仅当释放抛错时允许重试。
- `check_snapshot(snapshot, now_ms, config)`：快照缺失/过期/低置信度/非 `alive`/无 profile/未验证 profile 均返回中止原因。
- `MacroState`：`IDLE → PRECHECK → ALIGN → EXECUTE → VERIFY → DONE | ABORT`（`DONE` 时释放一次输入）。
- `MacroPlan`（`align` / `execute` / `verify` 钩子）、`PhaseOutcome`、`MacroContext`、`MacroStateMachine`：
  - 注入 `snapshot_provider`、`clock`、`InputBackend`、`TechniqueSpec`、`SafetyConfig`。
  - 每一步重新校验超时、快照、UI、profile 与技巧可执行性；任一不满足、钩子返回失败、钩子异常、取消/重入 stop 均原子进入 `ABORT` 并调用 `stop_all()`（幂等）。
  - `stop()` 可随时抢占；终态后 `step()/run()` 为空操作，不重复完成、不再产生输入；安全失败不重试危险动作。
  - 状态机不内置任何具体技巧步骤，阶段行为全部由调用方钩子提供。

## 数据流

```text
commands.zh.yaml ──load──> IntentParser ──parse(text)──> IntentDecision
                                                   │
                       stop? ──> matched/executable (p0 stop_preempt)
                       ambiguous/confirmation/unverified? ──> clarification/ignored
                                                   │
                                      CommandEnvelope（尚无 arbiter 接入）
                                                   │
WorldSnapshot + clock + TechniqueLibrary ──> MacroStateMachine
     PRECHECK ─> ALIGN ─> EXECUTE ─> VERIFY ─> DONE
          └────────┴─────────┴──────────┴──> ABORT ──> StopLatch.stop_all()
```

## 边界与关键决策

- 未修改共享文件：`AGENTS.md`、`README.md`、`STATE.md`、`pyproject.toml`、任一包 `__init__.py`、`knowledge/*.yaml` 均未改动；状态写到本 worktree 的 `docs/workstreams/m2-core.md` 与忽略目录 `ops/local/worker-report.md`。
- 未访问手机/ADB/麦克风/游戏/网络控制；没有发起网络请求、没有启动游戏、没有设备输入。
- 未编造任何游戏时序/角度：`knowledge/techniques.yaml` 的 `timings` 全部为空；状态机测试仅用标注为 fixture 的技巧规格与数值，不存在钩球/外包/弓箭硬编码步骤。
- 证据门禁比“仅检查 verified_for_version”更严格：要求 `tested` 证据、精确版本与模式、完整阶段/前置/成功谓词/时间参数，任何 `unknown` 均阻断。
- `knowledge/techniques.yaml` 中 `four_way_center_merge.aliases` 存在重复项 `"四方四分"`；按任务卡校验要求仅强制唯一 id、证据等级、来源、版本字段，不改知识文件，解析器对别名安全去重。
- `pypinyin` 未安装于本次 worktree `.venv`，因此默认只做确定性文本匹配；可选拼音回退通过注入 `pinyin_key` 的单测验证。

## 测试结果

在 worktree `.venv`（Python 3.14.10；pydantic 2.14.4、PyYAML 6.0.5、pytest 9.2.0、ruff 0.17.8）中运行：

- `.venv\Scripts\python.exe -m pytest`：**161 passed**（0.59s）
  - `tests/world/test_geometry.py`：有限数/零向量/角度约定/屏幕归一化/越界拒绝。
  - `tests/world/test_models.py`：UID provider 校验、快照新鲜度边界、profile 匹配、Entities/Cells 聚合、CommandEnvelope 过期与边界。
  - `tests/skills/test_spec.py`：真实技巧库 26 张卡全部 fail-closed；重复 id、证据等级、来源、unknown 阻断、版本/模式门禁。
  - `tests/skills/test_state_machine.py`：完整状态序列、未验证拒绝、过期/低置信度/UI/profile 门禁、超时、取消幂等、重入 stop、钩子异常释放、失败不重试、不可重复完成、stop 后无输入、StopLatch 幂等重试。
  - `tests/speech/test_intents.py`：23 个意图全部 80 个别名逐一覆盖、stop 抢占、歧义与聚合消歧确认、角色切换与 RoleSession、未验证技巧说明、真实/夹具技巧库对比、未知/空/低置信度/拼音回退、非法 YAML 拒绝。
- `.venv\Scripts\ruff.exe check src tests`：**All checks passed!**

## 尚未接入部分

- 设备链路与真实 `InputBackend`（scrcpy/ADB 或其他后端）未接入。
- 视觉/内部状态 provider 未接入；当前 `WorldSnapshot` 仅由测试/未来 provider 填充。
- 语音 VAD/ASR/TTS、命令仲裁器（arbiter）、命令队列与 TTS 播报清空未接入。
- 具体技巧的阶段钩子、`GameProfile` 标定、E4/E5 验证后技巧卡升级尚未完成；当前真实知识卡全部 `verified_for_version: []`，不存在可执行的游戏宏。
- 所有动作技能在对应研究/标定前只做识别、确认与拒绝执行提示。
