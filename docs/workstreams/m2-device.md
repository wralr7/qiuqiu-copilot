# M2A Device Workstream Report

## 阶段

M2A — E0 只读客户端盘点与非对局设备连接/多指探针。

**结果：部分完成并阻塞 E0 基线签收。** 设备连接探针、可复用后端和测试已完成；E0 因设备已存在第三方注入层（`洛刃` / LSPosed 模块）而无法作为干净 19.6.0 基线签收。详见 [e0-client-19.6.md](../research/e0-client-19.6.md)。

## 设备与环境（已匿名化）

- 设备：Android 手机，型号/ADB 序列号匿名；Android 15 / API 35；竖屏 1220×2712，density 480。
- 游戏：`com.ztgame.bob` 19.6.0（versionCode 1960）。
- 独占边界：只在 `D:\QiuQiuCopilot-wt-device` 的 `feat/m2-device` 分支工作；未修改主工作区；未在匹配/对局中发送输入；未使用 root/Frida/LSPosed 模块；未改装客户端。
- 环境异常：游戏内出现第三方“洛刃”悬浮修改菜单；系统前台曾显示 `org.lsposed.manager` 及 `核心破解 N`、`洛刃`、`锁球 LockBall`、`Deer God`、`HookVip` 模块。发现后立即 `HOME` + `force-stop com.ztgame.bob`，后续全部在 Android 设置页验证。

## scrcpy 安装与来源

- 版本：官方 **scrcpy 3.3.4**（`scrcpy 3.3.4 <https://github.com/Genymobile/scrcpy>`）。
- 来源：<https://github.com/Genymobile/scrcpy/releases/tag/v3.3.4>，资产 `scrcpy-win64-v3.3.4.zip`。
- 校验：官方 `SHA256SUMS.txt` 中 `scrcpy-win64-v3.3.4.zip` 的 SHA-256 为
  `d8a155b7c180b7ca4cdadd40712b8750b63f3aab48cb5b8a2a39ac2d0d4c5d38`，本机计算值与官方一致。
- 安装位置（ignored，不入库）：`ops/local/tools/scrcpy-3.3.4/scrcpy-win64-v3.3.4/`。
- 协议参考：对照官方 `v3.3.4` 的 `ControlMessageReader.java`、`Controller.java`、`DesktopConnection.java`、`Streamer.java`、`Options.java` 实现 wire 编码；未复制第三方二进制或补丁。
- 依赖文件：`requirements-device.txt`（运行代码仅用 Python 标准库；测试需 `pytest`、`PyYAML`）。

## 代码与探针

- `src/qiuqiu/device/contracts.py`：错误类型、前台状态安全门、帧统计/触摸摘要契约。
- `src/qiuqiu/device/adb.py`：ADB 设备发现/选择、前台解析、尺寸/包版本、二进制安全 `screencap`、reverse/push、进程清理。
- `src/qiuqiu/device/scrcpy_protocol.py`：scrcpy 3.3.4 `TYPE_INJECT_TOUCH_EVENT` 编码、多指状态机、逆序全量 UP、失败保留与清理报错。
- `src/qiuqiu/device/scrcpy.py`：官方 server 会话、reverse 隧道、视频头/包解析、10 秒窗口帧率统计、会话/进程清理。
- `tools/device_probe/run_probe.py`：`info` / `frames` / `touch` 可复现 CLI；默认只允许 `com.android.settings` 前台，显式拒绝 `com.ztgame.bob`，在第二指抬起后再次校验前台。
- `tests/device/`：30 项测试，覆盖 ADB 解析、前台安全门、32 字节触摸消息布局、超出边界拒绝、最多 10 指、异常自动 UP、清理失败上报、帧头/包解析、10 秒 30fps 通过、低帧率失败、断流、截止超时边界、server 参数。

## 验证命令与实测结果

所有真机探针均在 Android 设置页执行；`D:\mygam\LDPlayer9\adb.exe` 仅由本 M2A 会话使用。

### 1. 单元/夹具测试

```powershell
.\.venv\Scripts\python.exe -m pytest tests\device -q
```

结果：`30 passed`。

### 2. 只读信息探针

```powershell
.\.venv\Scripts\python.exe tools\device_probe\run_probe.py --adb D:\mygam\LDPlayer9\adb.exe info
```

结果：Android 15 / SDK 35，1220×2712，`com.ztgame.bob` 19.6.0 (1960)，前台为 `com.android.settings`。

### 3. 连续帧捕获（10 秒）

#### 3.1 静态设置页：未通过（保留为失败模式）

```powershell
.\.venv\Scripts\python.exe tools\device_probe\run_probe.py --adb D:\mygam\LDPlayer9\adb.exe frames `
  --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --version 3.3.4 --seconds 10 --min-fps 15 `
  --artifacts artifacts\probe\static --capture-out artifacts\probe\static\video.h264
```

实测：H.264 1224×2712，**44 帧 / 10.049 s = 4.38 FPS**，PTS 口径 6.54 FPS，最大帧间隔 1.499 s，`passed=false`。原因是 Android 屏幕内容静止时按需编码器不会持续产帧；因此静态页不能作为“连续 30fps 屏幕流”基准。

#### 3.2 设置页 + 指针位置浮层 + 安全单指摆动：通过

```powershell
.\.venv\Scripts\python.exe tools\device_probe\run_probe.py --adb D:\mygam\LDPlayer9\adb.exe frames `
  --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --version 3.3.4 --seconds 10 --min-fps 15 --animate `
  --artifacts artifacts\probe --capture-out artifacts\probe\video_animated.h264
```

实测：H.264 1224×2712，**296 帧 / 10.035 s = 29.50 FPS**，PTS 口径 29.84 FPS，config 包 1、关键帧 1，最大墙钟帧间隔 **0.073 s**，`passed=true`。

同一份流用 `ffprobe -count_frames` 独立解码得到 **296 帧**。

控制侧：10 秒内 489 次 MOVE，host `sendall` 耗时中位数 **0.0805 ms**、P95 **0.232 ms**，结束时活动触点 `[]`。

### 4. 多指 DOWN/MOVE/UP（设置页标题上方非交互空白带）

```powershell
.\.venv\Scripts\python.exe tools\device_probe\run_probe.py --adb D:\mygam\LDPlayer9\adb.exe touch `
  --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --version 3.3.4 --artifacts artifacts\probe
```

序列：P11 DOWN (195,284) → P11 MOVE (305,271) → P22 DOWN (976,284) → P11 MOVE (329,244)（P22 保持）→ P22 UP → P11 MOVE → P11 UP。

本地 ignored 截图 `artifacts/probe/touch_two_pointers.png` 显示 **`P: 2 / 2`，X:305.0 Y:271.0**，同时右侧保留第二触点标记；`touch_two_pointers_moved.png` 显示 **`P: 2 / 2`，X:329.0 Y:244.0** 且第二触点仍保持原位；`touch_released.png` 显示 **`P: 0 / 2`**。

实测：7 条控制消息，host `sendall` 耗时中位数 **0.0674 ms**、P95 **0.186 ms**、最大 **0.209 ms**；完整序列 3.955 s；结束后活动触点 `[]`；第二指抬起后前台仍为 `com.android.settings/com.android.settings.MiuiSettings`。

> 延迟口径说明：上述为 host `sendall` 写入耗时，不是触摸到屏幕像素变化的端到端延迟（未做高速摄像标定）。

### 5. 清理复核

- `pointer_location=0`、`show_touches=0`（探针前后读取并恢复）。
- `pidof com.ztgame.bob` 为空；游戏已 `force-stop`。
- 设备侧无 `com.genymobile.scrcpy.Server` 进程；`adb reverse --list` 为空。
- 未启动 scrcpy GUI/窗口，不存在 Playwright 或自建浏览器依赖。

## 未解决/风险

1. **E0 无法签收**：当前设备存在第三方修改菜单与 LSPosed 模块；不能把游戏内观察当作官方 19.6.0 规则，也不能在此环境进入 E1+。
2. **模式标签缺口**：`巨星大逃杀` / `巨行星逃杀` / `巨行星模式` / `团战巨行星` 均未在本次安全快照出现；关系仍 `unknown`。
3. **静态页编码特性**：静态设置页只有 4.38 FPS；10 秒 ≥15 FPS 的通过结果来自带指针浮层动画的非游戏页，不能外推到静止页面。
4. **连续会话初始化抖动**：先跑静态 10 秒后立刻启动动画会话时曾跌至 7.46 FPS；间隔约 2 秒独立重试恢复 29.50 FPS。建议会话间留 settle 时间并逐次判断 `passed`。
5. **坐标命中风险**：一次尝试中第二触点落在列表项，打开了设置页之外的第三方应用；已改为标题上方非交互空白带，并在步骤中强制重新校验前台。探针不会把任何非白名单前台当作成功。
6. **游戏可能无输入自动回到加载页**：一次后台期间 `com.ztgame.bob` 自行出现于加载页；安全门拒绝了探针，随后 `HOME` + `force-stop` 恢复设置页。设备启动行为不可靠，执行前必须实时检查前台。
7. **指针残留兜底**：scrcpy-server 退出本身不会替客户端发送 UP；由 `ScrcpyTouchController` 的 `finally/close` 逆序释放全部活动触点，失败会抛 `CleanupError`。若控制 socket 已断，仅能依赖窗口切换/进程清理兜底，仍需在真机验收时继续观察。

## 下一步

1. 监工/负责人安排干净基线设备（移除第三方注入/LSPosed 加载或更换未修改设备）后，重做 E0 并补齐四类模式标签、规则页、官方操作设置。
2. 在本分支代码基础上评审是否并入主线；合并前不要修改共享 `STATE.md`，由 lead 统一整合。
3. 只有干净 19.6.0 E0 签收后，才考虑 M3 训练场标定；当前不得进入任何游戏匹配或对局输入。

## commit

本地提交在 `feat/m2-device` 分支；具体 commit SHA 见 `ops/local/worker-report.md`（ignored）。
