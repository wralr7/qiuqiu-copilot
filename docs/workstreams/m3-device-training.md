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

---

# M3F — 吐孢子分身教学 3/3 与动态停球实验

## 范围与环境

- 日期：2026-12-30；`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API28 / 1920×1080 横屏 / density 480 / root 关闭）；ADB `emulator-5556`；运行态 `19.7.3(83001217)`。
- 仅在 `训练营 → 技战室 → 基础技巧 → 吐孢子分身 → 开始训练` 的交互教学内操作；未开始匹配、未进入真实对局、未碰手机第三方模块。
- 结束后 `ldconsole.exe quit --name QiuQiuCleanE0`，`runninglist` 为空，`adb devices -l` 仅剩手机；无残留 scrcpy 进程。

## 结论（优先）

- **完成**：同一教学会话内连续 3 次命中，最终出现金色“训练完成”、`吐孢子分身`徽章与 `完成吐孢子分身3次:3/3`。证据：`artifacts/m3f/r3_after.png`、`artifacts/m3f/r3_contact.png`，以及三段 scrcpy 录像 `r1.h264` / `r2b.h264` / `r3.h264`（均为 ignored 本地原始证据）。
- **动态停球仍未证实**：本教学在步骤1滑动被识别的瞬间即锁定球体（手指1仍按住时背景已静止，松手后亦无位移）；轻点空白区的前后连续帧无额外运动变化，无持续移动/惯性可作动态对照。训练营仅 `自建房间`（达到黄金II开启，当前不可用）与 `技战室`，无其他合法自由练习入口。profile 中 `stop_effect_verified: false`、`verified_for_version: []` 保持不变。

## 成功时序（M3F 实测三段录像）

每轮使用同一控制会话（`ScrcpySession(video=True, control=True)` + `ScrcpyTouchController`），所有触点均释放（`active_pointer_ids` 为空）：

1. **步骤1 水平右移重新瞄准**：`DOWN (960,777)` → 80ms → `MOVE (1382,777)`（归一化 `(0.50,0.72)→(0.72,0.72)`）→ 保持 400ms → `UP`。
   - 必须水平向右对准右侧对手；早期右上约30°拖动会让孢子从对手上方飞过，后续分身再准也不计数。
2. **等待约 0.50–0.60s**，让步骤2激活（轮1用0.50s，轮2/3用0.60s）。
3. **步骤2 连续3次吐孢子**：`(1700,970)` 每次 `DOWN 80ms → UP`，间隔 80ms，整段约 0.48s。
4. **步骤3 时机分身**：最后一口吐孢子后等待 **0.85s**，在 `(1827,973)` `DOWN 80ms → UP`（抬起触发）。
   - 录像实测：轮1 吐孢子开始→分身 `约1.43s`；轮2/3 `约1.44s`；最后一口→分身均 `约0.85s`。三次均出现金色“操作成功！”并计数 +1。
5. **成功后**：约 1s 出现“操作成功！”，约 3s 后出现“第N次训练开始！”并显示步骤2文案、对手就位；但此时按钮一度暗淡，直接连吐/分身会被忽略。**必须再次执行步骤1的水平右移**才重新激活步骤2（轮2、轮3均验证）。

## 计数证据时间线（脱敏）

| 尝试 | 命令/时序 | 结果与证据 |
| --- | --- | --- |
| r1（全新开始） | `0.50s→spits×3→0.85s→split`，水平右移 | 金色“操作成功！”+ `1/3`；`r1_frames/f_0105.png`；随后 `f_0193.png` 显示“第2次训练开始！”，`f_0224.png` 回到步骤2 |
| r2（成功后未右移） | 直接 `spits×3→0.85s→split` | 步骤2按钮暗淡、无孢子/分身，计数不变；`r2_pre.png`、`r2_after.png`、`r2.h264` |
| r2（成功后右移） | `水平右移→0.60s→spits×3→0.85s→split` | 金色“操作成功！”+ `2/3`；`r2b_frames/f_0103.png`、`f_0109.png`；随后 `f_0199.png` 显示“第3次训练开始！” |
| r2c（第3轮未右移） | 直接 `spits×3→0.85s→split` | 输入被忽略，仍为步骤2；`r2c_after.png`、`r2c.h264` |
| r3（第3轮右移） | `水平右移→0.60s→spits×3→0.85s→split` | 金色“训练完成”+ `3/3`；`r3_after.png`（训练目标 `完成吐孢子分身3次:3/3`） |

## 失败模式与边界

- 最后一口后 **0.55s** 在对手尚未贴近孢子时过早分身 → “注意分身的时机！”，计数不增（`cont1_after_split.png`、`cont1_later.png`）。
- 最后一口后 **1.20s** 的尝试发生在已失败/锁定状态，连吐与分身被忽略（`cont2_after_split.png`、`cont3_after_split.png`）。
- 成功后的“第N次训练开始！”过渡先显示步骤2文案但按钮暗淡；旧状态截图不能作为“可操作”依据。
- 计时归零显示“训练失败”并重置 0/3；退出重进或重新开始也会清零（`13_after_restart_1of3.png`）。
- 本教学步骤1在滑动被识别的瞬间锁定球体；见下方停球实验。

## 动态停球实验（双指，未证实）

命令/脚本（内联 Python，使用 `ScrcpySession(video=True, control=True)` 与 `capture_frames(..., output_path=artifacts/m3f/stop1.h264)`）：

- 重新进入原始步骤1（`31_stop_test_start.png`，02:56）。
- 时间线（相对脚本起点）：`move_sent 0.582s`（`DOWN(960,777)→80ms→MOVE(1382,777)`，手指1保持不放）→ `blank_tap 0.933s`（手指2 `DOWN(400,350)→60ms→UP`，手指1仍按住）→ `release 1.496s`（抬起手指1）。
- 连续帧分析（`stop1_frames/`，crop `(120,300)-(760,700)` 背景区域，逐帧差）：`frames 21`（t≈0.67s）是步骤1→步骤2的界面切换大变化（均差 19.75、变化 17.23%）；之后至释放前后均差 ≤0.63、变化像素 <2.5%，轻点前后（frames 27–58）均差 0.0–0.2、变化像素 <1%，画面无持续位移。
- 解读：教学在步骤1滑动被识别后立即锁定球体（手指1仍按住期间已静止），因此手指2轻点前后都没有“移动中/惯性滑行”可对照；停球效果无法与“本来已静止”区分。`stop_effect_verified: false`，`verified_for_version: []`。
- 训练营页仅 `自建房间`（达到黄金II段位开启，当前青铜不可用）与 `技战室`（教学）；未找到其他合法自由练习入口（`32_training_camp.png`、`33_training_camp_entries.png`）。

## 新增/更新产物

- 更新 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`：`tutorial_completed: true`、完成页文案/计数、步骤1水平瞄准坐标、M3F `tutorial_completion_recipe`（0.85s 时机、三连成功记录、成功后需重新右移）、失败模式与停球未证说明；仅已实测项写入 `verified_for_version: ["19.7.3(83001217)"]`，停球保持空。
- 更新 `docs/workstreams/m3-device-training.md`（本节）。
- 无需改动 `src/qiuqiu/device/` 与探针代码；沿用 M3A 的 `ScrcpyTouchController`/`TrainingSceneGuard`/`capture_frames`。`pytest tests/device -q` 46 passed、`ruff check` 通过。
- 原始证据仅在 ignored `artifacts/m3f/`：`r1.h264`/`r2b.h264`/`r3.h264`、`r1_frames/`/`r2b_frames/`/`r3_frames/`、`r1_after.png`、`r2b_after.png`、`r3_after.png`、`r3_contact.png`、`stop1.h264`/`stop1_frames/`/`stop1_after.png`、`31_stop_test_start.png`、`32_training_camp.png`、`33_training_camp_entries.png` 等；未提交截图/昵称/UID/APK。

## M3F 后门禁更新

- **通过**：`吐孢子分身` 教学计数 3/3 与“训练完成”页；三轮可复现时序（水平右移→等待0.5–0.6s→3连吐→最后一口后0.85s分身→成功后重新右移）。可据此作为该技巧教学场景的已验证配方。
- **未证**：动态停球/松手惯性（教学锁定；留待自由练习环境）；摇杆速度曲线/死区、触点到画面延迟、消耗/冷却等仍未标定。
- **仍禁止**：未完成上述剩余标定前，不启用任何真实对局宏；本次未进行匹配/真实对局。
