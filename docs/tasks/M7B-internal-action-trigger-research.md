# M7B — 吐球/分身内部触发与 IL2CPP 直调可行性（离线研究）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/网络写入、禁止执行游戏动作**；只读本地 ignored 研究材料与源码，产出一个决策清晰的离线报告与安全的下一步实验设计。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景与已确认事实

- 用户要求停止把视觉/触摸作为主控制：先实现内部摇杆/状态字段直控，然后找吐球、分身函数并直接调用/触发。训练失败必须留在教学里连续重试。
- lead 已把研究仓库克隆到 ignored `D:\QiuQiuCopilot\ops\local\research\`：`ANYE-Balls-Q-729726295`、`Echo`、`BaoAux`；三者均无明显 LICENSE 文件或未确认许可，**只读参考，不复制源码/二进制进公开仓库**。
- 当前模拟器 19.6.0/运行态 19.7.3 宿主内存只读扫描：ANYE `quanjuaob1`、`biansuaob`、`yaogan...`、`fsjs...`、`fenshenjiexianaob`、`viewFeature`、`zsFeature` 等唯一/少量命中，joystick 字段 `anchor+0x38/+0x3C` 当前为 0，自身坐标 `(-50,-50,750)`，view range 候选 17.6648；`tuqiuaob`、`leidianneicuntuqiuaoPattern` 当前 0 命中。结果 JSON 在 ignored `ops/local/research/ld9_fast_scan_result.json`。
- APK 提取产物（ignored）：`ops/local/research/apk/base-19.6.0.apk`、`extracted/libil2cpp.so`（sha256 `faa24292...`）、`global-metadata.dat`、`globalgamemanagers`；Unity `2022.3.21f1`；`global-metadata.dat` 头为 `HTPX` + 高熵数据（非标准 0xFAB11BAF），`libNetHTProtect.so` 为网易 HTProtect，`libil2cpp.so` 无 `il2cpp_*` 导出（2587 dynsym 中 0 个 il2cpp），节区名混淆。当前 `libil2cpp.so` 与 `D:\dvelop\pojia\orca-injector\extracted\libil2cpp_game.apk.so` 哈希完全相同。
- 旧 Orca/remote vars（ignored 历史证据 `D:\dvelop\pojia\orca-injector\evidence\remote_vars_full.txt`）列出目标名字：类 `GameCoreCenter`/`PlayerBase`/`ControlBase`/`LocalDataManager`/`DrawCircle`；方法 `SendDevide`、`FreeTypePress`、`Move`、`ForceSendMove`、`get_SelfPlayer`；字段 `_JostickDir`、`lastSendDivideTime`、`lastSendSplitTime`、`lastSendSpitting`、`lastSendDevideMin`、`feed`、`jostickOffset` 等。**这些是 19.7.6/旧第三方配置证据，不是当前已解析/已调用证明。**
- 本地旧 `D:\dvelop\锁球功能开发`（自有工程）19.3.3 曾通过 Xposed + `/proc/self/mem` 写 `global+0x44/+0x48` 直控摇杆、读实体表；吐球/分身仍是调用 `injectEvent(MotionEvent)` 合成触点，不是直接调用游戏函数；标准 frida-il2cpp-bridge 在隐藏导出的进程上失败。`D:\dvelop\jshook` 是 19.3.3 的研究（README 记录 IL2CPP bridge 可用、`DrawCircle._ATimeFen1` 可读写），可只读参考其方法和结论。

## 目标

1. 细读 ANYE（`neicungongneng.cs`、`neicunheqiu.cs`、`nc*.cs`、`fuzhugongneng.cs`、`MainForm.cs`）与 Echo（`Memory.*`、`BallsMerge.cpp`）中所有吐球/分身相关特征/字段/写入和按键配合：
   - 分清哪些字段是“冷却/速度/限制/输入状态”，哪些会直接触发一次吐球/分身；记录精确源码位置、写入值、是否需要按住吐球键/鼠标/键盘或特定前台状态；标注任何“未验证/推断”。
   - 解释 `tuqiu`（anchor+0x98）、`chaojijietuqiu/chaojijiefenshen`、`neicuntuqiu`、`tuqiuaob`、`leidianneicuntuqiuaoPattern`、`fsjs`、`fenshenjiexian`、`lastSendDivideTime/lastSendSpitting` 等候选的作用与证据强度，禁止把冷却字段当触发函数。
   - `leidianneicuntuqiuaoPattern` 在训练画面 0 命中时的可能原因（只在实际对局/首次吐球后初始化？版本字段变化？），设计一个**只读+单个已知安全训练动作**的验证方案给设备线后续执行：先在训练营执行一次正常吐球，再搜索“0.05f 附近/特征码新版本”；如需写字段，必须单变量、小值、可逆、视觉/坐标双验证。不要在本卡执行。
2. 评估“直接调用 `SendDevide`/`FreeTypePress`/`Move`”的可行路径：
   - 合法可复用的开源/本地工具（frida-il2cpp-bridge、JSHook/FridaMod 本地旧工程、Xposed 模块等）在 19.6.0 上的现状：为什么导出被隐藏、HTPX 元数据如何影响类名解析、是否有运行时解密后的 metadata 或 `MetadataRegistration` 线索。
   - 从 `libNetHTProtect.so`/`libil2cpp.so` 与 `global-metadata.dat` 确认静态 Il2CppDumper 是否可行；若不可行，给出最小验证实验（例如 attach 后用 open-source 工具尝试列出程序集/类，或从进程内存搜索已解密元数据 magic/字符串 `SendDevide`/`ControlBase`），明确预期输出与失败判据，不夸大。
   - 直接方法调用需要对象实例（如 `PlayerBase`/`ControlBase` 的 self 单例）与方法指针/IL2CPP runtime invoke。评估是否存在可由旧 Xposed/内存扫描获得的 `GameCoreCenter` 静态实例或字段链；如果只能先改字段，明确说“字段直控已可行，真正函数直调尚需运行时 IL2CPP 桥”。
3. 产出：
   - `docs/research/m7b-internal-action-trigger-analysis.md`：结论先行（推荐顺序/可行性矩阵/证据等级/下一步实验/风险）；含源码证据表、候选字段用途表、直接调用障碍/最小实验清单。
   - 若找到纯离线可测试的解析器/安全辅助（如特征/字符串搜索 schema），可加少量代码/测试；不强制。
   - 不复制第三方源码/二进制/remote vars 全文进 tracked 文件；只写摘要、链接/仓库 commit、hash 与自有分析。不要改设备/语音/共享 STATE（lead 会整合）。

## 验收

- 明确指出当前可直接用的控制面（摇杆字段）、需要实验的吐球/分身触发候选、以及真正函数直调的可行路径与阻塞；每个结论有证据/源码位置或诚实标注未知。全仓 pytest/ruff 通过，提交本地 commit 汇报。
