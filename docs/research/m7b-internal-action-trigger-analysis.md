# M7B — 吐球/分身内部触发与 IL2CPP 直调可行性（离线研究）

> 日期：2026-12-30。工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。范围：**仅离线只读**本地 ignored 研究材料、历史工作区与 APK 提取件；**未访问设备/ADB/网络写入，未执行任何游戏动作**。未复制第三方源码、二进制或 `remote_vars_full.txt` 全文；只记录摘要、定位、哈希与自有分析。

## 0. 结论先行

### 0.1 推荐顺序

1. **当前可直接用的控制面是摇杆字段，不是吐球/分身字段。** LD9 当前锚点 `quanjuaob1` 唯一命中；ANYE 的 `yaoganadr` 对应锚点 `+0x38`/`+0x3C`（x/y 两个 float），当前只读扫描为 `(0,0)`。该写入面在旧 19.3.3 工程中已有真机直控证据；19.7.3 当前版本的行为验证由 **M7A 设备卡**完成，本卡不写内存。`GameCoreCenter._JostickDir`（19.3.3 偏移 `0x408`，Vector3）是另一个版本的对象字段，不能与 LD9 锚点偏移混用。
2. **没有发现“只写字段就会触发一次吐球/分身”的已证实机制。** ANYE/Echo 中所有吐球、分身、合球脚本最终都依赖键盘/鼠标/触摸输入（`keybd_event`、`mouse_event`、`SendInput`、MotionEvent/uinput）或对冷却/限速/输入状态字段的改写；`tuqiu`、`fsjs`、`fenshenjiexian`、`chaojijietuqiu` 等不能当触发函数。`neicuntuqiu` 虽被 ANYE 标为“CALL吐球”，实现仍是对一个浮点字段写 `-1e9`/`0.05`，没有函数调用或输入事件证据，只能列为**候选字段写 / 推断**。
3. **`tuqiuaob` 是未使用的旧声明；`leidianneicuntuqiuaoPattern` 在训练初始画面 0 命中不能证明当前版本没有吐球逻辑。** 该模式以 `0.05f` 开头且看起来夹带元数据/对象字段索引；ANYE 界面要求“实战吐球后搜索”，因此首选解释是**首次吐球后/对局对象初始化后才出现**，其次是 19.6.0→19.7.3 热更导致的字段/索引变化、训练与对局分支差异、扫描范围（仅可写提交页）或默认值变化。必须按 §6 的只读+单动作方案复验，不能直接写字段试错。
4. **静态 `Il2CppDumper` 在当前 19.6.0 APK 上不可行（as-is）。** `global-metadata.dat` 是 `HTPX` + 文件大小的自定义高熵容器，没有标准 `0xFAB11BAF` 魔数或明文类名；`libil2cpp.so` 无 `il2cpp_*` 导出、无 `MetadataRegistration` 字符串，真实代码落在异常命名的可执行节区而非 16 字节的 `.text`，dynsym 名称被混淆。不能把旧 19.3.3/19.7.6 的静态偏移或 RVA 拿来用。
5. **最高优先级的直调路径是手机上的 JSHook 1.3.1 + FridaMod 17.7.3 只读探针。** 19.3.3 的 JSHook 内置 `frida-il2cpp-bridge`（文档为 v0.13.0）曾实测 `Il2Cpp.perform`、程序集枚举、静态方法调用和 `DrawCircle._ATimeFen1`；当前 19.7.3 可写内存也出现了 `BobMainScript` 9583 次、`GameCoreCenter` 85 次、`ControlBase` 52 次、`PlayerBase` 193 次、`SendDevide` 2 次、`FreeTypePress` 1 次。缺口是**隐藏的 `il2cpp_*` 导出解析**：先测试进程内 `dlsym(RTLD_DEFAULT, ...)` 是否可解析（`libunity.so` 有 466 个 `il2cpp_*` 字符串和 261 条 “not found”，但无 `DT_NEEDED libil2cpp`，像是运行时动态查找）。若可解析，用 `Il2Cpp.$config.exports` 手工映射后 `Il2Cpp.perform` 只读枚举类/方法/字段；若不可解析，需另做运行时解析/函数表定位，不能靠静态 dumper 或直接猜地址。
6. **真正函数直调仍需对象实例、方法签名和运行时 IL2CPP 桥。** 19.3.3 转储确认 `GameCoreCenter` 有静态 `get_instance()`、`PlayerBase.get_SelfPlayer()`，以及 `SendDevide()`、`SendSpit()`、`FreeTypePress(Boolean)`、`Move(Vector3)`、`ForceSendMove()` 等候选；但类归属、重载、RVA/偏移均为 19.3.3 历史证据，19.7.3 必须重新解析。当前可说的是：**字段直控已可行（目前限于摇杆字段，并待 M7A 当前版本验证）；真正函数直调尚需运行时 IL2CPP 桥。**

### 0.2 可行性矩阵

| 路径 | 现有证据 | 状态 | 适用版本 | 下一步 |
|---|---|---|---|---|
| LD9 锚点摇杆 float 字段直写 | 19.3.3 自有 LockBall 工程有真机 x/y 写入与坐标/惯性证据；当前锚点唯一，字段初值 `(0,0)` | 字段面可定位；当前版本运动效果待 M7A | 19.3.3 已 tested；19.6.0/19.7.3 只读定位 | M7A 单变量可逆脉冲+回读；本卡不写 |
| ANYE/Echo 吐球/分身字段写 | 源码只显示冷却/限速/输入状态字段，无独立触发证据；当前吐球 pattern 0 命中 | 未验证，不能当触发 | 第三方工具版本未知 | 先按 §6 只读复验，不直接写 `-1e9` |
| JSHook 1.3.1 + FridaMod 只读 Il2Cpp 探针 | 19.3.3 真机 bridge 可用；当前运行态类/方法字符串存在；导出被隐藏 | 最有希望；当前版本未验证 | 19.3.3 tested；19.7.3 hypothesis | 先测 `dlsym`/全局导出，再映射 `$config.exports` 枚举 |
| 独立 `frida-il2cpp-bridge@0.14.0` | 19.3.3 实测 `couldn't resolve export il2cpp_get_corlib`，因 `libil2cpp` 无常规导出 | 标准启动路径失败 | 19.3.3 tested failed；19.7.3 未测 | 仅作参考；优先 JSHook 内置桥，或手工映射导出 |
| 静态 `Il2CppDumper` | HTPX 加密/高熵 metadata；libil2cpp 无 il2cpp 导出、异常节区、无 `MetadataRegistration` | 不可行（as-is） | 19.6.0 APK tested static | 不投入；除非先获得运行时解密/API 定位 |
| Orca/libmodmenu 反射式方法 | 19.7.6 第三方闭源配置；19.6.0 日志有 `il2cpp api: ready=1`、`metadata bootstrap: retained=5 ready=1` | 仅历史外部证据；不复制闭源二进制/remote vars | 19.6.0/19.7.6 historical | 只作可行性提示；不作实现依赖 |
| 触摸/键盘合成吐球/分身 | ANYE/Echo/旧 LockBall 均有 keybd_event/SendInput/MotionEvent/uinput；分身按钮有 19.3.3 触摸证据，吐球按钮未完全稳定 | 既有备用路径；不是本轮主控制 | 旧版本/部分当前 | 仅作安全兜底与对照，不再优先 |

### 0.3 证据等级约定

- `tested`：有当前项目/当前版本直接读取、截图、坐标或测试记录。
- `historical`：旧版本（如 19.3.3/19.7.6）或历史工具源码/日志，只证明当时、当时环境的行为。
- `community`：第三方开源/半开源工具的实现意图或命名，未在当前版本复现。
- `hypothesis`：基于结构、命名、运行时字符串或版本差异提出的待验证解释。
- `verified_for_version`：`19.3.3` 表示旧版真机/转储；`19.6.0 APK` 表示静态安装包；`19.7.3 runtime` 表示当前运行态只读扫描；`unknown/none` 表示未验证。

## 1. 证据来源与边界

| 来源 | 身份/位置 | 版本/哈希 | 用途与限制 |
|---|---|---|---|
| ANYE-Balls-Q | ignored `ops/local/research/ANYE-Balls-Q-729726295`；`https://github.com/tuhfdh/ANYE-Balls-Q-729726295`；commit `997912e8b8de2d564b3b75bce20d1ca289c8bb66`（2026-10-09） | 第三方仓库，无明显 LICENSE；只读参考 | `neicungongneng.cs`、`neicunheqiu.cs`、`MainForm.cs`、`fuzhugongneng.cs`、`honggongneng.cs`、`nc*.cs` |
| Echo | ignored `ops/local/research/Echo`；`https://github.com/SoloHomie/Echo`；commit `c2e8917f3bba2bbe55021ec9751aceaf23bb4bbb`（2026-03-22） | 第三方仓库，无明显 LICENSE；只读参考 | `Memory.*`、`BallsMerge.cpp`、`MainWindow.cpp` |
| BaoAux | ignored `ops/local/research/BaoAux`；`https://github.com/wangluoba12/BaoAux`；commit `583ace0273805a083283c57abb617f16f8c16726` | iOS/tweak 风格，无明显 LICENSE | `AuxHUD.mm` 只有 split/feed 开关和毫秒间隔；`aux_core.c` 只有时间闸门；无 Android IL2CPP 触发证据 |
| 旧 JSHook 研究 | `D:\dvelop\jshook`（19.3.3，本地未提交工程） | 19.3.3 / Unity 2022.3.21f1 | `README.md`、`docs/PHASE2-NOTES.md`、`docs/TIANSHU-REVERSE.md`、`.work/tsxdump/BobMainScript.cs` |
| 旧 LockBall 研究 | `D:\dvelop\锁球功能开发`（19.3.3，本地未提交工程） | 19.3.3 | `LockBallXposed/V2_STATUS.md`、`LockBallAndroid/*.md`；只采纳自有工程经验 |
| 旧 Orca 证据 | `D:\dvelop\pojia\orca-injector\evidence` | 19.7.6/19.6.0 历史第三方记录 | `remote_vars_full.txt`、`function_gate_analysis.md`、`version_gate_and_login.md`、日志；不复制其二进制/完整配置 |
| 当前 APK | ignored `ops/local/research/apk/base-19.6.0.apk` | SHA-256 `3afa341805ea648b3d18891c6e127195d18a3b6fabe58870a4178c6321aa14d3`；172,633,180 B | 静态核对；未改包、未安装 |
| 当前运行态只读扫描 | ignored `ops/local/research/ld9_fast_scan_result.json`、`ld9_runtime_strings_result.json` | lead 提供的 19.7.3 运行态只读结果；非本卡重新采集 | 仅内存命中/字符串计数，不证明类解析或方法可调用 |
| APK 提取件 | ignored `ops/local/research/apk/extracted/` | 见 §2 哈希 | 只在内存中解析，未修改原件 |

## 2. 当前 19.6.0 APK 静态核对

### 2.1 关键文件与哈希

| 文件 | 大小 | SHA-256 | 结论 |
|---|---:|---|---|
| `base-19.6.0.apk` | 172,633,180 B | `3afa3418…1aa14d3` | 官方签名包；见 `e0-client-19.6-clean.md` |
| `extracted/global-metadata.dat` | 11,696,908 B | `aef41f82de5bfaeeefb3b318cdb6bbd7cc97815e60a0e7f43679f9f0389adb5a` | `HTPX` 自定义容器；非标准 metadata |
| `extracted/libil2cpp.so` | 93,494,544 B | `faa24292d2f854b608672297d4ce97634b077fe743f73a42c15907779087e921` | 被保护/混淆；与旧 Orca 提取件 `libil2cpp_game.apk.so` 哈希一致 |
| APK `lib/arm64-v8a/libNetHTProtect.so` | 4,395,000 B | `53dc7bbcb9b9ae8e17aae716b5d7b7ca48328c2337d682978cb26933fae6ab1e` | NetEase HTProtect；extracted 目录中不存在，仅 APK 内 |
| APK `lib/arm64-v8a/libunity.so` | 25,004,760 B | `7525cc4dadf6f0a5c66e2b293f20b0b02ce41eeb8725c6268f43aceb70ad8dc3` | 无 `DT_NEEDED libil2cpp`；有大量 `il2cpp_*` 查找字符串 |

### 2.2 `global-metadata.dat`：不能直接静态解析

- 前 8 字节：`48 54 50 58 0c 7b b2 00` = ASCII `HTPX` + 小端 `0x00b27b0c`；`0x00b27b0c = 11,696,908`，恰好等于文件大小。
- 整体 Shannon 熵约 `7.8962`，首 1 MiB 约 `7.974`；后续大量块接近 7.7–8.0。
- 正确标准 IL2CPP magic `0xFAB11BAF`（小端字节 `AF 1B B1 FA`）在文件中不存在；`il2cpp_get_corlib`、`MetadataRegistration`、`SendDevide`、`ControlBase`、`PlayerBase`、`GameCoreCenter`、`FreeTypePress`、`_JostickDir` 等明文字符串均不在文件中。
- 结论：它是**自定义加壳/加密 metadata 容器**，不是可直接喂给 Il2CppDumper 的标准 `global-metadata.dat`。文件头 8 字节之后的高熵内容及未知算法无法在离线阶段可靠解密。

### 2.3 `libil2cpp.so`：标准导出/节区不可用

- ELF64 little-endian，ARM64；16 个节区。异常点：
  - `.text` 大小仅 `0x10` 字节；
  - `.note.gnu.proc` 是可执行/可读节，大小 `0x4b68e38`（约 79 MB）；
  - `.note.gnu.text` 可执行，大小 `0x9f7f0`；
  - `.data` 大小 `0xcea7a0`；
  - `.dynsym` 2587 项，其中 2585 项有名字，但按名称匹配 `il2cpp_` 的项为 **0**；导出定义符号 2387 个，名称大量为乱码/混淆字符串（例如非标识符字节）。
- 全文件 raw 搜索：`il2cpp_get_corlib`、`il2cpp_init`、`il2cpp_domain_get`、`il2cpp_class_from_name`、`il2cpp_runtime_invoke`、`il2cpp_field_get_offset`、`MetadataRegistration`、`g_MetadataRegistration`、`SendDevide`、`FreeTypePress`、`ControlBase`、`PlayerBase`、`GameCoreCenter`、`_JostickDir`、`lastSendDivideTime`、`lastSendSpiting`、`HTPX`、`NetHTProtect` 等均为 0 或仅剩无关的 `il2cpp_override_stack_backtrace` 一处。
- `DT_NEEDED` 仅见 `liblog.so`、`libm.so`、`libdl.so`、`libc.so`、`libandroid.so`；不直接依赖 `libNetHTProtect.so`。
- 结论：没有可供标准静态 dumper 使用的 IL2CPP 导出或 `MetadataRegistration` 线索；不能把 `libil2cpp.so` 的文件偏移/节区名当作可靠方法地址。旧 Orca 提取件哈希相同，只说明是同一受保护二进制，不提供解密能力。

### 2.4 `libNetHTProtect.so` 与 `libunity.so`

- APK 内 `libNetHTProtect.so`（arm64）导出约 36 个已定义动态符号，含 `JNI_OnLoad` 与大量混淆名；字符串含 `com/netease/htprotect/factory/JNIFactory`、HTProtect 回调/配置类型、`AES-128/192/256-ECB/CBC/KW`、`TLS-RSA-WITH-AES...`、`libil2cpp.so`、inflate/deflate 及 `/dev/urandom`。这确认它承载 HTProtect 原生保护/加密相关能力，但**离线未证明**它具体如何解密/重定位 `HTPX` metadata，不能把某一种算法当事实。
- `libunity.so` 字符串含约 466 处 `il2cpp_`，包括两次 `il2cpp_get_corlib`、四次 `il2cpp_init`，以及 261 条 `il2cpp: function ... not found`；`dynsym` 中匹配 `il2cpp` 的名字为 0，`DT_NEEDED` 也不含 `libil2cpp.so`，但有 `dlopen`/`dlsym` 字符串。这支持“Unity 运行时按名称动态查找 IL2CPP 函数”的假设，而不是直接静态链接导出；**没有证明**隐藏导出一定能被 `dlsym(RTLD_DEFAULT)` 解析。

## 3. 当前 19.7.3 运行态只读证据（lead 提供）

### 3.1 内存锚点/字段扫描

`ld9_fast_scan_result.json`（只读，扫描约 3.59 GB 可写提交内存）要点：

| 模式/字段 | 命中 | 当前含义/限制 |
|---|---:|---|
| `quanjuaob1`（`D8 00 00 00 63 04 00 00`） | 1 | LD9 锚点唯一；ANYE 偏移表以它为 base |
| `biansuaob` | 1 | 全局变速/摇杆相关旧特征 |
| `nianheaob` | 1 | 粘合/动画旧特征 |
| `tuqiuaob`（45 字节旧声明） | 0 | 该模式在当前内存不存在；源码也从未使用它 |
| `leidianneicuntuqiuaoPattern`（25 字节） | 0 | 当前训练初始画面不存在；注意 MuMu wildcard 版 `neicuntuqiuaoPattern` 未在本次 fast scan 列表里 |
| `fsjsaob` | 1 | 分身加速相关旧特征命中 |
| `fenshenjiexianaob` | 1 | 分身解限相关旧特征命中 |
| `yaoganjiexianaob` / `yaoganhuitanaob` / `yaogan10000aob` | 各 1 | 摇杆限制/回弹/量级旧特征命中 |
| `ygtmaob` / `dljdaob` | 0 | 摇杆透明/单连点截断旧特征未命中 |
| `viewFeature` | 4 | 视野候选；按任务卡 lead 只读结果取有限正值 17.6648（候选，未在本卡验证） |
| `zsFeature` | 1 | 自身坐标候选；当前 `(-50,-50,750)`（仅位置/半径，不含身份） |
| 锚点 `+0x38`/`+0x3C` | 当前值 0/0 | ANYE `yaoganadr` 的 x/y float；当前静止状态 |
| 锚点 `+0x98` | 当前值 0 | ANYE `tuqiu` 字段；不能仅凭 0 判断是“可用/未初始化/冷却结束” |

说明：以上是只读命中/初值，不证明写入后 19.7.3 游戏响应；摇杆行为验证由 M7A 负责。`fsjsaob`/`fenshenjiexianaob` 命中仅说明旧特征字节还在，**不证明** ANYE 的字段偏移和值在当前版本仍是同一语义。

### 3.2 运行态字符串扫描

`ld9_runtime_strings_result.json`（lead 只读扫描约 3.60 GB，23.13 s）：

- 标准 metadata magic `AF 1B B1 FA`（`0xFAB11BAF`）：**0**；说明运行态也没有以标准未加密头形式直接出现。
- `BobMainScript`：9583 次；`GameCoreCenter`：85；`ControlBase`：52；`PlayerBase`：193；`DrawCircle`：30。
- `SendDevide`：2 次（命中地址 `0xb79556c1`、`0xb7a5fe29`）；`FreeTypePress`：1 次（`0xb7a1d383`）。
- 解释：这些名字在当前进程内存里是**可见字符串**，可能来自运行时解密后的 metadata/名称池，也可能来自反射/字符串字面量；扫描结果本身不证明 metadata 结构完整、类解析成功、方法有可调用实例。但它显著提高了“用运行时 IL2CPP API 或按名称解析”的可行性优先级。

## 4. ANYE / Echo 源码证据：字段写 vs 动作触发

### 4.1 ANYE（commit `997912e…`，第三方只读）

| 候选/位置 | 源码行为（精确位置） | 值/循环 | 判定 |
|---|---|---|---|
| `tuqiu`；`MainForm.cs:374,383,392,966,986,1003`；`neicungongneng.cs:236-249` | `tuqiu = anchor + 0x98`（LD5/LD9；MuMu `+0xAC`）；`tuqiuthread` 在 `checkboxtuqiu.Checked` 时每 1 ms 写 float `0` | 写 `0f`，持续循环；标题 `吐球双连点`/“吐球双连点搜索成功” | **冷却/间隔/双连点门控字段候选，不是触发函数**；无 key/mouse 调用；当前 `+0x98=0`，实际语义未验证 |
| `neicuntuqiu`；`MainForm.cs:50,53`；`neicungongneng.cs:760-777,845-895` | 按 `leidianneicuntuqiuaoPattern`/`neicuntuqiuaoPattern` 搜索；按钮文字“实战吐球后搜索”；勾选写 float `-1000000000f`，取消写 `0.05000000075f` | 单次字段写；无 `keybd_event`、无方法调用；搜索失败提示“请前往实战吐球后搜索” | 标签 `CALL吐球` 只是工具命名；**不是可证实的函数调用**；可能是吐球计时/调用门控/冷却字段，列为**未验证候选**。开启时与 `checkboxtuqiu` 互斥，启动的 `tuqiuthread` 因前者未勾选而不写 `tuqiu`（代码冗余） |
| `tuqiuaob`；`MainForm.cs:36-38`；README 行 50 | 45 字节数组声明；全仓库搜索无扫描/读取/写入调用 | 无 | **未使用旧声明**；当前 0 命中不能说明新版本吐球逻辑缺失 |
| `fsjs`；`MainForm.cs:46,636-648,1460-1485`；`neicungongneng.cs:50,674-697` | `fsjsaob` 搜索；`checkboxygyh_CheckedChanged` 写 float `0f`（启用）/`0.244964391f`（禁用）；旧初始化中 `+9`，另一路径 LD5/LD9 为 `+1` | 单次字段写；标题 `分身加速`；无输入合成 | **分身加速/限速字段，不是触发**；ANYE 自身对 `fsjs` 偏移存在 `+9` vs `+1` 矛盾，必须运行时复核 |
| `fenshenjiexian`；`MainForm.cs:47,676-689,1428-1457`；`neicungongneng.cs:674-697` | `fenshenjiexianaob` 搜索；`addr - 1`；写 `0f`（启用）/`0.12f`（禁用） | 单次字段写；标题 `分身解限1` | **分身限速/冷却字段，不是触发** |
| `chaojijiefenshen` / `chaojijietuqiu`；`MainForm.cs:650-674,1392-1425`；`neicungongneng.cs:300-315` | LD5/LD9：`base+0x90`、`base+0xA0`；MuMu：`base+0x9C`、`base+0x8C`；线程每 1 ms 各写 `0f` | 连续写 `0f`；标题 `解阻尼分身/吐球`/`超级解分身解吐球限速` | **阻尼/限速/冷却字段，不是触发**；没有调用 `SendDevide`/`FreeTypePress` |
| `dlj` / `tqdld`；`neicungongneng.cs:897-1038`；`MainForm.cs:48` | `dljdaob` 搜索；LD5/LD9 `tqdld = addr - 0xE6`；`AutoDljEngine` 在检测到 `qjdizhi+0x5C != 0` 后每约 1 ms 写 float `0` | 连续写 `0f`；标题 `单连点截断` | **输入/连点截断字段候选，不是触发**；当前 `dljdaob` 0 命中 |
| `yaoganadr`；`MainForm.cs:376/385/392,968/988/1005`；`fuzhugongneng.cs:1384-1385`；`neicunheqiu.cs:93-99` | 写锚点 `+0x38`/`+0x3C` 两个 float（LD9）；旧 LockBall 19.3.3 用 `global+0x44/+0x48` 并有真机证据 | 直接字段写；用于移动/方向 | **当前可用控制面候选**；19.3.3 已验证，19.7.3 由 M7A 验证；不是吐球/分身触发 |
| `nctqadr` / `neicunheqiu.tuqiu(int)`；`neicunheqiu.cs:15,58-62`；`MainForm.cs:377`（注释） | 写 int 的 helper 存在，但 `nctqadr` 从未赋值且 helper 无调用 | 无 | **死代码**，不要当触发入口 |

ANYE 的实际动作链（均依赖输入）：

- `neicunheqiu.cs:101-108` `KeyDown` 用 `MapVirtualKeyW` + `keybd_event`；`164-195` 自动锁球先写 `yaoganadr`，再 `keybd_event(tuqiujian, DOWN)` / 松开 `UP`；`221-243` 等三角宏先写摇杆向量，再 `KeyDown(fenshenjian)`，需要吐球时 `keybd_event(tuqiujian, DOWN)`、循环 `KeyDown(fenshenjian)`、最后 `tuqiujian UP`。
- `neicunheqiu.cs:300-570` 的原地/后仰/四分/半旋/旋转/蛇手宏同为摇杆字段 + `fenshenjian`/`tuqiujian` 键盘事件；`ncbanxuan.cs:385-392` 等“自动吐球”只设置 `ncyu...tq` 布尔标志，真正输入仍在 `neicunheqiu` 的键盘循环中。
- `fuzhugongneng.cs:1295-1323` 的“开始/停止 AI 锁球”是 `keybd_event(tuqiuKey, ...)` 按下/抬起；`1325-1391` 计算摇杆并写 `yaoganadr`；`1394-1477` 追踪触发“分身”宏时 `keybd_event(splitKey, ...)` 循环，仍不是直接调用游戏方法。
- `honggongneng.cs:450-551` 的二分/四分/八分/十六分/杠杆/原地宏都调用 `KeyDown(neicunheqiu.fenshenjian)` 或 `keybd_event`；`603-617` 的 `KeyDown` 仍是 `keybd_event`。
- 因此：ANYE 的 `tuqiu`/`fsjs`/`fenshenjiexian` 等字段写入只影响冷却/速度/限制/状态；ACTION 仍由输入事件驱动。**没有找到 ANYE 直接调用 `SendDevide`/`FreeTypePress` 的证据。**

### 4.2 Echo（commit `c2e8917…`，第三方只读）

| 候选/位置 | 源码行为 | 判定/限制 |
|---|---|---|
| `Memory::writetuqiu`；`Memory.h:14,73,94`；`Memory.cpp:55-58`；`MainWindow.cpp:303,2161-2171` | `tuqiuAdress = patternAddresses[0] + 0xA0`（该赋值位于 `MainWindow.cpp:295-358` 的注释块）；`writetuqiu` 只做 `WriteProcessMemory(..., &value, 4)`；仅由全局键盘 hook 在 `key->vkCode == tuqiujian` 且 `tuqiuFlag` 时调用，写入 `0` | **按键触发的冷却/间隔清零字段**，不是动作触发；键盘按下是前提。`Memory::Scanner()`（`Memory.cpp:122-125`）为空，`tuqiuAdress` 在当前 HEAD 未实际赋值，故源码意图不等于可运行 |
| `writefsjiexian` / `writeyaoganjiexian`；`Memory.cpp:60-68`；`MainWindow.cpp:369-424` | 写 float 到 `fsjiexianAdress`/`yaoganjiexianAdress`；UI flag 有接线 | 当前未发现周期调用，地址初始化也在注释块；属于**限速/解限字段候选**，无触发证据 |
| `BallsMerge.cpp:18-55` | `SendScanKey`/`KeyDown`/`KeyUp` 使用 `SendInput` + `MapVirtualKeyW` 扫描码 | 输入合成，不是 IL2CPP 调用 |
| `BallsMerge.cpp:58-112,383-412,414-455,560-655` | 宏先计算坐标并 `writePos` 写摇杆，再 `SendScanKey(fenshenjian)`；需要吐球时 `KeyDown(tuqiujian)`、循环分身键、`KeyUp(tuqiujian)` | 分身/吐球仍靠键盘输入；`writePos` 只写摇杆（`Memory.cpp:98-105`） |

结论：Echo 的设计意图支持“`tuqiu` 是吐球冷却/间隔字段”的命名语义，但没有提供“写字段即可发起动作”的证据；Echo 当前 HEAD 甚至未接通该地址。ANYE/Echo 都没有可复用的直接函数调用实现，也没有清晰许可证，故不复制其代码。

## 5. 候选字段/方法用途总表

### 5.1 字段

| 名称 | 来源/版本 | 观察类型/偏移（若已知） | 实际行为 | 作用判定 | 直接触发？ | 证据等级 / `verified_for_version` |
|---|---|---|---|---|---|---|
| `tuqiu` | ANYE；当前 LD9 `anchor+0x98` | float；`+0xA0/+0xAC` 其他环境值 | 1 ms 循环写 `0`，UI “吐球双连点” | 吐球连点/间隔/冷却门控候选 | 否 | community/historical；19.7.3 仅只读值 0 |
| `neicuntuqiu` | ANYE pattern 地址 | float；pattern 首 4 字节为 `0.05f` | 写 `-1e9`（启用）/`0.05`（取消）；需“实战吐球后搜索” | “CALL吐球”标记的计时/门控/冷却字段候选；函数调用未证实 | 未知（推断否） | community/hypothesis；19.7.3 当前 pattern 0 命中 |
| `tuqiuaob` | ANYE `MainForm.cs:36-38` | 45 字节旧数组 | 无扫描/使用调用 | 遗留未使用模式 | 否 | community/historical；当前 0 命中 |
| `fsjs` | ANYE `fsjsaob` | float；写 `0`/`0.244964391`；偏移有 `+9`/`+1` 矛盾 | 分身加速/限速 | 否 | community/historical；当前特征命中但语义未验证 |
| `fenshenjiexian` | ANYE `fenshenjiexianaob` | float；写 `0`/`0.12` | 分身解限/冷却 | 否 | community/historical |
| `chaojijiefenshen` | ANYE 锚点 `+0x90`（LD） | float；连续写 `0` | 解阻尼/解限 | 否 | community/historical |
| `chaojijietuqiu` | ANYE 锚点 `+0xA0`（LD） | float；连续写 `0` | 吐球解阻尼/解限 | 否 | community/historical |
| `tqdld` | ANYE `dljdaob - 0xE6`（LD） | float；连续写 `0` | 单连点截断 | 否（候选限制字段） | community/historical；当前模式 0 命中 |
| `tuqiuAdress` | Echo `patternAddresses[0]+0xA0` | float；键盘 hook 写 `0` | 吐球冷却/间隔字段 | 否；需真实 keydown | community/historical；当前 19.3.3 旧工程，setup 被注释 |
| `fsjiexianAdress` / `yaoganjiexianAdress` | Echo `Memory.cpp:60-68` | float 写入 helper；地址初始化注释 | 分身/摇杆限速 | 否 | community/historical |
| `_JostickDir` | 19.3.3 `BobMainScript` 转储 `GameCoreCenter:14437` | `UnityEngine.Vector3`，偏移 `0x408` | 摇杆方向状态 | **输入状态/控制面**，不是吐球/分身触发；与 LD9 anchor 不同 | historical；19.3.3 |
| `lastSendSplitTime` / `lastSendDivideTime` / `lastSendSpiting` / `lastSendSpitingMin` / `lastSendDevideMin` | 19.3.3 转储 `14449-14475` | 均为 `System.Single`；偏移 `0x464/0x468/0x470/0x48c/0x510` | 最近发送/冷却时间记录 | **冷却时间字段**，不是动作 | historical；19.3.3 |
| `SpitingDeltaTime` / `spitingCount` / `spitingMaxCount` / `spitingTime` / `lastCTTime` 等 | 19.3.3 转储 `14453-14474` | EncryptFloat/Int/float 等 | 吐球节流/计数/CT 状态 | 冷却/限制/计数 | historical；19.3.3 |
| `_skillFeedPress` / `freeTypeFlag` / `feed` / `pressCount` | 19.3.3 转储 `14458-14478` | bool/int/MsgFeed/int | 输入状态/消息数据 | 状态字段，不是独立触发 | historical；19.3.3 |
| `SplitCloseDampUpTimeMin` / `SplitOpenDampUpTimeMin` 等 | 19.3.3 转储 `14471-14474` | EncryptFloat | 分身阻尼/限速参数 | 限制字段 | historical；19.3.3 |

> 拼写提醒：19.3.3 转储与 Orca remote vars 使用的是 `lastSendSpiting`（一个 `t`），不是 `lastSendSpitting`；搜索/写代码前必须核对实际字段名。`Devide` 也是游戏字段/方法的原始拼写，不要改成 `Divide`。

### 5.2 方法（19.3.3 转储；仅历史证据，当前 19.7.3 必须重查）

| 声明（19.3.3 `BobMainScript.cs`） | 位置 | 作用候选 | 备注 |
|---|---|---|---|
| `static GameCoreCenter get_instance()` | `14897` | 取得 `GameCoreCenter` 单例 | 场景未加载时可能为 null；`<instance>k__BackingField` 静态字段在 `14273` |
| `static PlayerBase get_SelfPlayer()` | `16668` | 取得自身 `PlayerBase` | `_SelfPlayer` 静态字段在 `16559`（偏移 `0x8`）；`get_SelfPlayer` 为 static |
| `void Move(UnityEngine.Vector3 direction)` | `14983` | 移动/设置方向 | 参数为 Vector3；不是零参数 |
| `void SendMove()` / `ForceSendMove()` | `14984-14985` | 发送/强制发送移动 | 无参数 |
| `void SendDevide()` | `15006` | 分身动作候选 | 无参数；remote vars `mtd_split=SendDevide`；**不是已调用证明** |
| `void SendSpit()` | `15010` | 吐球动作候选 | 无参数；19.3.3 转储存在，但不在 remote vars 的 split 字段；必须核对当前版本 |
| `void FreeTypePress(bool ispress)` | `15003` | 连吐/按压状态候选 | 1 个 bool；与 `FreeTypeClick(bool)`、`AutoSpiting()`、`PlayerSpiting()`、`FreeTypeSpiting()` 相邻 |
| `void FreeTypeClick(bool force)` | `15004` | 单次连吐候选 | 1 个 bool；未验证 |
| `void AutoSpiting()` / `PlayerSpiting()` / `FreeTypeSpiting()` | `15000-15002` | 自动/玩家/连吐入口候选 | 无参数；未验证 |
| `void SetFreeTypeFlag(int flag)` | `15005` | 设置连吐标志 | 1 个 int；未验证；字段 `freeTypeFlag` 见 `14461` |
| `DrawCircle` 等 | `11745` 起 | 球渲染/对象；`_ATimeFen1` 等 | 19.3.3 JSHook 已验证 `DrawCircle._ATimeFen1` 读写；与本卡吐球/分身触发不同 |

注意：19.3.3 转储的 RVA 字段存在大量重复（例如 `SendDevide`、`SendSpit`、`Update`、`OnDestroy` 等多处显示 `0x017b4d70`），不能把这些数字直接当最终方法指针；`SendSpit` 还在 `SnayTLifeInGamePanel:270365`、`BigBallSnayInGamePanel.SnayBtn:575006`、`TLifeSnayInGamePanel.SnayBtn:665063` 等同名位置出现，**按名字查找必须带声明类**。所有 19.3.3 偏移仅用于理解对象链，不能硬编码到 19.6.0/19.7.3。

### 5.3 19.3.3 对象链（供运行时探针设计参考）

- `GameCoreCenter` 继承 `UnityEngine.MonoBehaviour`（`14271`）；静态 `<instance>k__BackingField` 在 `0x0`，`get_instance()` 为 static。
- `GameCoreCenter` 字段：`PlayerDic`（`Dictionary<ulong, PlayerBase>`，`0x58`）、`BallDic`（`Dictionary<uint, DrawCircle>`，`0x70`）、`BallUpdateList`（`BetterList<ControlBase>`，`0x78`）、`SelfPlayerID`（`0x180`）、`_JostickDir`（`0x408`）、`feed`（`0x528`）等。
- `PlayerBase`：`ID`（`0x10`）、`Name`（`0x18`）、`BallList`（`0xb8`）；静态 `_SelfPlayer` 在 `0x8`，静态 `get_SelfPlayer()`；`PlayerBase` 不是 `ControlBase` 的子类。
- `ControlBase`：每个球一个对象；`Player`（`PlayerBase`，`0x30`）、`BallInfo`（`0x28`）、`SelfDC`（`DrawCircle`，`0x60`）、`NetPosition`（`0x88`）、`CurPos`（`0xc8`）等。
- 旧 JSHook `PHASE2-NOTES.md:24` 记录：大厅中 `GameCoreCenter.instance` 和 `CameraFollow.instance` 为 null；进入教学/对局后才非 null。因此任何实例方法/字段读取、调用都必须先验证当前场景已加载，不要在 null 实例上调用。
- 旧 LockBall Xposed（19.3.3）用 Xposed + `/proc/self/mem` 直写摇杆/读实体表（`reuse-register.md:13-33`、`LockBallXposed/V2_STATUS.md`），但它没有 IL2CPP 方法调用，只是内存读写；它能提供对象/字段定位思路，不能直接给出当前 19.7.3 的 `GameCoreCenter` 实例或方法指针。当前若 JSHook 桥不可用，只能靠特征码/内存扫描定位字段（当前只确认摇杆锚点，尚未确认 `GameCoreCenter` 实例地址）。

## 6. `tuqiuaob` / `leidianneicuntuqiuaoPattern` 0 命中的解释与验证方案

### 6.1 为什么 `tuqiuaob` 0 命中相对不具信息量

`ANYE MainForm.cs:36-38` 定义了 45 字节 `tuqiuaob`，但全仓库没有搜索/使用它的代码；README 行 50 只是泛泛列出特征码数组。它是**未使用的遗留声明**，其 0 命中不能推断当前游戏没有吐球/分身功能，也不能把它与新版本的 `leidianneicuntuqiuaoPattern` 混为一谈。

### 6.2 `leidianneicuntuqiuaoPattern` 的可能原因（按优先级）

1. **首次吐球后才初始化/写入（强候选）**：ANYE 按钮文案明确是“实战吐球后搜索”，失败提示是“请前往实战吐球后搜索”；当前扫描处于训练场静止初始状态，`anchor+0x98` 也为 0。若目标对象/字段在第一次吐球后创建或值从 0 变为 `0.05f`，初始扫描必然 0 命中。这是与源码 UI 语义最一致的解释，但本卡未实测。
2. **19.6.0 基础包→19.7.3 热更/版本字段索引变化（强候选）**：模式含 `B0 00 03 00 ... F0 02 03 00 9D 02 02 00 06` 这类看似元数据/字段索引的序列；ANYE 是旧第三方工具，MuMu 版本还在中间用 `??` 通配且 `9D`/`9F` 不同。热更可能改变字段索引、类布局或序列化顺序，导致旧 25 字节完全匹配失败。
3. **默认值/冷却计时在初始状态不是 `0.05f`（候选）**：pattern 首 4 字节 `CD CC 4C 3D` = `0.05f`（小端）；如果该字段实际是吐球间隔/CT 且初始为 0 或经热更改为其他值，初始扫描不会命中；只有动作后才出现 0.05 附近值。
4. **训练场与真实对局使用不同对象/分支（候选）**：ANYE 明确要求“实战吐球后”，可能该对象/字段只在接入真实对局的控制对象上存在，教学场景没有同一实例；但“实战”也可能只是作者的保守说法。需训练营先做一次正常吐球对比。
5. **扫描范围/对象未映射（候选，较弱）**：lead fast scan 只扫可写已提交页；如果该 pattern 实际位于只读序列化 metadata、代码段或尚未分配的对象页，0 命中不代表不存在。模式看起来有点像元数据/对象描述而非单纯 float 字段，需要记录保护属性验证。
6. **旧 pattern 本身已过时（候选）**：`leidian...` 针对旧版本/旧模拟器布局；当前 `19.7.3` 可能完全换了字段或数值。需要版本化新特征码，而不是假定旧 pattern 必然存在。

### 6.3 后续设备卡的只读+单动作验证方案（本卡不执行）

**前置/安全门**

- 仅训练场/教学活动画面；测试账号或模拟器全开账号；不得进入真实对局；任何失败留在教学并重试，不退出游戏。
- 先做两次只读基线：锚点唯一命中、`anchor+0x98`/`+0x90`/`+0xA0`、`fsjs`/`fenshenjiexian` 候选地址可读且值有限；保存脱敏结果，不写内存。
- 记录场景/角色/体重/自身坐标/截图哈希（不记录昵称、UID、设备序列号）。

**步骤**

1. **基线扫描（只读）**：在训练初始静止画面，扫描 `leidianneicuntuqiuaoPattern`、`neicuntuqiuaoPattern`（wildcard）、`tuqiuaob`、`dljdaob`、`fsjsaob`、`fenshenjiexianaob`；读取 `anchor+0x98` 和所有候选字段原始字节；记录命中数和保护属性。
2. **执行一次已知安全正常吐球**：通过现有已验证的触摸/按键方式执行一次吐球（不引入新直调/新字段写入）；确认画面出现孢子/体重变化（视觉+自身半径/坐标旁证）。等待一个短 cooldown（例如 200–500 ms），再以完全相同范围扫描；记录 pattern/候选字段前后值。
3. **若 0 命中**：再执行一次正常吐球（总共最多 2–3 次），分别在动作后立即和短等待后重扫；同时检查：
   - wildcard `neicuntuqiuaoPattern` 是否命中；
   - 以 `CD CC 4C 3D`（0.05f）为起点的短 anchor 搜索，附近是否出现相似的元数据/对象结构（只读，不写）；
   - 当前场景是否已加载真实控制对象（若 JSHook 只读探针可用，确认 `GameCoreCenter.instance` 非 null）。
4. **若找到 pattern/字段**：记录地址、模块/匿名内存、保护属性、前后值、周围字节摘要；先在只读状态确认字段语义（例如只在吐球后变化、冷却期间变化）。**不要直接写 `-1e9`**。
5. **只有在字段已确认且需要验证写效应时**才做单变量小值可逆测试：每次只改一个字段、只改一个小范围值（优先恢复原值/0），写入前记录原始 4 字节，写入后立即读回；用同样的手动输入序列重复一次，视觉（球/孢子）与自身坐标/半径双验证；无论成功/异常/超时都写回原始值并读回确认；不写 `-1e9` 等极端哨兵值，不连续循环，不碰其他字段。
6. **成功判据**：
   - 首次正常吐球后 pattern 出现/字段值发生可重复变化；或
   - 在相同输入序列下，单变量字段写使吐球节拍/次数发生可重复变化；或
   - 无任何输入、仅字段写就产生新球/孢子/体重变化（只有这种情况才可升级为“直接触发候选”，仍需多次复验）。
7. **失败/停止判据**：
   - 2–3 次正常吐球后仍 0 命中，或 wildcard/短 anchor 仍无结果；
   - 字段写后无视觉/坐标变化，或游戏异常/卡顿/崩溃/残留值未恢复；
   - 任何场景不再满足训练门禁、或出现未知覆盖层/结算页；
   - 立即停止并恢复原值，记录“冷却/限制字段或未知”，不夸大。

**输出**：保存脱敏扫描表（pattern、命中数、字段前后值、保护属性、动作时间、视觉/坐标变化）和结论；不把原始截图/视频/内存 dump 纳入 tracked。若后续需要实际调用 `SendDevide`/`FreeTypePress`，必须先通过 §7 的 JSHook 只读探针与对象/签名验证。

## 7. IL2CPP 直接调用路径与最小验证

### 7.1 静态路径为什么不可行

| 标准静态 dumper 需要 | 当前 19.6.0 实际 | 影响 |
|---|---|---|
| 标准 `global-metadata.dat` magic `0xFAB11BAF`、可读明文 metadata | `HTPX` + size + 高熵内容；无 `AF 1B B1 FA`、无明文字符串 | 不能解析类/方法/字段表 |
| `libil2cpp.so` 的 `il2cpp_*` 导出/`MetadataRegistration` | 2587 dynsym 中 0 个 il2cpp 名称；全文件无 `MetadataRegistration`；导出名称混淆；`.text` 仅 0x10 B | 不能按标准符号找 API/注册表 |
| 常规 `libil2cpp` 代码/节区布局 | 真实可执行代码在 `.note.gnu.proc` 等异常节区；`.data` 巨大 | 静态 RVA/函数边界不可靠；不能把旧 dump 的 RVA 直接搬用 |
| 与当前版本匹配的旧 dump/偏移 | 只有 19.3.3/19.7.6 历史 dump/remote vars | 版本不匹配时字段/方法/类名都可能变化；当前类名虽在运行态字符串出现，但未证明结构一致 |

结论：**静态 Il2CppDumper（as-is）不可行**。除非先获得运行时解密后的 metadata、HTProtect 的精确解密方法，或从运行时 API/函数表反推；这些均不在本卡完成。

### 7.2 运行时桥与隐藏导出

- 旧 19.3.3：`D:\dvelop\jshook` 的 `docs/PHASE2-NOTES.md:8-9` 记录 JSHook 1.3.1 + FridaMod 17.7.3 的 `Il2Cpp.perform`、程序集枚举、静态方法调用可用，共 71 个程序集，主要业务在 `BobMainScript`；`docs/TIANSHU-REVERSE.md:43-61` 记录 `DrawCircle._ATimeFen1` 等字段读取/写入成功。注意这是 **19.3.3**，不是当前 19.7.3 的验证。
- 旧 19.3.3 独立 `frida-il2cpp-bridge@0.14.0` 在 `LockBallXposed/V2_STATUS.md:196-200` 报 `couldn't resolve export il2cpp_get_corlib`；同一工程确认 live `libil2cpp.so`/`libunity.so` 无常规 `il2cpp` 导出，说明标准 bridge 启动路径在隐藏导出进程上失败。
- JSHook 1.3.1 本地文档 `api__md25.md:1-3` 说明其内置的是 `frida-il2cpp-bridge` v0.13.0；该文档明确提供 `Il2Cpp.$config`，并能用 `Il2Cpp.$config.exports` 覆盖/映射导出（同文档 29-45 行；v0.14.0 的 `dist/index.d.ts:84-88,125-143` 也定义同一配置与用途）。
- 19.7.3 当前运行态有 `BobMainScript`、`GameCoreCenter`、`ControlBase`、`PlayerBase`、`SendDevide`、`FreeTypePress` 字符串（§3.2），说明名字在运行期至少存在；这不等于桥已能解析，也不等于 metadata 结构可被标准 dumper 读取。HTPX 对类名解析的影响主要是**静态读取不可能**；运行时桥如果拿到正确的 `il2cpp_*` 函数地址，主要靠 `il2cpp_*` API 解析名称，不依赖离线读取 `global-metadata.dat`。因此关键阻塞是**导出地址获取**，不是名字是否存在于进程。
- 运行时解密后的 metadata/`MetadataRegistration`：目前只看到名字字符串，**没有**在静态 `libil2cpp.so` 找到 `MetadataRegistration`/`g_MetadataRegistration`，也尚未从运行态找到可验证的 `MetadataRegistration` 表或解密后 metadata 起始地址；运行态字符串只能证明名字在某处可见（可能是名称池、反射数据或字符串字面量），不能把它当作 metadata 结构已可解析的直接证据。
- 其他工具：旧 LockBall Xposed 属于内存读写/触摸注入路线，不能直接调用 native IL2CPP 方法；BaoAux 只做 UI 开关与毫秒节流，不含 IL2CPP 直调。`frida-il2cpp-bridge` 是开源桥，但旧 19.3.3 独立版在隐藏导出上失败；JSHook 内置版在旧版可用，因此本卡优先 JSHook/FridaMod。

### 7.3 `dlsym` 假设（重点验证项，未验证）

- `libunity.so` 无 `DT_NEEDED libil2cpp`、dynsym 无 `il2cpp` 名，但字符串有 466 处 `il2cpp_`（含 `il2cpp_get_corlib`、`il2cpp_init`）、261 条 `... not found`，并含 `dlopen`/`dlsym` 字符串。这符合“Unity 运行时按名称动态查找 IL2CPP API”的模式。
- 假设：HTProtect 可能 hook/代理了 `dlsym`/导出解析；标准的 `Module.findExportByName('libil2cpp.so', ...)` / ELF 导出枚举失败，但进程内 `dlsym(RTLD_DEFAULT, 'il2cpp_get_corlib')` 可能返回有效地址。**未证实，不夸大。**
- 最小验证：JSHook/Frida 脚本只读调用 `Module.findExportByName(null, name)`、`Module.findExportByName('libil2cpp.so', name)`、`Module.findExportByName('libunity.so', name)`，并用 `libdl.so` 的 `dlsym` 对 `name` 做测试（Android bionic `RTLD_DEFAULT` 为 `(void*)0`；见本地 NDK `dlfcn.h` 的 bionic 条件定义）。打印地址，不写内存、不调用目标函数。
- 若 `dlsym` 返回非空：用 `Il2Cpp.$config.exports` 为 bridge 手工映射这些名称（config 优先于 `Il2Cpp.module.findExportByName`）；然后 `Il2Cpp.perform` 只读枚举。
- 若 `dlsym` 返回空：不能据此断言整个路径不可行（可能函数表/内部 resolver 未走 global symbol），但需要另找 libunity/dynamic resolver 的查找路径或函数指针表；成本明显升高，且不应盲猜地址/挂钩子。旧 JSHook 记录的高强度 Stalker 曾导致进程崩溃（`V2_STATUS.md:212`），禁止用高强度 Stalker 作为第一步。

### 7.4 JSHook 1.3.1 只读探针：前置条件与设备步骤（不执行）

**当前手机状态（lead 提供，本卡未自行访问设备）**：

- 物理手机已安装 `me.jsonet.jshook` 1.3.1；当前 `enabled=3/stopped=true`（disabled-user），同一批 9 个 hook 包可逆禁用；game PID 10183 仍在运行。
- 测试账号训练营未全部解锁；只读类/方法枚举不要求全开训练内容，但实例字段/实际动作验证需后续在可用的基础教学场景或全开模拟器账号验证。

**步骤（交给 lead/设备线）**：

1. 记录当前包状态：`dumpsys package me.jsonet.jshook`/当前 disabled 列表（只读）；确认游戏/账号处于安全页面，最好大厅或基础教学，不在真实对局。
2. 准备一个**新的只读探针脚本**（草案见 §7.5），只打印程序集/类/字段/方法元数据；不要加载旧 `dist/tianshu-offline.jshook.js`（它会调用 Unity 方法），不要修改/重打包第三方库，不要联网。
3. 仅可逆启用 `me.jsonet.jshook`（按当前系统/root 管理方式；例如等价于 `pm enable --user 0 me.jsonet.jshook`），确认其余 8 个包的 disabled 状态不变。若 JSHook 需要在进程启动时注入，再计划一次受控游戏重启；不要在当前实例盲操作。记录操作前后包状态与游戏 PID。
4. 在安全大厅/教学场景运行只读探针，保存脱敏日志（不包含昵称、UID、设备序列号、账号票据）。先看 `dlsym`/全局导出解析结果，再看 `Il2Cpp.perform`/程序集/类/方法枚举。
5. 探针只读，不调用 `SendDevide`/`FreeTypePress`/`Move`，不写内存，不 hook 游戏函数；若探针导致异常/崩溃，立即停止并记录错误。
6. 结束后卸载/停止脚本，恢复 `me.jsonet.jshook` 到原始 disabled-user/stopped 状态（如 `pm disable-user --user 0 me.jsonet.jshook` 等价操作），核对 9 个包状态与操作前一致；游戏保持在安全页面。

### 7.5 只读 JSHook/FridaMod 探针草案（仅草案，不执行）

> 目的：验证导出解析与类/方法/字段枚举；**不调用任何游戏方法，不写内存，不枚举 GC 堆**。若 `Il2Cpp` 全局不存在或 `Il2Cpp.perform` 不可用，只记录错误。不同 JSHook 打包方式可能用 `globalThis.Il2Cpp` 或模块注入；以实际日志为准。

```javascript
// Draft only. Read-only export/class metadata probe. Do NOT invoke game methods.
(function () {
  const names = [
    "il2cpp_get_corlib", "il2cpp_domain_get", "il2cpp_domain_get_assemblies",
    "il2cpp_assembly_get_image", "il2cpp_image_get_name",
    "il2cpp_image_get_class_count", "il2cpp_image_get_class",
    "il2cpp_class_from_name", "il2cpp_class_get_name", "il2cpp_class_get_namespace",
    "il2cpp_class_get_methods", "il2cpp_class_get_fields",
    "il2cpp_class_get_method_from_name", "il2cpp_class_get_parent",
    "il2cpp_class_get_interfaces", "il2cpp_class_get_nested_types",
    "il2cpp_class_get_flags", "il2cpp_class_get_image",
    "il2cpp_class_get_assemblyname", "il2cpp_class_get_element_class",
    "il2cpp_class_get_declaring_type", "il2cpp_class_get_static_field_data",
    "il2cpp_class_get_type", "il2cpp_class_is_value_type",
    "il2cpp_class_is_enum", "il2cpp_class_is_generic",
    "il2cpp_class_is_inflated", "il2cpp_method_get_name",
    "il2cpp_method_get_param_count", "il2cpp_method_get_param",
    "il2cpp_method_get_return_type", "il2cpp_method_is_instance",
    "il2cpp_method_is_static", "il2cpp_field_get_name",
    "il2cpp_field_get_offset", "il2cpp_field_get_type",
    "il2cpp_field_static_get_value", "il2cpp_type_get_name",
    "il2cpp_thread_attach", "il2cpp_thread_current", "il2cpp_thread_detach",
    "il2cpp_is_vm_thread", "il2cpp_object_get_class", "il2cpp_object_get_size"
  ];
  const dlsymAddr = Module.findExportByName("libdl.so", "dlsym")
    || Module.findExportByName(null, "dlsym");
  const dlsymFn = dlsymAddr
    ? new NativeFunction(dlsymAddr, "pointer", ["pointer", "pointer"])
    : null;
  const resolved = {};

  function probe(name) {
    const out = {
      global: Module.findExportByName(null, name),
      il2cpp: Module.findExportByName("libil2cpp.so", name),
      unity: Module.findExportByName("libunity.so", name),
      dlsym: null,
    };
    if (dlsymFn) {
      try {
        out.dlsym = dlsymFn(ptr(0), Memory.allocUtf8String(name));
      } catch (e) {
        out.dlsymError = String(e);
      }
    }
    return out;
  }

  for (const name of names) {
    const hit = probe(name);
    const addr = [hit.global, hit.il2cpp, hit.unity, hit.dlsym]
      .find((x) => x && !x.isNull());
    if (addr) resolved[name] = () => addr;
    console.log("[M7B export]", name, hit);
  }
  console.log("[M7B resolved]", Object.keys(resolved).length, "/", names.length);

  if (typeof Il2Cpp === "undefined") {
    console.log("[M7B] Il2Cpp global missing; stop.");
    return;
  }
  if (Il2Cpp.$config) {
    Il2Cpp.$config.exports = Object.assign({}, Il2Cpp.$config.exports || {}, resolved);
    Il2Cpp.$config.unityVersion = "2022.3.21f1";
  }
  Il2Cpp.perform(() => {
    console.log("[M7B] Il2Cpp.perform ready");
    for (const assembly of Il2Cpp.domain.assemblies) {
      if (assembly.name !== "BobMainScript") continue;
      console.log("[M7B] assembly", assembly.name, "classes", assembly.image.classCount);
      for (const className of ["GameCoreCenter", "ControlBase", "PlayerBase", "DrawCircle"]) {
        try {
          const klass = assembly.image.class(className);
          console.log("[M7B] class", klass.fullName);
          for (const field of klass.fields) {
            console.log("[M7B field]", className, field.name, field.type.name,
              "0x" + field.offset.toString(16));
          }
          for (const method of klass.methods) {
            if (["SendDevide", "SendSpit", "FreeTypePress", "FreeTypeClick",
                 "Move", "SendMove", "ForceSendMove", "get_instance",
                 "get_SelfPlayer", "AutoSpiting", "PlayerSpiting",
                 "FreeTypeSpiting"].includes(method.name)) {
              let rva = "n/a";
              try { rva = "0x" + method.relativeVirtualAddress.toString(16); } catch (_) {}
              console.log("[M7B method]", className, method.name,
                "params=" + method.parameterCount,
                "static=" + method.isStatic,
                "return=" + method.returnType.name,
                "rva=" + rva);
            }
          }
        } catch (e) {
          console.log("[M7B class error]", className, String(e));
        }
      }
    }
  });
})();
```

**预期输出与失败判据**：

- **通过（只读枚举成功）**：日志显示 `dlsym` 至少解析 `il2cpp_get_corlib`，`Il2Cpp.perform` 成功，`BobMainScript` 存在，能打印 `GameCoreCenter`、`ControlBase`、`PlayerBase` 的字段列表和 `SendDevide`/`FreeTypePress`/`Move`/`SendMove`/`ForceSendMove` 的 `params/static/return`；不打印玩家名字/UID/坐标值。此时只完成了“可发现性”，不代表方法可安全调用。
- **部分通过**：`Il2Cpp.perform` 成功但找不到 `BobMainScript` 或目标类/方法/字段；记录实际程序集名、类名、重载签名，暂停，不猜测调用。
- **失败（阻断）**：`dlsym` 全部返回空；`Il2Cpp` 未注入；`Il2Cpp.perform` 抛 `couldn't resolve export ...`；桥启动即崩溃；只出现类名但无 API 枚举。记录完整错误（不含敏感信息），不要循环重试/盲挂钩子/写内存；回到“仅字段可定位、函数直调未就绪”的结论。
- **注意**：`Il2Cpp.domain.assemblies`/`klass.fields`/`klass.methods` 在 v0.13/v0.14 API 中为枚举式/数组式接口；若 JSHook 打包版本差异导致属性名不同，以错误日志为准。`dlsym` 的 `RTLD_DEFAULT` 在 Android bionic 为 `(void*)0`（本地 NDK `dlfcn.h` 条件定义），但不同运行环境/ABI 应以实际测试为准，不要把它当可移植常量。

### 7.6 直接调用所需的实例、方法指针与风险

| 需求 | 19.3.3 证据 | 当前 19.7.3 必须验证 |
|---|---|---|
| 对象实例 | `GameCoreCenter.get_instance()` static；`<instance>k__BackingField`；大厅可能 null（PHASE2-NOTES:24） | 训练/对局场景中 instance 非 null；当前类字段名 |
| 自身对象 | `PlayerBase.get_SelfPlayer()` static；`PlayerBase._SelfPlayer` 0x8 | 当前静态字段/属性与返回值 |
| 方法签名 | `SendDevide()` 0 参数；`SendSpit()` 0 参数；`FreeTypePress(bool)` 1 参数；`Move(Vector3)` 1 参数；`ForceSendMove()` 0 参数 | 当前参数个数/类型/重载/static 标记；按声明类查找 |
| 方法指针/runtime invoke | JSHook v0.13 文档支持 `klass.method(...).invoke(...)`；也可考虑 `il2cpp_runtime_invoke`（如果 API 可用） | 先确认 runtime API/方法指针来自运行时，而不是旧 dump RVA；`FreeTypePress`/`SendSpit` 同名类可能重复 |
| 字段链 | `PlayerBase._SelfPlayer`、`ControlBase.Player`、`GameCoreCenter.BallUpdateList/BallDic/PlayerDic` | 当前字段存在/偏移由 `field.offset` 读取；不硬编码旧偏移 |

**第一次直接调用的最小实验（后续设备卡，不在本卡）**：

1. 必须先通过 §7.5 只读枚举，记录目标声明类与精确签名；确认 `GameCoreCenter.instance` 非 null；仅在训练营教学活动页面，前置 HUD/训练门禁与 `stop_all` 可用。
2. 单次、单变量：优先从无参数的 `GameCoreCenter.SendDevide()`（remote vars 明确点名）或 `SendSpit()`（19.3.3 转储存在）中选一个，**只调用一次**；不循环，不在真实对局，不并发输入；不在同一脚本里尝试多个候选方法。
3. 读回/旁证：自身坐标、球数/半径、体重或画面变化；若调用抛出异常/无变化/游戏异常，立即停止并记录，不重试暴力循环。
4. 对 `FreeTypePress(bool)`：只有在明确 bool 语义（按下/抬起）和当前签名后才考虑成对 `true`/`false`，并确保最终释放；在未确认前不调用。
5. 对 `Move(Vector3)`/`ForceSendMove()`：先验证 `GameCoreCenter.get_JostickDir` 与 `_JostickDir` 当前语义，避免与 LD9 锚点字段混淆；不作为首次调用候选。
6. 方法调用可能不可逆（不是字段写入，不能保证状态完全还原）；必须按设备卡的风险门禁、可停止、单次、训练场景执行；若需要强回滚，则停止在“只读探针通过、等待受控调用审批”阶段。

## 8. 风险、限制与下一步

### 8.1 明确结论（验收口径）

- **当前可直接用**：LD9 锚点摇杆字段 `anchor+0x38/+0x3C`（当前 19.7.3 只读定位，M7A 负责当前版本真机写入验证）；19.3.3 有直写真机证据；不是一个已完成的吐球/分身直调方案。
- **需实验的吐球/分身触发候选**：ANYE `neicuntuqiu`（CALL吐球字段写）、`tuqiu`（双连点字段）、`fsjs`/`fenshenjiexian`/`chaojijietuqiu`/`chaojijiefenshen`（限速/阻尼字段），Echo `writetuqiu`（按键触发的冷却清零）；全部没有“写字段即动作”的证据，且当前 pattern 0 命中。按 §6 先做只读+一次正常吐球复验。
- **真正函数直调可行路径与阻塞**：优先 JSHook 1.3.1/FridaMod 17.7.3 内置 `frida-il2cpp-bridge`；先测试隐藏导出的 `dlsym` 解析，成功则手工映射 `Il2Cpp.$config.exports` 并只读枚举 `BobMainScript`；再验证 `GameCoreCenter.instance`/`PlayerBase.get_SelfPlayer` 与 `SendDevide`/`FreeTypePress`/`Move` 的实际签名；当前 19.6.0/19.7.3 尚未完成该实验。静态 dumper 不可行；独立 bridge 0.14.0 在旧版已失败；Orca/libmodmenu 仅有第三方历史证据，不复制。
- **一句话**：**字段直控（当前为摇杆）已具备可定位/旧版真机证据；真正函数直调尚需运行时 IL2CPP 桥和当前版本的对象/方法验证，不能把冷却字段当触发函数。**

### 8.2 主要风险

- 把 `tuqiu`/`neicuntuqiu` 等冷却/计时字段当触发：可能只是改节流，不会产生动作，甚至破坏本局状态；不要用 `-1e9` 等极端值做首轮实验。
- 直接调用错误类/重载/实例：`SendSpit`/`Move` 等在多个类出现；实例可能为 null；错误参数/调用可能导致异常或进程崩溃。
- 旧 RVA/偏移不可移植：19.3.3 dump 的 RVA 重复，19.7.3 的类/字段/方法索引可能随 hotfix 变化；必须从当前运行时 API 读取。
- 隐藏导出/HTProtect 可能 hook `dlsym` 或破坏标准 Frida 桥；不要用高强度 Stalker/盲挂钩子（旧 JSHook 记录曾导致进程退出）。
- 账号/公平性/完整性：即使技术可行，也不在真实对局实验；只使用训练教学/受控测试环境。本卡不实施任何设备动作。

### 8.3 下一步建议

1. **M7A**：完成 LD9 锚点摇杆当前版本可逆脉冲验证；确认字段符号/方向/限幅与回读零。
2. **M7B 后续只读探针**：按 §7.4/§7.5 在手机 JSHook 可逆启用后做导出解析与类/方法枚举；记录 `dlsym` 是否成功、`BobMainScript` 是否可解析、目标方法签名。无意变更模块/不重打包。
3. **训练营吐球 pattern 实验**：按 §6.3 只读+一次正常吐球复验 `leidianneicuntuqiuaoPattern`/wildcard；若找到 pattern，再做单变量小值可逆写入（仅当设备卡授权）。
4. **若探针通过**：再开设备卡做单次 `SendDevide()` 或 `SendSpit()` 训练场调用验证；在此之前不恢复真实对局输入，不使用旧触摸/键鼠宏作为主控制。

## 9. 局限

- 本卡完全离线；没有重新运行任何设备/进程扫描；`ld9_fast_scan_result.json`、`ld9_runtime_strings_result.json` 与手机 JSHook 状态均为 lead 提供。未在当前手机/模拟器执行 `dlsym`、JSHook `Il2Cpp.perform` 或吐球 pattern 复验。
- ANYE/Echo 是未声明兼容许可证的第三方仓库；结论只基于源码行为摘要，未复制其源码/二进制，也未在当前 19.7.3 上编译/执行。
- 19.3.3 转储的字段/方法/RVA 仅作历史线索；当前 19.6.0 APK 与运行态 19.7.3 存在版本差异，所有偏移、字段归属与签名均需运行时重查。
- HTPX/HTProtect 的精确加密/解密算法未在离线阶段证明；静态 metadata 不可读是已证据化事实，不能据此断言运行时永远无法解析（运行时字符串已经显示类/方法名）。
- `libunity.so` 的 `il2cpp_*` 字符串和 `not found` 信息只支持“动态查找”假设，不等同于 `dlsym(RTLD_DEFAULT)` 一定成功；需要 §7.5 实验确认。
