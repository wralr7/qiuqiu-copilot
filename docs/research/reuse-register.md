# 历史会话复用登记

本文件把两个指定会话的成果变成可检索的工程输入。复用前仍需在当前 19.6.0 环境验证版本相关部分。

## 1. 会话 `f85aa594-8c87-4c2b-8106-8a294e794f45` — `D:\dvelop\锁球功能开发`

主要材料：

- `LockBallAndroid/README.md`、`ARCHITECTURE.md`、`ACCEPTANCE_REPORT.md`、`PHASE4_PROGRESS.md`、`TRAINING_TEST.md`
- `LockBallXposed/README.md`、`V2_STATUS.md`
- `LockBallAndroid/native/src/` 与 `LockBallXposed/` 源码（移植时逐文件登记）

### 可采用

| 能力 | 历史证据 | 新项目用途 |
|---|---|---|
| 有边界的内存读取/扫描、写前映射权限校验 | `memory.*`、`pattern.*` 与自建夹具测试 | 可选 `InternalStateProvider`、标定工具 |
| `ComputeLockDirection` 及后续 `sqrt(view)/view_range` 世界坐标比例式 | `lock_engine.hpp`、`V2_STATUS.md` 后段 | 版本验证后的内部摇杆闭环参考 |
| 摇杆限幅、死区、平滑爬升、目标丢失重试、异常归零 | 闭环移动/锁球日志 | 所有控制后端的安全设计 |
| 统一实体 UID、同 UID 多碎片聚合、拖动绑定目标 | 用户确认 UID 永久唯一；Xposed 真机日志 | 可选身份层；视觉模式用外观/用户确认替代 |
| 连点吐球 DOWN→hold→UP→gap、取消防漏 UP | `V2_STATUS.md`、源码 | 吐球/喂球状态机 |
| uinput 与 `/system/bin/input` 注入、生命周期清理 | `LockBallAndroid`、`TRAINING_TEST.md` | 有 root 的备用输入后端；默认仍用 scrcpy |
| 合成夹具、单元测试、真机回归脚本 | `native/tests/`、`lbtest_target.cpp` | 新项目测试设计 |

### 关键实测结论

- 摇杆符号与自身世界坐标变化方向、投影方向曾多次修正；任何公式都要用受控运动复验。
- `view` 与 `view_range` 可用后，比例输出 `(target-self) * sqrt(view) / view_range` 比早期编码坐标还原更一致。
- 同一 UID 的多个球是一个玩家的碎片；自身 UID 必须固定，不能每帧按“离自己最近”猜。
- 松开、滑出、仅触摸取消、切后台、异常和销毁界面都要在同一安全路径归零/抬起。
- 手动接管检测、虚拟游标实时喂球、多碎片集中、投影精度有未完成项；不能标为已解决。
- 旧实体表发现方式在某些进程完全找不到根，必须准备替代定位或视觉回退。
- 历史绝对地址、旧 APK 和旧 profile 绑定 19.3.3/旧环境，禁止当新版本常量。

### 待补验证后再用

- 持久实体表在当前版本的定位方法。
- 18.95 亿展示格式、原生名字替换、跨分身多碎片集中、真手指接管恢复。
- 不同模式/分辩率按钮坐标与旋转映射。

## 2. 会话 `dc70bb96-3ba5-4029-bd39-fd8c704d7e63` — `D:\dvelop\pojia`

材料：`orca-injector/README.md` 及 `evidence/`。

### 可采用

- 登录成功回调后延迟加载菜单，避免加载期卡死。
- 扩大触摸命中热区；配置持久化；滑条默认值一键复位并同步 UI 与运行时。
- 在真实设备上逐项验证开关、配置、截图和回读，不把“已编译”当“已验收”。
- 功能字段语义参考：视野、粘合、名字大小、摇杆容差/回弹/加速、连点间隔、锁球等。

### 不复制

- 修改后的第三方 `libmodmenu.so`、补丁后的 APK、remote vars、授权绕过和任何第三方二进制。
- 对旧修改版客户端实测的参数不代表官方 19.6.0 行为。

## 3. 其他历史材料

- `D:\mygam\balls\balls_esp_native`：只验证合成 BFEED1 渲染/过滤，真实游戏数据未接入；不把演示数据当真实状态。

## 4. 开源清洁规则

任何从历史会话复制或改写的源文件都必须在本表新增一行，写明源路径、原会话、是否原创、修改点；第三方代码没有明确许可时不复制源码。

