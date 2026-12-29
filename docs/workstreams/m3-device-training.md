# M3A Device Training-Camp Calibration

## 范围与环境

- 日期：2026-12-30；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`。
- 独占设备：`QiuQiuCleanE0`（LDPlayer 9.1.40，Android 9 / API 28，1920×1080 横屏，density 480，root 关闭，无 LSPosed/第三方模块）；ADB `emulator-5556`。
- 客户端：base APK `com.ztgame.bob` 19.6.0 (1960)，强制热更后的运行态 `19.7.3(83001217)`（与 lead 版本模型一致）。
- 范围：仅在大厅/菜单/技战室进入 `吐孢子分身` 教学场景；未开始匹配、未进入真实对局；未操作手机或手机上的 LSPosed/第三方模块。
- 探针结束已关闭模拟器：`ldconsole.exe quit --name QiuQiuCleanE0` 后 `runninglist` 为空，`adb devices -l` 仅剩手机。

## 进入路径与可操作场景

1. 大厅右上模式切换 → `训练营`。
2. `自建房间` 卡片显示 `达到黄金II段位开启`，当前游客青铜，点击无响应（锁定）。
3. `技战室` → 左侧技巧列表：
   - `基础技巧`：`中吐集球`、`吐孢子分身`、`交叉吐集球`，均标记 `已通过`、无锁；
   - `合作技巧`：`直线四分中合`、`四方四分中合`（未通过，可用）、`八分中合`/`三角侧合`/`旋转合球`（带锁）；
   - `花式技巧`：`侧胀`、`母体`、`弹射`、`双刷`（带锁）。
4. 选中 `吐孢子分身`，详情文案：`连续吐孢子后点击分身，让分身瞬间增大，可用于快速移动或吞噬对手`；点击 `开始训练`。
5. 首次进入播放约 1 分 10 秒教学视频；结束后进入可交互 `吐孢子分身教学`。点击 `再玩一次` 或退出后重新 `开始训练` 可直接进入交互场景（约 3 分钟倒计时）。

训练场景目标原文：`完成吐孢子分身3次:0/3`。教学步骤依次观察到：

1. `滑动屏幕任意区域均可移动球体`
2. `向对方连续点击吐孢子按钮，吐出孢子诱惑对方`
3. `当对方靠近孢子时，瞄准孢子和对方并按下分裂按钮`

非当前步骤操作会提示 `请按教学指示操作！` 并可能忽略/重置后续输入。

## 输入映射与标定结果

### 1. 横屏视频/截图/输入映射

命令：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_calibration.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  layout --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --quarter-turns 0
```

实测：截图/输入屏幕 `1920×1080` 横屏；scrcpy 视频头 `1920×1080`、`h264`；`quarter_turns=0`；帧中心→屏幕中心 `(960,540)`，屏幕中心→帧中心 `(960,540)`；1:1 映射。控制会话为 raw display 坐标。

### 2. 摇杆移动（按住拖动）

命令：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_calibration.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  gesture --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --training-confirmed `
  --kind hold_move --start 0.68,0.72 --end 0.80,0.60 `
  --lead-ms 80 --hold-ms 500 --label move1 --artifacts-dir artifacts\m3a
```

像素轨迹：`(1305,777) → (1535,647)`（DOWN 80ms 后 MOVE，保持 500ms 后 UP）。

结果：教学从“滑动屏幕…”推进到“向对方连续点击吐孢子按钮”；`artifacts/m3a/move1_before.png` 与 `move1_during.png` 的背景裁剪 `(120,300)-(760,700)` 像素对比：均差 32.037、变化像素 26.5%，证明无 root 按住拖动确有位移。松手时 `move1_during.png → move1_after_release.png` 该背景区域均差 0.0、变化 0%，`after_release → settled` 仅 0.82%（计时/粒子变化）。在本次教学场景中未见松手后继续位移。

### 3. 停球（轻点空白区）

命令：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_calibration.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  gesture --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --training-confirmed `
  --kind tap --start 0.45,0.72 --duration-ms 60 --settle-ms 500 `
  --label stop_tap1 --artifacts-dir artifacts\m3a
```

像素：`(864,777)`，60ms 轻点。结果：`stop_tap1_before/after/settled` 背景裁剪变化 0.13%/0.23%，球与背景位置无可见改变；但操作前球已静止，**未能独立证明动态停球**。因此 `stop` 保持 `verified_for_version: []`，不能写成已校准。松手后未观察到继续位移，可能与本教学模式的状态锁定有关，需自由练习环境复核。

### 4. 单次/短按吐孢子

命令：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_calibration.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  gesture --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --training-confirmed `
  --kind tap --start 0.886,0.899 --duration-ms 80 --settle-ms 300 `
  --label spit_tap1 --artifacts-dir artifacts\m3a
```

像素：`(1700,970)`（大圆形闪电按钮，`artifacts/m3a/move1_buttons_crop.png` 可见）。

结果：80ms 点击后 `spit_tap1_after.png` 在球右侧出现圆形孢子，教学推进到“当对方靠近孢子时…按下分裂按钮”；显示体重文本 `110吨 → 111吨 → 91695千克`，未把该文本波动解释为单次消耗值。吐孢子原始触发已验证，短按=80ms；单次精确消耗/连发速率未统计。

### 5. 抬起分身

命令：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_calibration.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  gesture --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --training-confirmed `
  --kind tap --start 0.952,0.902 --duration-ms 80 --settle-ms 350 `
  --label split_tap1 --artifacts-dir artifacts\m3a
```

像素：`(1827,973)`（小圆形 `−` 按钮，教学第 3 步高亮；`artifacts/m3a/spit_tap1_split_crop.png` 可见）。

结果：按下 80ms 后释放，`split_tap1_settled.png` 从 1 个球变成 2 个重叠分身，显示体重约 `83015 → 81881 → 80761千克`；当次因等待过久孢子已消失、教学退回第 2 步，所以同时显示“请按教学指示操作！”且目标仍 0/3。物理分身触发=抬起（与默认设置 `抬起分身` 一致）已验证。

### 6. 组合时序尝试（用于判断计数）

同一控制会话中执行 `move → 1×spit(70ms) → 等 1.2s → split(70ms)`，每步前校验训练门禁。`cycle2_after_spit_early.png` 可见蓝色孢子；1.2s 后对手靠近，`cycle2_before_split_late.png` 可见对手与球；`cycle2_after_split.png` 可见 2 个分身，但训练目标仍 `0/3`。说明基础触发物理生效，但教学成功计数条件/时序尚未匹配；未完成 3/3。

## 安全门与清理

- `TrainingSceneGuard` 强制 `--training-confirmed` 且前台包必须精确为 `com.ztgame.bob`；每次动作前/中/后校验前台，第二包焦点即拒绝。
- 每次手势结束 `active_pointers_after: []`；异常路径由 `ScrcpyTouchController` 上下文逆序释放（新增测试覆盖）。
- 所有调用均未匹配/未进入真实对局；探索中一次返回后误入过 `极速团战` 队伍大厅，未点“开始比赛”并立即关闭。
- 测试与 lint：`pytest tests/device -q` → **46 passed**；`ruff check src\qiuqiu\device tools\device_probe tests\device` → `All checks passed!`。

## 代码与产物

- `src/qiuqiu/device/calibration.py`：归一化/缩放/旋转映射、`ViewportMapping`、`TouchPlan`/`validate_touch_plan`、`tap_plan`/`hold_move_plan`、`execute_touch_plan`、`TrainingSceneGuard`。
- `tools/device_probe/training_calibration.py`：`layout`（只读尺寸/映射）与 `gesture`（受训确认 + 单指 tap / hold_move + 截图 + JSON 摘要）。
- `tests/device/test_training_calibration.py`：坐标归一化/旋转/缩放、计划校验与指针上限、执行顺序、训练门禁确认与前台拒绝。
- `knowledge/profiles/ldplayer-clean-19.7.3.yaml`：候选配置；仅实际验证的映射/移动/吐孢子/分身写入 `verified_for_version: ["19.7.3(83001217)"]`；停球保持空。
- 原始证据仅本地 ignored：`artifacts/m3a/`（例如 `08_technique_room.png`、`14_technique_room_more.png`、`16_training_loading.png`、`17_after_tutorial_video.png`、`move1_before.png`、`move1_during.png`、`move1_after_release.png`、`spit_tap1_after.png`、`split_tap1_settled.png`、`stop_tap1_*.png`、`cycle2_*.png`）。未提交原始截图/昵称/UID/APK。

## 结论与门禁

**部分通过：**

- 通过：横屏 1:1 映射、按住拖动位移（背景像素变化 26.5%）、80ms 吐孢子产生孢子、80ms 抬起分身 1→2 球；所有注入安全释放。
- 未通过/未证实：动态停球（无持续位移可对照，轻点无额外变化）；完整 `吐孢子分身` 教学 3/3 成功计数（目标仍 0/3）；死区/速度曲线、单次消耗、冷却等。
- 因此本阶段只可作为基础输入触发与坐标候选，不应据此启用任何对局宏或宣称基础操作全部通过。

## 下一步

1. 继续在 `QiuQiuCleanE0` 的 `吐孢子分身` 教学验证成功计数条件（对准孢子/对手并等待合适时机按分裂），再进行移动→轻点停球对照。
2. 标定摇杆死区/幅度-速度曲线与触点到画面延迟，并补齐多轮统计。
3. 保持手机第三方模块原状；后续如需更自由练习环境，由 lead 决定是否用其他官方训练入口/账号条件。
