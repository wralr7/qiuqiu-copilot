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

## 5. 安全与隐私

- 手机端测试仅使用小号；全开测试账号仍在模拟器，不换号。凭据/昵称/UID/设备序列号不入库、不入日志；原始截图与探针脚本只在 ignored `ops/local/research/`。
- 探针/ no-op 脚本均只读或空操作；旧 `tianshu-offline.js` 已取消。KernelSU 仅 JSHook 授权开关被打开。
- 手机当前：JSHook 已激活（Hook 服务运行中），hooklist 最后指向 `m7b_noop.js`；游戏主进程已退出。

## 6. 下一步

1. 关闭 JSHook hook 服务或清空 hooklist，启动游戏 >40s 作无注入阴性对照（确认不注入时稳定，之前无 JSHook 时 M6F 曾稳定运行）。
2. 若确认是注入触发：先无 hook 启动并进入训练营活动教学，再对已运行游戏触发 JSHook 注入，在约 30s 窗口内用已初始化的 IL2CPP bridge 快速只读确认 `GameCoreCenter.get_instance()` 非 null，然后做**一次**受控 `SendSpit()` 或 `SendDevide()` 调用，截图/日志验证动作与副作用。
3. 若窗口内调用有效但无法长期存活：记录为限时窗口能力；研究自有 LSPosed 模块（旧 LockBallXposed 为自有工程，可重新启用/改版）或其他长期方案，不复制第三方闭源。
4. 与模拟器 M7C 直摇杆（`anchor+0x3C/+0x40`）互补：模拟器走宿主内存直写；手机走运行时 bridge 直调；两侧均先训练营，失败只在教学内重试。
