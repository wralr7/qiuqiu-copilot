# M3D — 社区口述术语归一化、别称映射与学习顺序

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。离线知识整理任务；**禁止访问手机/模拟器/ADB**。不改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`；知识/文档的新增与定向更新由本卡授权。完成后写本 worktree 的 `ops/local/worker-report.md`、提交并汇报。

## 必读

`docs/research/user-oral-notes-2026-12-30.md`、`docs/research/source-register.md`、`docs/research/techniques-basics.md`、`docs/research/techniques-advanced.md`、`knowledge/techniques.yaml`、`knowledge/commands.zh.yaml`、`knowledge/mechanics.yaml`。

## 目标

1. 将用户原文登记为来源 `USER-ORAL-2026-12-30`（类型：用户整理的社区口述；不是官方，也未逐项实测），更新 `docs/research/source-register.md` 时保留原文链接与限制说明。
2. 新增 `knowledge/community-terms.yaml`（或等价机器可读文件），覆盖原文中的所有名称/别称/黑话：
   - 字段至少：`id`、`canonical_name`、`aliases`、`category`（mechanism / finisher / spatial / mindset / control）、`summary`、`related_technique_ids`（对应现有或新增动作卡）、`evidence_level: community`、`verified_for_version: []`、`source: USER-ORAL-2026-12-30`、`ambiguities`。
   - 原文全部名称、别名/细分与意识黑话都要有映射；同词多义/疑似同名异招要写清。例如“侧涨/侧胀/测涨”“勾球/跳勾/四分钩球”“外包/外包蛇手”“弓箭/贴边射分”“射击”的旧 Wiki 描述 vs 用户口述差异、“瞬移”的双含义（弹射子类 vs 用户口述老说法）、“中吐/中分/原地合”是否可完全等同标为待确认。
3. 新增 `docs/research/community-terminology.md`：
   - 四类记忆框架（基础功/终结技/空间技/心理战）的关系图或表格；
   - 与现有 M1 技术卡的对应、冲突和证据差异（尤其：弓箭、四分钩球、外包、蛇手、侧涨/侧胀、母体/花母、大炮/隐弹、中吐/原地合、交叉合/交叉吐）；
   - 对现有 `knowledge/techniques.yaml` 的建议别名/待验证问题；**不把任何条目升级为 tested**。可在 `knowledge/techniques.yaml` 中仅补充别称、关联和 `open_questions`（不改已有 id；不填 `verified_for_version`），必要时新增缺失动作卡并保持 schema/来源校验通过。
4. 新增 `docs/research/learning-path.md`：一页“从新手到花式”的顺序，按“基础功 → 训练营基本功验证 → 团队基础 → 终结技 → 空间技 → 心理战/高阶组合”排列，并标注每阶段进入条件与“未实测不可自动执行”。
5. 更新 `tools/knowledge/validate_terms.py` 或新增测试（位置 `tests/knowledge/`，若目录不存在则新建），校验：YAML 可解析；原文中出现的名称/别名均已映射；source/evidence_level/verified 为空约束；与现有 techniques 的引用关系合法。不要修改 M1 事实结论，不删除原文。
6. 运行全仓 pytest、ruff（若缺少依赖，按本 worktree 现有 `.venv` 或 `requirements-knowledge.txt` 说明），保持 315+ 测试通过。提交仅包含知识/文档/测试/脚本，不含音频/截图/模型。

## 验收

- 原笔记全部术语与别称可追溯到一个规范化条目；冲突与不确定性显式保留。
- 没有把社区口述当官方/实测；没有新增可执行游戏宏。
- 关系图/学习顺序清晰可读；YAML/引用/全仓测试/ruff 通过，提交并汇报覆盖率与歧义清单。
