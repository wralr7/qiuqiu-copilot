# M2B — 离线内核：契约、意图解析与安全状态机

工作树：`D:\QiuQiuCopilot-wt-core`，分支 `feat/m2-core`。**禁止访问手机/ADB/麦克风/游戏/网络控制**；纯本地 Python。只编辑分配路径，不改共享文件、不改主工作区；完成后写本 worktree 的 `ops/local/worker-report.md`、提交分支并汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/architecture.md`、`knowledge/commands.zh.yaml`、`knowledge/techniques.yaml`、`knowledge/mechanics.yaml`、`docs/research/validation-plan.md` E4/E6。

## 目标

在共享 `pyproject.toml` 的包骨架上实现可测试的离线核心，**不实现任何依赖未验证秒数/角度的游戏宏**：

1. `src/qiuqiu/world/models.py`：`WorldSnapshot`、`Entity`/`Cell`、`GameUiState`、`CommandEnvelope`、`Role`、`GameProfileRef` 等 Pydantic 模型；时间戳与 `is_stale(max_age_ms)`；不伪造 UID，UID 只在已验证 provider 提供时存在。
2. `src/qiuqiu/world/geometry.py`：相对向量、距离、角度、归一化屏幕坐标、安全有限数校验（拒绝 NaN/Inf）。
3. `src/qiuqiu/speech/intents.py`（只拥有此文件）：加载 `knowledge/commands.zh.yaml`，确定性别称/标点/空白归一化，输出意图；`stop` 最高优先级；低置信度/歧义/未知返回 clarification 或 ignored，不随机执行；支持角色切换与“这条技能尚未验证”的判定。如可用，可用 pypinyin 做轻量近音归一化，但不要引入 LLM。
4. `src/qiuqiu/skills/spec.py`：`TechniqueSpec`/阶段模型、从 `knowledge/techniques.yaml` 加载并校验唯一 id、证据等级、来源、`verified_for_version`；提供 `is_executable_for(version, mode)`，未验证/证据不足一律 false。
5. `src/qiuqiu/skills/state_machine.py` 与 `safety.py`：通用宏状态机 `PRECHECK→ALIGN→EXECUTE→VERIFY→DONE/ABORT`，注入 clock 与 fake `InputBackend`；要求取消/超时/异常/过期快照/低置信度都调用 `stop_all()`；重复 stop 幂等；失败不重试危险动作。只用测试夹具 spec，不写死钩球/外包/弓箭步骤。
6. 测试：`tests/world/`、`tests/skills/`、`tests/speech/test_intents.py`。至少覆盖：全部口令别称、stop 抢占、歧义确认、过期快照拒绝、未验证技巧拒绝、超时中止、异常释放、不可重复完成/停止后无输入。运行 pytest、ruff（若已装）。
7. `docs/workstreams/m2-core.md`：公开 API、数据流、边界、测试结果、尚未接入部分。

## 约束与验收

- 不修改 `src/qiuqiu/speech/__init__.py`、`pyproject.toml` 等共享文件；新增独立文件即可。
- 若系统只有 Python 3.14，可先用其纯 Python 环境；不要改共享 `.python-version`。优先在 worktree 建 `.venv` 安装 `pydantic PyYAML pytest`（不写系统环境）。
- 不编造游戏时序；所有参数来自 knowledge 或测试夹具。
- 测试全部通过，工作区干净，本地提交并汇报。

