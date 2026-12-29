# M3E — 设置说明归档、与当前客户端默认值对照

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。离线知识整理，**禁止访问手机/模拟器/ADB**。不改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`；完成后写本 worktree 的 `ops/local/worker-report.md`、提交并汇报。

## 必读

`docs/research/user-settings-notes-2026-12-30.md`、`docs/research/e0-client-19.6-clean.md` §5（当前热更运行态官方默认设置）、`knowledge/community-terms.yaml`、`docs/research/community-terminology.md`、`docs/research/learning-path.md`、`docs/research/source-register.md`、`tools/knowledge/validate_terms.py`。

## 目标

1. 登记来源 `USER-ORAL-SETTINGS-2026-12-30`（用户整理的社区/经验性说明，非官方，也未逐项实测），更新 `docs/research/source-register.md`，保留原文文档链接与限制。
2. 新增 `knowledge/settings.community.yaml`（或等价机器可读文件），覆盖原文所有设置项、作用原理、好处、注意点、声音/社交项与竞技玩家起点：
   - 字段至少：`id`、`canonical_name`、`aliases`、`category`（control / display / audio / social / recommendation）、`claimed_effect`、`claimed_benefits`、`cautions`、`competitive_suggestion`（可空）、`evidence_level: community`、`verified_for_version: []`、`source`、`client_observation`（与 E0 实际所见对应或 `not_observed`）、`ambiguities`。
   - 所有条目保持社区级，不把“好处/建议”写成已证实因果；如“合球动画是否纯视觉”“高画质显小”“平板视野是否可用”等原文未定内容保留歧义。
3. 新增 `docs/research/settings-map.md`：
   - 设置知识表（操作/画面与性能/声音/社交/竞技起点）；
   - 与 current clean E0（基础 APK 19.6.0、运行态 19.7.3(83001217)）实际可见设置的逐项对照：`matches`、`name_differs`、`not_observed`、`device_specific`（如平板/iPad、摇杆大小、左半屏 vs E0 默认全屏摇杆等）。指出“社区常用起点”不是默认值，不把建议当官方推荐；
   - 对 AI 自动操作的含义：哪些设置影响输入坐标/时序/视觉，哪些是我们不应替用户改的（明确“不自动改账号安全/社交/隐私设置”，未来若改操作设置也需显式授权与回读验证）。
   - 记录对 `GameProfile` 的影响：分辨率、帧率、摇杆区域/固定方式、分身触发、虚拟游标等需纳入标定，不能跨设置直接套坐标。
4. 新增 `docs/research/settings-learning-notes.md` 或更新 `learning-path.md` 增加一小段“训练前检查设置/基线建议”：强调先用默认值/大摇杆练稳、不要照搬主播数值，任何推荐项由用户自行选择，AI 只记录。
5. 校验脚本/测试：覆盖原文所有设置项/别名与竞技起点；验证 source/evidence 等级/`verified_for_version` 为空、与 E0 对照键合法。可扩展 `tools/knowledge/validate_terms.py` 或新增 `validate_settings.py` + `tests/knowledge/test_settings_notes.py`。保持全仓 pytest/ruff 通过。
6. 不提交音频/截图/模型/APK；不改设备 worktree；不修改任何运行中的模拟器设置。

## 验收

- 原文所有设置项可追溯；社区建议、当前客户端实测默认、未知项三层分清。
- 文档能直接指导 M3/后续标定：列出哪些设置会改变输入映射/视觉阈值但尚未验证。
- YAML/测试/ruff 通过，本地提交并汇报覆盖数、对照差异与下一步。
