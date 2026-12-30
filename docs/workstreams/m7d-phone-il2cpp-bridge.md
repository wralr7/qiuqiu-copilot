# M7D — 手机端 IL2CPP 运行时桥只读探测（JSHook 1.3.1 + FridaMod 17.7.3）

## 1. 结果摘要

- 环境：实体测试手机（Android 15，横屏 2712×1220）；基础 APK 19.6.0(1960)，运行态 19.7.3(83001217)。运行态 `Il2Cpp.unityVersion` 报告 **2022.3.62f3**（APK 资源内为 2022.3.21f1，以运行时为准）。
- 注入工具：JSHook 1.3.1 + FridaMod 17.7.3（QJS 运行时），临时启用；root 由 KernelSU（LKM）提供，仅授予 JSHook 超级用户。其他 8 个历史 hook/inject 包保持 disabled-user，未卸载、未改系统服务。
- 旧脚本 `tianshu-offline.js` 在启动探针前已从 hooklist 取消（旧脚本会改时间/合球动画）；本轮 hooklist 只启用只读探针或 no-op 脚本。**未调用任何游戏方法、未写任何游戏字段。**
- 结论：运行时 `libil2cpp.so` 导出可由 Frida 解析，延迟到游戏初始化后 `Il2Cpp.perform` 可用；已确认 `GameCoreCenter`/`PlayerBase` 的关键字段与方法签名。但**注入后约 30 秒游戏进程以 exit(0) 退出**，根因未明，直接控球调用尚未验证。

## 2. 运行时导出解析（只读）

- `dlsym(RTLD_DEFAULT, name)` 返回 0；`Module.findExportByName("libil2cpp.so", name)` 解析 **42/44** 个 `il2cpp_*` 测试符号（静态 ELF 无常规导出表不代表运行时不可用）。
- 缺失两项：`il2cpp_class_is_value_type`、`il2cpp_method_is_static`（bridge 其余路径仍可用）。
- 立即在脚本加载时调用 `Il2Cpp.perform`（游戏启动早期）会导致游戏卡在 `PolicyActivity` 黑屏（系统记录 APP_SCOUT_HANG），且 `console.log.apply(console, arguments)` 在 QJS 下无输出；改为单字符串 `console.log(String(s))` 并在 20s 后执行 `Il2Cpp.perform`，枚举成功。

## 3. 运行态枚举结果（19.6.0 / 19.7.3）

- 程序集数 73，找到 `BobMainScript`。
- `GameCoreCenter`：**624 fields / 884 methods**。
- 关键实例字段（与旧 19.3.3 dump 布局高度一致）：
  - `SelfScore` 0x38（System.Double）、`SelfPlayerResultData` 0x50、`BallDic` 0x70、`BallUpdateList` 0x78
  - `SelfPlayerID` 0x180、`SelfRank` 0x210、`_JostickDir` 0x408（UnityEngine.Vector3）
  - `lastSendSplitTime` 0x464、`lastSendDivideTime` 0x468、`lastSendSpiting` 0x470、`lastSendSpitingMin` 0x48c、`lastSendDevideMin` 0x510、`_skillFeedPress` 0x490
- 关键方法（运行时签名）：
  - `static GameCoreCenter get_instance()` params=0，rva 0x20b8ae4
  - `get_JostickDir()` → UnityEngine.Vector3，rva 0x20add88
  - `set_JostickDir(Vector3)` / `Move(Vector3)` params=1 → void，rva 0x20dfa94
  - `SendMove()`、`ForceSendMove()`、`SendDevide()`、`SendSpit()`、`AutoSpiting()`、`PlayerSpiting()`、`FreeTypeSpiting()` params=0 → void，rva 共享 0x20dcbc4
  - `FreeTypePress(bool)`、`FreeTypeClick(bool)`、`set_skillFeedPress(bool)` params=1 → void，rva 共享 0x20e3938
  - `SetFreeTypeFlag(int)` params=1 → void，rva 0x20dcdc4
- 注意：大量方法共享相同 RVA（疑似共享 stub/method pointer），**不能把 RVA 当独立函数地址硬跳**；应通过 bridge 的 `klass.method(...).invoke(instance)` 调用。
- `PlayerBase`：`_SelfPlayer` 静态字段 off 0x8、`get_SelfPlayer()` 存在；`pos` 0x218、`_pos` 0x1b0、`BallList` 0xb8。
- 旧 19.3.3 完整 dump 仅作语义对比，版本相关，不作当前地址依据。

## 4. 异常：注入后约 30 秒进程 exit(0)

- bridge 枚举探针：15:56:22.532 打印 `probe done`；**15:56:28.092** `ActivityManager` 记录 `Process com.ztgame.bob ... has died`（clean exit，无 fatal signal/ANR）。此前屏幕出现弹窗“支持绿色球球 重建球宝家园 请前往下载球球大作战官方客户端”+“确定”。
- no-op 对照脚本（仅两行 `console.log` + 2s timer）：15:58:09 启动，18s 时正常大厅，**15:58:41** 同样 exit(0)（约 32 秒）；随后 JSHook ViewActivity 到前台。
- 说明：**不是 bridge 枚举或方法调用导致退出**；JSHook/FridaMod 注入本身（或注入触发的检测/自动退出流程）在约 30 秒窗口后结束游戏。根因待查。
- 尚未验证：无 hook 时游戏是否稳定 >40s（阴性对照）；先进入训练营再注入并窗口内单次调用；长期稳定注入方案（自有 LSPosed 模块或其他方式）。
- 后续对照（见 §7）已确认：无注入稳定 ≥60s；**运行中游戏被注入后可存活 >95s 并继续前台运行**（直到主动结束 daemon 才被杀）。因此 ~30s 退出只发生在启动期注入/启动期脚本路径。

## 5. 安全与隐私

- 手机端测试仅使用小号；全开测试账号仍在模拟器，不换号。凭据/昵称/UID/设备序列号不入库、不入日志；原始截图与探针脚本只在 ignored `ops/local/research/`。
- 探针/ no-op 脚本均只读或空操作；旧 `tianshu-offline.js` 已取消。KernelSU 仅 JSHook 授权开关被打开。
- 手机当前：JSHook 已激活（Hook 服务运行中），hooklist 最后指向 `m7b_noop.js`；游戏主进程已退出。

## 6. 下一步

1. 关闭 JSHook hook 服务或清空 hooklist，启动游戏 >40s 作无注入阴性对照（确认不注入时稳定，之前无 JSHook 时 M6F 曾稳定运行）。
2. 若确认是注入触发：先无 hook 启动并进入训练营活动教学，再对已运行游戏触发 JSHook 注入，在约 30s 窗口内用已初始化的 IL2CPP bridge 快速只读确认 `GameCoreCenter.get_instance()` 非 null，然后做**一次**受控 `SendSpit()` 或 `SendDevide()` 调用，截图/日志验证动作与副作用。
3. 若窗口内调用有效但无法长期存活：记录为限时窗口能力；研究自有 LSPosed 模块（旧 LockBallXposed 为自有工程，可重新启用/改版）或其他长期方案，不复制第三方闭源。
4. 与模拟器 M7C 直摇杆（`anchor+0x3C/+0x40`）互补：模拟器走宿主内存直写；手机走运行时 bridge 直调；两侧均先训练营，失败只在教学内重试。

## 7. 运行中注入与 `il2cpp_runtime_invoke` 实验（16:04–16:26）

### 7.1 对照与注入生命周期

- **无注入阴性对照（16:04:0x）**：JSHook 该游戏开关 OFF、hooklist ishook=false；启动游戏后主进程 25016 在 20s/45s/60s 均存活且前台为游戏，logcat 无 `jshook_frida`，无弹窗 → 游戏本身稳定。
- **运行中注入（16:07:44）**：游戏已在“吐孢子分身教学”活动步骤 1 运行约 3 分钟；打开 JSHook 该游戏“启用 Hook 服务”后 daemon 立刻 ptrace 25016 并注入（`开始hook应用` toast）。脚本报错但游戏继续存活到 16:11:19（注入后约 3.5 分钟），期间切回前台 15s 仍存活 → **运行中注入不触发 30s 退出**。
- **启动期注入（15:54/15:56/15:58 对照）**：无论 bridge 探针还是两行 no-op 脚本，游戏均在约 30–32s 后 cleanly exit(0)（no-op 时 18s 仍在大厅、32s 退出）。这是启动期注入路径的问题（检测/自动退出流程或 JSHook 启动注入副作用），不是枚举本身。
- **杀 JSHook root daemon = 杀被注入游戏**：16:11:20 `su -c kill 22531` 后 Zygote 记录 `Process 25016 exited due to signal 9 (Killed)`；daemon 结束会连带 SIGKILL 其已注入进程。不能靠杀 daemon 热重载脚本；每次换脚本需完整重启游戏并重新激活。
- **JSHook UI/配置坑**：
  - App 内存缓存 hooklist：重启后的 App 可能把内存中的旧 `jslist` 写回 `/sdcard/Android/data/me.jsonet.jshook/data/hooklist`，覆盖 root 写入。**可靠做法**：把自研探针内容写进 App 当前选中的脚本文件槽位（本项目用 `jsdata/m7b_il2cpp_probe.js` 槽位，原 M7B 探针另存 ignored research），无论 App 写回什么名字都执行自研代码。
  - “启用 Hook 服务”开关 ON 时：若 daemon 活着且游戏在运行，开/关可触发对运行中游戏的立即注入（16:07、16:13）；新开 JSHook 进程/激活 daemon 时若配置 ON 也会自动 hook 运行中游戏（16:18:53、16:25:02）。若目标进程已被 hook，“开始注入”会 `skip duplicate: pid=... already hooked`。
  - 激活后会出现“激活成功”日志弹窗（确定按钮约 `(2096,1031)`，横屏）；未关掉时点击会落在弹窗背后并把其它开关（如“冻结应用”）误开——需先关弹窗再操作，本机曾误开“冻结应用”并已关回。
  - 前台/激活步骤需要等 UI 稳定再点；`am start -n me.jsonet.jshook/.activity.ViewActivity` 非导出（SecurityException），`SplashActivity` 可用。
  - 主线程调度 `Il2Cpp.perform(block, "main")` 依赖 Unity 主循环（SynchronizationContext.Post）：游戏在后台时回调会排队，切回前台后才执行。必须注入后尽快把游戏切回前台。

### 7.2 Bridge API 实测

- `Il2Cpp.domain.assemblies` 正常：73 assemblies，`BobMainScript`，`GameCoreCenter` 624 fields（40 static）。
- **静态单例字段**：`GameCoreCenter.<instance>k__BackingField`（static，type `GameCoreCenter`，offset 0x0）。用 bridge `klass.field(...).value`（底层 `il2cpp_field_static_get_value`）可直接读出非空实例（如 `0x783612e000`、`0x78578a3000`、`0x7843518000`），无需调用 `get_instance()`。`SelfScore`=0、`_JostickDir`=(0,0,0)、`lastSendSpiting`/`lastSendSpitingMin`/`lastSendSplitTime`/`lastSendDivideTime`/`lastSendDevideMin` 均 0、`_skillFeedPress`=false（步骤 1 静态基线）。
- **bridge 的 `method().invoke()` 不可靠**：`k.method("get_instance").invoke()` 抛 `Error: access violation accessing 0x58`。观察运行时方法 RVA 按签名分组：所有 `void()` 方法共享 `0x20dcbc4`、所有 `void(bool)` 共享 `0x20e3938`、所有 `void(Vector3)` 共享 `0x20dfa94`（`get_instance`/`get_JostickDir`/`SetFreeTypeFlag` 等有各自唯一值）→ bridge 的 `virtualAddress` 实际取到按签名共享的 invoker/stub 指针，不是真实方法体地址，直接当函数跳会崩。
- **`il2cpp_runtime_invoke` 可用**：运行时导出存在（`Process.findModuleByName("libil2cpp.so").findExportByName("il2cpp_runtime_invoke")`，如 `0x79eb136be4`）；Frida 17 无 `Module.findExportByName`（TypeError）。
  - 签名按 `pointer(pointer method, pointer obj, pointer params, pointer excSlot)` 调用；`method` 用 bridge `k.method(name).handle`（MethodInfo*），`obj` 为静态 NULL 或实例指针，`params` 为 NULL（无参）或参数指针数组。
  - **`runtime_invoke(get_instance)` 返回 `0x78578a3000`、`exc=0x0`，与静态 `<instance>k__BackingField` 指针完全相同** → runtime_invoke 通道与静态单例互相验证。
  - `SendSpit()` 单次（16:21:51.94，步骤 1）：`ret=0x0 exc=0x0`；前后 `SelfScore`=0、`_JostickDir`=(0,0,0)。12s 后截图教学仍步骤 1（0/3，01:24），无可见孢子/无步骤推进。
  - `Move(Vector3(0.5,0,0))`（16:25:13.12，步骤 1，参数用 16 字节 buffer 写 float x/y/z + `params[0]=buffer`）：`ret=0x0 exc=0x0`；2.5s 后 `Move(0,0,0)` 也 `ret=0x0 exc=0x0`；过程截图（s2@02:16、s4@02:12）教学仍步骤 1、0/3、球位置未变；`_JostickDir` 读回变成 `(0,0,9.18e-41)`→停后 `(1.4e-45,0,0)` 的诡异小值（可能是传参/字段读取偏差，或方法仅写了未消费字段）。
  - `SendSpit()` 连续 5 次（16:25:17.137–18.016，间隔约 220ms）：5 次均 `ret=0x0 exc=0x0`；之后 `lastSendSpiting` 等所有冷却字段仍 0、`_skillFeedPress=false`、`SelfScore=0`；画面无孢子、教学仍步骤 1（0/3）。

### 7.3 结论与下一步（诚实边界）

- **已证明**：运行中注入可行且不触发 30s 退出；静态单例字段可读；`il2cpp_runtime_invoke` 是正确调用通道（get_instance 返回注册单例、无异常）。
- **未证明**：`SendSpit()`/`Move(Vector3)` 经 `runtime_invoke` 返回无 C# 异常但**没有可观测效果**（无孢子/无位移/冷却字段不变/步骤不推进）。最可能原因：这些动作方法在 19.6.0 运行时 `methodPointer` 被保护壳按签名共享为空 stub（dump 里旧 19.3.3 同样按签名共享 RVA：`SendSpit/SendDevide/SendMove/AutoSpiting/...` 全是 `0x017b4d70`），真实实现经其它派发路径；也可能需要先满足教程状态/输入状态（步骤 1 只要求移动，尚未到吐孢子步骤）或参数/字段布局不对。
- 下一步建议：
  1) 用 `il2cpp_runtime_invoke` 调 `SendDevide()`/`FreeTypePress(true)`/`FreeTypeClick(true)` 等，优先选择唯一 RVA 的方法或带明确后续字段变化的方法，并在调用后读更多字段（如 `BallUpdateList`/`BallDic` 计数、`lastSend*`、`_skillFeedPress`）；同时在步骤 2/3（吐孢子/分身教学步骤）试 `SendSpit()`，排除步骤门控。
  2) 若要直写移动：按 M7C 思路用 bridge 字段读定位电话端真实摇杆 float 对（`_JostickDir` 或其副本/输入层）做差分标定，而非依赖 `Move(Vector3)` 传参。
  3) 若动作方法确为 stub：走向真实调用点 hook（找 `SelfPlayerEvent`/按钮回调/协议发送处 Interceptor.attach 记录或触发），或评估自有 LSPosed 模块；同时保持“视觉只做安全门、失败自动再玩一次、只训练营”的约束。

## 8. 后续突破（16:30–16:32）：字段 setter 直调成功，内部移动/分身/吐孢子全部获证

- 更正 §7.3：bridge 的 ValueType 读取不可靠（`_JostickDir` 曾读出 9.18e-41 等垃圾值）；改用原始内存 `instance.handle+offset` 读 float32 后，字段读写均准确。`il2cpp_runtime_invoke` 对共享 RVA 的方法同样有效。
- **v6（大厅，16:30:30.5–33.1，pid 31321）**：
  - raw t0：`J=(0,0,0)`，`splitT/divideT/spitT/spitMin/devideMin=0`，`feedPressB=0`。
  - `runtime_invoke(set_skillFeedPress(true))` → 300ms 后 raw `feedPressB=1`；`set_skillFeedPress(false)` → 0。证明 `void(bool)` 共享 RVA 方法真实执行。
  - `runtime_invoke(set_JostickDir(0.5,0,0))` → raw `J=(0.5,0,0)`；`set_JostickDir(0,0,0)` → `(0,0,0)`。证明 Vector3 参数（`params[0]` 指向 12 字节 float buffer）传递正确且真实写字段。
  - `SendDevide()` 在大厅 `ret=0 exc=0`，冷却字段未变（不在对局内，无效果合理）。
- **v7（吐孢子分身教学步骤 1，16:32:22.147–29.959，pid 2854，激活后 daemon 7893 注入运行中游戏；hooklist ishook=true，槽位内容=probe7）**：
  - `set_JostickDir(0.5,0,0)`：t1(700ms)、t2(1500ms) raw `J=(0.5,0,0)`；2.3s 后 `set_JostickDir(0,0,0)` → t3 `J=(0,0,0)`。
  - 截图 w2@02:45（setJ 保持中）教学已从步骤 1 切到步骤 2 文案“向对方连续点击吐孢子按钮，吐出孢子诱惑对方” → **直设 `_JostickDir` 推动球并推进教学步骤 1→2**（与模拟器 M7C 一致）。
  - `SendDevide()` 一次（+3.2s，`ret=0 exc=0`）→ 截图 w3@02:41 **出现两个“哈哈不说谎”玩家球并排**（旁边为粉色队友）→ **分身成功**；`splitT/divideT/devideMin` 仍 0（该组冷却字段未随本次分身更新，原因未知）；w4@02:40 又见单球（两球可能已自动合并，时间未量化）。
  - `set_skillFeedPress(true)`（+5.3s）→ t6(300ms) **`lastSendSpiting` 0→40.8077698**、`feedPressB=1`；t7(1.9s) **`spitT=42.4326134`**、`_JostickDir=(-1,0.0001765,0)`（游戏自身吐孢子逻辑在跑并改写方向）；截图 w4@02:40 右下吐孢子按钮高亮发光。`set_skillFeedPress(false)`（+7.5s）→ t8 `feedPressB=0`、`spitT=42.6824379`、`J=(-1,0.0001765,0)`（未手动归零）。
  - 结论：**手机端已可用内部字段/方法直接驱动三种核心动作**：`set_JostickDir(Vector3)` 移动、`SendDevide()` 分身、`set_skillFeedPress(bool)` 保持吐孢子（游戏自动循环）。全部经静态单例 + `il2cpp_runtime_invoke`，无需视觉/触摸主控；视觉仅作安全门。
- 下一步：用 `set_skillFeedPress(true)` 保持 + `SendDevide()` 组合完成“吐孢子分身”3/3（步骤 3 连续分身/合球的方向角度需标定），每次失败定量归因并自动“再玩一次”；之后补三角/旋转与花式教学。
- 手机当前状态：游戏 pid 2854 在“吐孢子分身”教学步骤 2、daemon 7893 活跃、hooklist ishook=true（槽位 `m7b_il2cpp_probe.js` 内容=probe7）、KernelSU root 活跃；未进真实对局。

## 9. v8：整轮尝试与教学反馈（16:34:45–53，pid 5255，daemon 9589）

- **教程字段发现**：`GameCoreCenter` 字段名含 teach/tutorial/guide/step/mission 的共 6 个：`CurTeachInfo`、`curGuideInfo`、`curTutorialSingleStepNotifyInfo`、`RestartTutorial`、`curTeachResult`、`curGuideResult` → 下轮读取其类型/值可程序化获知当前步骤与计数（闭环反馈）。
- 实测（流程）：t0 `setJ(0.5,0,0)` 保持 1.5s → 0；此时教学已进入**步骤 2**（x2@02:40 显示“向对方连续点击吐孢子按钮，吐出孢子诱惑对方”，红色虚线箭头指向队友，0/3）。t≈1.8s `setFeed(true)` 1.4s → false：t2 `spitT=43.1394`、`feedPressB=1`，false 后 `feedPressB=0`、`spitT` 保持 43.1394。t≈3.6s `SendDevide()` 一次（`ret=0 exc=0`）：x3（6s）出现**两个“哈哈不说谎”玩家球并排 + 教学警告“注意分身的时机!”**，计数仍 0/3；x5（10s）恢复步骤 2 提示（吐孢子按钮高亮），0/3。`splitT/divideT/devideMin` 仍 0；t6（+4s）`_JostickDir=(-9.262,0.0100,0)`（游戏自身改写的异常大值，原因未明）。
- 结论：v8 的移动→吐孢子→分身顺序可执行，但吐孢子仅保持 1.4s 后立即分身被教学判定“时机不对”（计数 0/3）。下一步：读 `CurTeachInfo/curGuideInfo/curTutorialSingleStepNotifyInfo` 等字段拿到步骤/计数反馈，再扫描 feed 保持时长/连续喂次数与 `SendDevide()` 触发时机（可能需等提示从“步骤2吐孢子”切到“按分身按钮”再分）；同时留意 `_JostickDir` 被游戏设为 -9.26 的现象并避免残留（必要时显式 setJ(0,0,0)）。

## 10. v9：教程字段元数据与“3 次快速脉冲”配方尝试（16:36:54–16:37:00，pid 6689，daemon 11195）

- 教程字段元数据（`GameCoreCenter` 实例字段）：
  - `CurTeachInfo` @0xab8，类型 `usercmd.RetTeachSkillStep`，对局中非空；指针随进度变化：0x784fba1a50 → 0x784f4db870 → 0x784f504f90 → 0x784f526150。
  - `curGuideInfo` @0xac0 `usercmd.RetGuideTeamEvent`（null）、`curTutorialSingleStepNotifyInfo` @0xac8 `usercmd.RetTutorialSingleStepNotify`（null）、`RestartTutorial` @0xad0 `System.Boolean`（false）、`curTeachResult` @0xae0 `usercmd.RetEndTeachRoom`（null）、`curGuideResult` @0xae8 同类型（null）。
  - bridge 的 `String(Il2Cpp.Object)` 只给出类型名；下轮需枚举 `usercmd.RetTeachSkillStep` 的字段（步骤/次数/进度）并读取原始值。
- 配方尝试（教学步骤 1 进入）：`setJ(0.5,0,0)` 1.2s → 0；随后 3 次 feed 脉冲（各 100ms on，间隔 180ms：16:36:56.326–56.416、56.600–56.697、56.877–56.973）；t2 `spitT=37.8803`（此后 t3/t4/t5 读数不变 → 3 次快速脉冲只产生了 1 次有效吐孢子，吐孢子存在冷却/门控）；等 0.85s 后 `SendDevide()`（16:36:58.032，exc=0）；t4/t5 截图 y4/y5 仍为单球、步骤 2 提示、0/3（分身未触发/不满足条件）；`splitT/divideT/devideMin` 仍 0。
- 结论：100ms 脉冲/180ms 间隔太密，只记 1 次吐孢子；需按吐孢子冷却（观察约 0.5–1s 或更长）拉开脉冲间隔或保持喂直到满足数量；先枚举 `RetTeachSkillStep` 字段获得步骤/所需次数，再据此条件触发 `SendDevide()`，避免再凭猜测时机。
