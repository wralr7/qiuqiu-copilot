# M4F — 离线训练营合作四分宏：直线四分中合 + 四方四分中合

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`knowledge/profiles/ldplayer-clean-19.7.3.yaml` 的 `training_tutorials_m3h`、`docs/workstreams/m3-device-training.md` M3H 节、`src/qiuqiu/skills/training_camp.py`、`src/qiuqiu/device/training_backend.py`、`docs/workstreams/m4-core-training-macro.md`。

## 目标

1. 新增 `src/qiuqiu/skills/cooperative_camp.py`（或等价独立文件，不改 M4A/M4C 既有语义）：
   - 从 profile 的 M3H 实测条目构造不可变配方，严格校验 runtime `19.7.3(83001217)`、1920×1080、scope=技战室/非匹配/非真实对局、两个教学 `status: completed` 与各层 `verified_for_version`、关键坐标/时序缺失或范围不符即 fail-closed（`CooperativeRecipeError`）。
   - 实现直线四分中合与四方四分中合两个离线宏（可共用一个基类/事件计划）。**严格按 profile/docs 记录的已验证步骤与时序编码**，不要猜：直线每轮为两次独立“右偏→保持→指针2分裂(1827,973)80ms→指针1保持120ms→UP→等350ms”起手、停球(320,880)60ms、等待约0.35s、不碰摇杆连点分裂8次(80ms down/up、间隔170ms)；四方按记录的右偏稳0.35–0.65s（重置态取0.65s）→指针2分裂→指针1保持约1.2s→沿弧 MOVE(610,840)→(580,880)→(540,905)→(500,920)每步50ms→等0.25s→指针2分裂→等0.65s→停球(320,880)60ms→等约0.4s→8次分裂。若 profile 有更精确字段/区间，以 profile 为准并在文档列明。
   - 必须正确支持多指同时按住（指针1移动、指针2点击/分裂）与每轮重新起手；每轮结束必须通过显式注入 `verify_hook(round_result) -> bool` 才计数/进入下一轮；第 3 轮 verify=True 才发 `TUTORIAL_DONE`；verify=False 中止且不继续。
   - 注入 backend/clock/wait_ms/verify_hook；无真实 sleep、无设备连接；stop 运行前/等待中/按住中/事件间抢占，`stop_all()` 释放所有活动指针，重复 stop 幂等；backend/wait/verify/超时异常均 cleanup+ABORTED，不继续下一轮；不得把动作已发送当作完成。
   - 坐标/指针/动作只允许训练营已验证常量；未验证技巧不执行；不生成对局宏。
2. 测试 `tests/skills/test_cooperative_camp_macros.py`（fake backend/clock/wait/verify）：
   - 精确事件序列/时间线/多指生命周期、每轮重置、三轮 verify 后才 DONE、verify false/缺失/类型错误、stop 在各阶段 cleanup、异常/超时 cleanup、缺证/版本/坐标/状态不匹配 fail-closed、与 M4C `ScrcpyTrainingBackend` fake-controller 完整驱动一轮/三轮（若可复用）。
   - 保持全仓既有 500+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m4f-cooperative-camp-macros.md`：公开 API、两套事件时间线表、多指/停止/失败路径、为何仍仅离线教学、live 验证前置条件。不改 `knowledge/*.yaml` 或共享文件。

## 验收

- 两套宏精确复现 M3H 已验证配方，多指触摸顺序/释放正确，缺证与异常 fail-closed，无真实设备访问；测试/ruff 通过，本地提交并汇报。

