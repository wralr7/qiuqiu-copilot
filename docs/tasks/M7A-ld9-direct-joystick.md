# M7A — LDPlayer 9 宿主内存直控摇杆（训练营可逆验证）

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。独占 `QiuQiuCleanE0`（emulator-5556），全开测试账号已登录，当前画面为 `训练失败 · 三角侧合 2/3`（按钮 `再玩一次`）。**只允许训练营教学；禁止进入真实对局。** 完成后写 `ops/local/worker-report.md`、提交并汇报。

## 用户最新方向（最高优先）

- 不再把视觉/触摸当主控制。优先直连底层：先写游戏内部摇杆向量/状态字段（本轮），随后评估直接调用/触发吐球、分身函数。截图/视觉只用于“当前是训练营教学页”的安全门与效果旁证。
- **训练失败不要退出游戏**：自动点击 `再玩一次`/重开当前教学并继续重试；失败后留在训练营。

## 已完成的只读宿主内存证据（lead，2026-12-30）

- 模拟器游戏基础包 19.6.0，运行态 19.7.3，x86_64 Android 9；宿主 `Ld9BoxHeadless.exe` 当前 PID 54880，游戏 PID 2634；工作集约 1.3GB。
- 只读扫描 `Ld9BoxHeadless` 可写提交内存 3.59GB，ANYE-Balls-Q 的多个旧特征码在当前版本唯一命中：`quanjuaob1`（`D8 00 00 00 63 04 00 00`）在 `0xbd50b270`，`biansuaob` 在 `0x53826e2c`，`yaoganjiexianaob` 在 `0x5443de88`，`fsjsaob` 在 `0x4deabcc2`，`fenshenjiexianaob` 在 `0x668bb9ad`，`yaoganhuitanaob` 在 `0x759dbf88`，`viewFeature` 4 处，`zsFeature` 唯一在 `0x60ee40e8`。
- LDPlayer9 偏移表：全局锚点 `base+0x38/+0x3C` 为摇杆 float32 向量（当前均 0）；`+0x98` 为 `tuqiu` 字段（当前 0）；`+0x31C` 为 ANYE 的 `shiye`（当前 -44.94，暂不作为视野）；`+0x2A8` 为体积候选。
- 自身坐标：`zsFeature` 命中 `0x60ee40e8`，按 ANYE 规则自身基址 = hit-8 = `0x60ee40e0`；当前三 float = `(-50.0, -50.0, 750.0)`（x、y、半径），与训练营初始一球一致。
- 视野：`viewFeature`（`00 00 48 44 FF FF FF FF`）候选 [0x3946ab18,0x692beeb8,0x70be046c,0x7cc6d748]；按“第一处 hit-8 为有限正值 0.1..100000”选 `0x692beeb0` = **17.664848**。这只是候选，需真实位移联动验证。
- 上述地址只对当前进程有效；工具必须重新扫描锚点并要求**唯一命中**，失败关闭，不可硬编码地址作为长期常量。源码研究与第三方许可说明见 `ops/local/research`（ignored），不得复制第三方代码进公开仓库。

## 目标

1. 新增宿主内存直控工具/模块（建议 `tools/device_probe/ld9_internal_control.py` + `tests/device/test_ld9_internal_control.py`；可把纯逻辑放 `src/qiuqiu/device/`）：
   - 查找/打开 `Ld9BoxHeadless` PID（`PROCESS_VM_READ|PROCESS_QUERY_INFORMATION`，只有 armed 写入时才加 `PROCESS_VM_WRITE|PROCESS_VM_OPERATION`）；支持 `--read-only`。
   - 扫描可写提交内存，验证全局 8 字节锚点/自身坐标 16 字节特征/视野候选；要求锚点与自身坐标唯一命中；任何缺失/多命中/读失败/值非有限一律 fail-closed，不写内存。
   - `read_state()` 返回摇杆 `(x,y)`、自身 `(x,y,radius)`、`view_range`、锚点地址；不包含玩家名/UID 等身份信息。
   - `pulse_joystick(x,y,duration_ms)`：硬限制 `|x|,|y| <= 1.0`、`duration_ms <= 500`（首轮建议 0.5、400ms）；按约 20ms 周期重复写锚点 `+0x38/+0x3C` 以保持；**无论成功/异常/中断，finally 必须写回 `(0,0)` 并读回验证**；写入失败时先尝试归零再报错。只允许写这两个 float，不碰其它字段。
   - 每次写/读回/自身坐标采样写 ignored `artifacts/m7a/writes.jsonl`（地址为相对锚点偏移或脱敏值均可，无身份信息）。
2. 实机训练营验证（QiuQiuCleanE0，全开账号）：
   - 先点击 `再玩一次` 回到 `三角侧合` 教学活动画面，截图确认不是失败/结算/大厅；预检连续两次 `read_state()`：joystick=(0,0)，自身坐标有限，半径合理。
   - 执行第一个可逆脉冲，例如 `(0.5, 0)` 400ms，50ms 采样自身坐标，随后零点；记录开始/峰值/结束坐标。若自身坐标无明显变化，依次单变量测试 `(-0.5,0)`、`(0,0.5)`、`(0,-0.5)`，每次独立脉冲、脉冲间零点并验证；最多 4 个方向，总写入时间尽量短，避免教学超时。若仍无效，可在末轮试 `1.0`，不得超界；如实报告。
   - 保存前后截图到 ignored `artifacts/m7a/`，视觉仅旁证球是否移动；若期间教学失败/超时，自动点 `再玩一次` 后继续/收尾，**不得退出训练营或进真实对局**。
   - 结束时确认 joystick 读回 `(0,0)`、游戏仍运行、无 crashe、无其它字段写入；记录写入频率/延迟、自身坐标响应延迟与方向关系（例如 +X 导致 self_x 增大还是减小）。
   - 同时记录 `read_state()` 在静止时自身坐标是否漂移，以及半径是否变化（确认球未分裂）。
3. 补单测（模拟/伪造内存，不访问真实进程）：特征匹配、唯一性/歧义 fail-closed、非法向量/时长、写入异常仍归零、读回验证、状态解析。若需要 Windows ctypes，仅在实际运行路径惰性导入，测试不应依赖真实进程。
4. 文档：`docs/workstreams/m7a-ld9-direct-joystick.md`（锚点/偏移/当前值、脉冲表、坐标前后、写入周期、视觉旁证、失败归因/后续吐球分身方案），profile 仅写本轮验证事实，worker-report 更新，`pytest tests/device` 与 `ruff` 通过，脱敏提交。

## 验收

- 至少一轮真实 `pulse_joystick` 在训练营活动画面执行且最终读回零；若能带动自身坐标/画面位移，记录方向与量化响应；若不能，给出字段/频率/机制层面的诚实归因，不放宽限制硬试。全仓测试/ruff 通过，无真实对局输入、无账号/原始媒体入库。
