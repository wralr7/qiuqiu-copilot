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

---

# M3G — “中吐集球”与“交叉吐集球”教学标定

## 范围与环境

- 日期：2026-12-30；`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API28 / 1920×1080 横屏 / density 480 / root 关闭）；ADB `emulator-5556`；运行态 `19.7.3(83001217)`。
- 仅在 `训练营 → 技战室 → 基础技巧` 依次进入 `中吐集球`、`交叉吐集球` 教学；未开始匹配、未进入真实对局、未碰手机第三方模块。
- 结束已 `ldconsole.exe quit --name QiuQiuCleanE0`，`runninglist` 为空，`adb devices -l` 仅剩手机，无残留 scrcpy 进程；所有控制会话触点为 0（`active_pointer_ids` 为空）。
- 未改动 `src/qiuqiu/device/`、探针代码或现有测试；沿用 `ScrcpyTouchController`/`TrainingSceneGuard`/`capture_frames`，`pytest tests/device -q` 46 passed、`ruff check` 通过。

## 结论（优先）

- **中吐集球：完成 3/3 与“训练完成”页。** `10_center_complete.png` 显示金色“训练完成”、`中吐集球`徽章、`完成中吐集球3次:3/3`。配方稳定可复现（每轮重置回步骤1后：停球点击 → 连吐 10 次；若文案仍是“继续连续点击…”则追加 10 次）。
- **交叉吐集球：完成进入与关键动作触发，但未获得计数/完成页（0/3）**。已真实进入教学、触发步骤1分裂、按住阴影内小偏移，并用指针2连吐触发双球孢子流；共 11 轮独立尝试均停在步骤2文案且计数保持 `0/3`。失败边界见下，`completion_verified: false`、`verified_for_version: []`；不把“已能吐孢子”写成完成。

## 中吐集球 — 步骤、坐标与时序

### 进入与文案

- 技战室卡片 `中吐集球`（徽章“已通过”）。详情原文：`在有多个分身时，点击屏幕停球后连续吐孢子，可以使位于最中间的球快速变大，在攻守两端均发挥重要作用。`
- 首次进入播放 `00:49` 教学视频（页 1/2），右上角 X 可关闭；左上胶片按钮可回放。关闭后进入交互 `中吐集球教学`：首次约 02:56，头部显示 `52226吨`，目标 `完成中吐集球3次:0/3`，画面约 10 个已分开的橙色球体聚在中央。
- 步骤原文依次出现：
  1. `点击并松开摇杆（不要拖动），把球停住`
  2. `连续点击吐孢子按钮，注意过程中不要控制摇杆`
  3. `继续连续点击吐孢子按钮，将体重集中到中间的球上`

### 输入配方（已验证 3/3）

像素与归一化（1920×1080）：

- 停球点：`(320,880)` ≈ `(0.167,0.815)`，在左下摇杆轮盘提示区域内，**只点按不拖动**。
- 吐孢子按钮：`(1700,970)` ≈ `(0.886,0.899)`，每次 `DOWN 80ms → UP`，间隔 80ms；过程中完全不触碰摇杆。
- 每轮重置后先做停球点击 `DOWN 60ms → UP`，等待约 `0.40s`（脚本中停球到首吐约 `0.51–0.52s`），再连吐：
  - 轮1（全新，02:56 开始）：10 次吐孢子（整段约 `1.61s`）后出现金色“操作成功！”，计数 `0/3→1/3`。证据：`center_spit10_after.png`、`center_spit10_later.png`。
  - 轮2：出现 `08_center_next_round.png`（回到步骤1、计数1/3、体重约58759吨）→ 停球点击 → 第一组10吐后文案仍为“继续连续点击吐孢子按钮，将体重集中到中间的球上”、计数不变（`center_r2_after.png`、`center_r2_later.png`）→ 追加10吐（第二组约 `1.61s`）后“操作成功！”，计数 `1/3→2/3`（`center_r2b_after.png`、`center_r2b_later.png`）。
  - 轮3：`09_center_round3_state.png`（步骤1、计数2/3、约01:58）→ 停球点击 → 第一组10吐后仍为“继续…”（`center_r3_after10_later.png`）→ 追加10吐后“操作成功！”并到 `3/3`（`center_r3b_after.png`），随后 `训练完成` 页（`10_center_complete.png`）。

界面体重文本（仅记录显示，不当成质量守恒或单次精确消耗）：轮1 `52226吨 →（停球后）47390吨 → 41113吨`；轮2 `58759吨 →（停球后）53555吨 →（首组10吐）52816吨 →（追加10吐）22092吨`；轮3 `56910吨 →（停球后）49850吨 →（首组10吐）43028吨 →（追加10吐）42438吨`。

观察：停球后多球簇下移并保持排列；连吐时外围小球明显减少、中间大球吸收孢子/小球变大；每组吐孢子需要足够次数（轮1用10次，轮2/3需20次）才触发计数。

## 交叉吐集球 — 已触发动作与失败边界

### 进入与文案

- 技战室卡片 `交叉吐集球`（徽章“已通过”）。详情原文：`分身后，以较小力度移动摇杆并吐孢子，使多个分身的吐孢子轨迹集中到一个点，适用于给单侧的队友快速合球。`
- 首次进入播放 `00:40` 教学视频（页 1/2 文字：`交叉吐就是在多个分身的情况下，将孢子集中吐向一个区域或者一个点的技巧`；优点：`能够最快速度的增长吃球队员的体积`）。页 2/2 是官方演示：两球竖向排列，左下方摇杆轮盘保持小偏移，两球吐出的孢子流在偏转一侧汇聚为一点；演示会左右换向。
- 关闭视频进入交互 `交叉吐集球教学`（首次约 02:56，头部约 `389–453吨`，目标 `完成交叉吐集球3次:0/3`）。
- 步骤原文：
  1. `按下分裂按钮进行分身`
  2. `向一侧拉动摇杆，注意别超出摇杆轮盘的阴影区域`
- 步骤2画面：左上示意图左侧为白色旋钮完全在灰黑阴影圈内 + 绿色✓，右侧为旋钮越出阴影圈 + 红色✗；画面中央有金色虚线圆圈及从两球指向该圈的白色虚线弧（推测为孢子应汇聚的目标点，但成功条件未证）。

### 已实际触发

- 步骤1：在分身按钮 `(1827,973)`（归一化 `(0.952,0.902)`）`DOWN 80ms → UP`，1球→2球斜向分开，头部体重约从 389–453吨 降至 343–400吨，步骤切换到第2步。证据：`cross_split1_after.png`、`cross_split1_later.png`。
- 步骤2的小幅摇杆：按住 `(500,800)` 后移动手指，屏幕在左下显示轮盘+旋钮。按截图测量：按下点为轮盘圆心，暗影半径约 120px，旋钮半径约 37px；实测右偏 80px、左偏 70px、左上偏约 70px 的旋转钮均仍在阴影内；水平偏移 120px 已贴近/越出边界。Ctrl 注入时按下→MOVE 80ms，随后可保持 0.3–1.5s。
- 交叉吐动作：保持指针1的小偏移不松手，同时用指针2在 `(1700,970)` 连点 80ms down/80ms gap，两球会**同时吐出孢子流**（不同回合呈蓝/黄/粉色），头部体重显示明显下降。证据（截图+录像）：`cross_try3_hold_before_spit.png`/`after4`/`after8`/`after_release`（左偏，蓝色孢子）；`cross_try4_hold_before_spit.png`/`after4`/`after8`/`after_release`（左上偏，黄色孢子）；`cross_try5_hold_left60.png`/`after3`/`after6`/`after8`（右对齐后左偏，蓝色孢子横向飞离）；`cross_try6_hold_up70.png`/`after3`/`after6`（右对齐后上偏，粉色孢子从顶部飞出）；`cross_try7_up65.h264`、`cross_try10.h264`、`cross_try11.h264`。

### 尝试矩阵（全部计数 0/3）

| 尝试 | 序列/方向/幅度 | 结果与证据 |
| --- | --- | --- |
| try1（早段） | 分裂→右120→右60→左60（均释放） | 球由斜向被拉成竖向；120px 轮盘近/越边界；计数0/3。`cross_pull120_during.png`、`cross_pull60_during.png`、`cross_pull_left60_during.png` |
| try1b | 竖排后按住左偏60 + 10吐 | 双球吐孢子、体重显示 178→18.9吨，仍未计数；随后球已过小/合并，重进。`cross_try1_during.png`、`cross_try1_after.png` |
| try2 | 分裂→右偏75保持并连吐8次（0.25s后开始） | 双球粉/紫孢子向右喷出，但当时两球斜向、孢子未汇聚到目标；0/3，体重 78.8→75.8吨。`cross_try2_after4.png`、`cross_try2_after8.png`、`cross_try2_right75.h264` |
| try3 | 分裂→左偏70保持→连吐8次 | 蓝色孢子水平向左；两球斜向未对齐，0/3；体重 435→24.5吨。`cross_try3_after4.png`、`cross_try3_after8.png` |
| try4 | 分裂→左上偏(-50,-50)保持→连吐8次 | 黄色孢子斜向左上，目标相对在左下；两球近竖向，轨迹未落到目标圈，0/3；体重 447→25.6吨。`cross_try4_after4.png`、`cross_try4_after8.png` |
| try5 | 分裂→右偏80保持1.5s对齐→滑到左偏60→连吐8次 | 对齐后画面两球水平并排、金色目标在上方；改左偏使蓝色孢子水平向左飞，0/3；体重 423→43.6吨。`cross_try5_after_align_right80.png`、`cross_try5_hold_left60.png`、`cross_try5_after3.png`、`cross_try5_after6.png` |
| try6 | 分裂→右偏80保持1.5s→上偏70→连吐6次 | 该次对齐结果为两球竖向、目标在右侧；上偏使粉色孢子从顶部飞出，0/3；界面体重 441→435→274（3吐后）→168吨（6吐后）。`cross_try6_after_align_right80.png`、`cross_try6_hold_up70.png`、`cross_try6_after6.png` |
| try7 | 分裂→右偏80保持1.5s→松开抓图确认（两球左右分开、目标在上）→重新上偏65保持→连吐6次 | 按上偏后两球立刻转为竖向、目标改到右侧；粉色孢子向上飞，0/3；体重 433→129吨。`cross_try7_align_hold.png`、`cross_try7_align_released.png`、`cross_try7_hold_up65_before.png`、`cross_try7_after6.png`、`cross_try7_up65.h264` |
| try8 | try7 后改右偏60→连吐6次 | 由于分析/截图间隔已超过倒计时回落期，两球已合成1球（213吨），连吐输入被忽略，0/3。`cross_try8_hold_right60_before.png`、`cross_try8_after6.png` |
| try9 | 分裂→右偏80保持1.1s→立即上偏60并连吐6次（中间不截图） | 两球再次呈斜向、目标在右下；粉色孢子向上飞，0/3；体重约 55吨。`cross_try9_after.png`、`cross_try9_later.png`、`cross_try9.h264` |
| try10 | 分裂→右偏80保持1.5s→原地连吐8次 | 两球同时喷出明显粉色孢子流（向右），但两球斜向、金色目标在下方，未汇聚；0/3；体重 37.5→23.8吨。`cross_try10_after.png`、`cross_try10_later.png`、`cross_try10.h264` |
| try11 | 分裂→不预对齐，立即左上偏(-45,-45)并连吐8次 | 两球喷出黄色孢子云，轨迹不汇聚到右下金色目标；0/3；体重 24.5→24.9吨。`cross_try11_after.png`、`cross_try11_later.png`、`cross_try11.h264` |

### 失败边界/卡点

- 教学倒计时约3分钟；退出/超时重开回到 `0/3`。重置只在校对后重进时发生，分析间隔过长会错过连吐窗口（两球随时钟/受力排列旋转，甚至合并为1球）。
- 每次连吐对两球体重消耗很大：以约 430吨起步，8 次双指连吐后界面体重可降到约 24–60吨（不同尝试因两球是否吃到回弹孢子/排列不同而异）；随后两球过小/合并，不能继续分身或吐孢子，只能退出重进。
- 关键未证点：**金色目标圈相对两球的位置随球的排列/移动变化**（两球水平并排时目标在上方；竖向排列时目标在右侧；斜向时目标在左上/右下等）。未能找到在恰当时刻保持“两球垂直于偏移方向且偏移指向金色目标”的稳定时序：一旦按下并移动摇杆，球会在约 0.3–1s 内重新排列并把金色目标换到另一侧；插入截图/校验的延迟又会错过正确窗口。多次“看似正确方向”的尝试中孢子流都是平行或偏离目标，未产生“操作成功！”。
- 因此交叉吐集球只确认到“进入+分裂+阴影内小幅摇杆+双指连吐可触发双球孢子流”；**不升级成功计数、成功页或技巧完成度**，`completion_verified: false`、`verified_for_version: []`。

## 产物与证据（ignored）

- 更新 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`：新增 `training_tutorials_m3g.center_spit`（3/3 配方、坐标、时序、提示文案、界面体重记录与证据，`verified_for_version: ["19.7.3(83001217)"]`）与 `cross_spit`（文案/轮盘测量/已触发动作/11轮失败矩阵/证据，`completion_verified: false`、`verified_for_version: []`，`actions_verified_for_version: ["19.7.3(83001217)"]`）。
- 更新 `docs/workstreams/m3-device-training.md`（本节）。
- 原始截图/录像仅在 ignored `artifacts/m3g/`：`01_start.png`…`18_cross_video_p2.png`、`19_cross_demo_a/b.png`、`cross_demo_video.h264`、`demo_frames/`、`cross_demo_contact.png`、`center_*`、`cross_*`、`cross_try*`；未提交截图/录像/昵称/UID/APK。

## M3G 后门禁更新

- **通过**：`中吐集球` 教学 3/3 与“训练完成”页；停球点击 `(320,880)` 60ms→连吐 `(1700,970)` 10/20 次（80ms down/80ms gap）的配方可复现。
- **部分通过/未完成**：`交叉吐集球` 已真实进入并触发分裂、阴影内小幅摇杆、双指连吐双球孢子流；未取得计数成功/完成页，不能作为已掌握或已校准配方使用。
- **未证**：交叉吐的精确成功判定/理想偏移方向与幅度/时序；动态停球/松手惯性；摇杆速度曲线/死区、触点到画面延迟、消耗/冷却等仍未标定。
- **仍禁止**：本次未进行匹配/真实对局；在交叉吐完成度与剩余标定未补齐前，不启用任何真实对局宏。

---

# M3H — 合作技巧“直线四分中合”与“四方四分中合”教学标定

## 范围与环境

- 日期：2026-12-30；`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API28 / 1920×1080 横屏 / density 480 / root 关闭）；ADB `emulator-5556`；运行态 `19.7.3(83001217)`。
- 仅在 `训练营 → 技战室 → 合作技巧` 依次进入 `直线四分中合`、`四方四分中合` 教学；未开始匹配、未进入真实对局、未碰手机第三方模块。
- 结束已 `ldconsole.exe quit --name QiuQiuCleanE0`，`runninglist` 为空，`adb devices -l` 仅剩手机，无 scrcpy 残留进程；所有控制会话 `active_pointer_ids` 为空。
- 未改动 `src/qiuqiu/device/`、探针代码或现有测试；沿用 `ScrcpyTouchController`/`TrainingSceneGuard`/`capture_frames`；`pytest tests/device -q` 46 passed、`ruff check` 通过。

## 结论（优先）

- **直线四分中合：完成 3/3 与“训练完成”页。** `line_round3_later.png` 显示金色“训练完成”、`直线四分中合`徽章、`完成直线四分中合3次:3/3`；`line_round3_after.png` 显示 `操作成功！` + 3/3。
- **四方四分中合：完成 3/3 与“训练完成”页。** `four_final_finish_later.png` 显示金色“训练完成”、`四方四分中合`徽章、`完成四方四分中合3次:3/3`；`four_final_finish_after.png` 显示 `操作成功！` + 3/3。
- 两个教学的胜负/重置与多数交互细节已记录；成功配方依赖明确方向与稳定等待，**首分裂偶发漏点、旋转过早会判角度错误**（见失败模式）。

## 直线四分中合

### 进入与步骤

- 技战室卡片 `直线四分中合`（徽章“未通过训练”）；详情原文：`向队友方向连续分身两次后，再点击屏幕将球快速中合给队友，合球速度较快，较为基础的合作技巧。` 预览图为三/四个橙球水平排列、中间队友被圈出。
- 首次进入 00:59 教学视频（页1/2）：`直线四分中合就是以一条直线的形式进行快速分球并合给队友的一种技巧`；适用团队/战队追击、逃脱、骗球、侧胀；优点移动速度快、操作简单、合体迅速。右上 X 可关闭。
- 交互 `直线四分中合教学`：首次约 02:56（之后轮次倒计时不归零，约 02:55/02:07 等）、头部体重约4201吨（随时间衰减）、目标 `完成直线四分中合3次:0/3`；队友在玩家右侧（约与玩家同高），4个已通过的基础技巧上方可复选。
- 步骤原文依次为：
  1. `向队友方向连续分身两次`
  2. `点击摇杆停球`
  3. `连续分身或吐孢子完成直线四分中合`

### 坐标与成功配方（已验证 3/3）

- 分身按钮 `(1827,973)`≈`(0.952,0.902)`；每次 `DOWN 80ms→UP`。摇杆起点 `(500,800)`≈`(0.260,0.741)`；向队友方向水平右拖终点 `(620,800)`≈`(0.323,0.741)`、幅度约120px。停球点 `(320,880)`≈`(0.167,0.815)`、`DOWN 60ms→UP` 不拖动。
- 步骤1：**两次独立起手**。循环2次：`DOWN(500,800)→80ms→MOVE(620,800)→保持250ms→(指针2)分裂点击(1827,973) DOWN80ms/UP→(指针1)保持约120ms后UP→等待350ms`。两次后形成4个橙色分身重叠水平排列、队友被夹在中间，步骤推进至 `点击摇杆停球`。
  - 失败案例：不按住摇杆直接连点分裂两次无分身（`line_after_split2.png`）；同一次按住中两次分裂点击仅隔100ms时第二次被忽略（只2球，`line_split2_hold_during.png`/`line_split2_hold_after.png`）；同次按住相隔0.7s也仅1次；必须重新起手/松开后再次按住右偏分裂（`line_split_second_during.png` 显示4球、`line_split_second_after.png` 进入步骤2）。
- 步骤2：轻点 `(320,880)` 60ms 不拖动 → 约0.35s后步骤3 `连续分身或吐孢子完成直线四分中合`（`line_after_stop.png`/`line_after_stop_later.png`）。
- 步骤3：**不碰摇杆**，在 `(1827,973)` 连点分裂8次（每次DOWN80ms/UP、间隔170ms，整段约2.5s）。约2.3–2.7s内出现金色“操作成功！”，计数+1；队友吸收四球后变成巨大球、玩家头部体重显示变为克级。
- 成功后约3s出现 `第2次训练开始！`/`第3次训练开始！`（新队友、新位置、计数保留、倒计时继续）；三次成功后出现“训练完成”页与 `返回` 按钮。

### 计数时间线（脱敏）

| 轮次 | 起始状态 | 操作 | 结果/证据 |
| --- | --- | --- | --- |
| 轮1（全新） | 约02:56、4201吨、0/3 | 首次按住右偏+1次分裂（2球）；释放后再次按住右偏+1次分裂（4球）→停球→连点分裂2次（该次脚本） | `操作成功！` + `1/3`（`line_finish_after.png`）；随后 `第2次训练开始！`（`06_line_round2_state.png`，02:55、1/3） |
| 轮2（脚本失误尝试） | 02:55、4114吨、1/3 | 单次按住内0.7s两次分裂仅1次生效；停球未进入步骤2；此后等待20s超时 | 未计数，重置新队友、仍1/3（`line_r2_after_split2.png`、`line_r2_after_stop.png`、`line_r2_finish_later.png`、`line_r2_finish_after2.png`） |
| 轮2（成功） | 约02:09 重置后步骤1、1/3（`line_r2_finish_after2.png`） | 两次独立右偏分裂→停球→连点8次 | `操作成功！` + `2/3`（`line_attempt_a_after.png`/`line_attempt_a_later.png`）；随后第3次训练开始（`07_line_round3_state.png`） |
| 轮3（成功） | 02:07、3976吨、2/3 | 同轮2成功序列 | `操作成功！` + `3/3`（`line_round3_after.png`）→ `训练完成` + 直线四分中合徽章 + 3/3（`line_round3_later.png`） |

## 四方四分中合

### 进入与步骤

- 技战室卡片 `四方四分中合`（徽章“未通过训练”）；详情原文：`围绕队友进行两次方向互相垂直的分身，再点击屏幕将球快速中合给队友，较为基础的合球技巧。`
- 首次进入 01:02 教学视频（页1/2）：`四方四分中合就是以正方形的形式进行快速分球并合给队友的一种技巧`；适用 `各种模式中需要骗球的情况`；优点 `能够利用自身四个球体掩护中间的队友不被对手发现，最终合球速度比直线四分中合更加迅速`。关闭后进入交互 `四方四分中合教学`。
- 交互初始约04:56、界面体重约4144–5314吨、目标 `完成四方四分中合3次:0/3`；玩家橙球约 `(962,497)`，队友粉/彩色球约 `(1150,735)`（右下；像素测量玩家→队友向量约 `(+184~201,+230~250)`，角度约51°）。
- 步骤原文：
  1. `向队友侧方分身，再摇杆旋转90度向队友所在方向分身`
  2. `点击摇杆停球`
  3. `连续分身或吐孢子完成四方四分中合`
- 官方演示（`four_demo_full.h264`、`four_demo_frames/`、`four_demo_contact.png`）：演示中玩家先水平向左（朝队友一侧）分身，得到两个水平并排的大球；随后摇杆顺时针旋转90°向下，再按分裂，得到上二下二的四球方阵围住中间队友；再由连续分裂完成中合。

### 坐标与成功配方（已验证 3/3）

- 分身按钮 `(1827,973)`≈`(0.952,0.902)`；摇杆按下点 `(500,800)`≈`(0.260,0.741)`；右偏终点 `(620,800)`≈`(0.323,0.741)`；沿弧线旋转到正下 `(500,920)`≈`(0.260,0.852)`；停球 `(320,880)`≈`(0.167,0.815)` 60ms。
- **关键方向**：本题队友在右下，第一段是**水平向右**（不是右上！），第二段是同一根手指按住摇杆**顺时针旋转90°到正下方**。
- 成功步骤1序列（慢节奏）：
  1. `DOWN(500,800)→80ms→MOVE(620,800)→等待0.35–0.65s`（重置/过渡态建议0.65s；若首点击未生效则等待更久重试） 。
  2. 指针2 分裂点击 `(1827,973)` `DOWN80ms/UP`。
  3. **保持指针1不动并等待约1.2s**（关键！必须让本次分裂结算；仅等0.30s就旋转会触发“分身角度错误！”）。
  4. 同一指针1沿弧线 `MOVE(610,840)→(580,880)→(540,905)→(500,920)`（每步50ms，整体方向由右转下90°）→等待0.25s。
  5. 指针2 再分裂点击 `(1827,973)` `DOWN80ms/UP`；等待约0.65s → 4个橙球成上下各2围绕中间队友的方阵，步骤推进到 `点击摇杆停球`（不出现方向错误）。
- 步骤2：轻点 `(320,880)` 60ms 不拖动 → 约0.4s后步骤3 `连续分身或吐孢子完成四方四分中合`（`four_after_stop.png`）。
- 步骤3：不碰摇杆，在 `(1827,973)` 连点分裂8次（每次DOWN80ms/UP、间隔170ms，整段约2.5s）→约2.5–3s内金色“操作成功！”，计数+1；队友吸收四球后明显变大、玩家头部体重降到克/千克级（界面显示）。
- 成功后约3s出现 `第2次/第3次训练开始！`（新队友，计数保留）；三次成功后“训练完成”+`四方四分中合`徽章+3/3+`返回`。

### 计数时间线（脱敏）

| 阶段/轮次 | 起始状态 | 操作/结果 |
| --- | --- | --- |
| 进入/初探 | 04:56、4144吨、0/3 | 进入后尝试仅点分裂键未生效（`four_after_split1.png`）；回放演示并记录正确方向：右→下（`four_demo_*`、`four_demo_contact.png`） |
| 错误方向实验 | 04:56/02:53等、0/3 | 先右上NE→右下SE、先右上→左上NW、上偏/左下等均判 `分身方向错误！`（`four_rot90_split_during.png`/`after.png`、`four_cont_rot_after_split2.png`/`released.png`、`four_perp_released.png`、`four_ccw_released.png`）；中间多次因重置后首分裂漏点仅得到2球（`four_r2b_after_split1.png`、`four_slow_r3_after_split2.png`） |
| 方向纠正（成功轮） | 04:55、5098吨、0/3 | 右→下慢节奏序列：`four_rd_after_split1.png`（右偏两球）→`four_rd_after_split2.png`/`four_rd_released.png`（四球方阵+步骤2）→`four_after_stop.png`（步骤3）→连点8次→`操作成功！`+ `1/3`（`four_finish_after.png`）；随后 `第2次训练开始！`（`four_finish_later.png`） |
| 重置后轮1 | 04:55、5098吨、0/3（退出重进重置计数） | 慢节奏右→下+停球+连点8次 → `操作成功！`+`1/3`（`four_slow_r1_finish_after.png`）；`第2次训练开始！`（`four_slow_r1_finish_later.png`，04:25） |
| 轮2 | 04:25、5314吨、1/3 | 同慢节奏序列：`four_slow_r2_after_split2.png`（四球方阵）→`操作成功！`+`2/3`（`four_slow_r2_finish_after.png`）；`第3次训练开始！`（`four_slow_r2_finish_later.png`，03:52） |
| 轮3（失败尝试） | 03:52、2/3 | 首分裂点击漏点：`four_slow_r3_after_split2.png` 只有竖直两球；继续停球/连点无效并重置新尝试（`four_slow_r3_finish_after.png` 多小球未计数、`four_slow_r3_finish_later.png`，仍2/3） |
| 轮3（成功） | 02:52–02:47、3534吨→3463吨、2/3 | 延长首段稳定等待0.65s：`four_final_after_split1.png` 两球→`four_final_after_split2.png` 四球方阵+步骤2 → `four_final_finish_after.png` 操作成功+`3/3` → `four_final_finish_later.png` 训练完成+四方四分中合徽章+3/3 |

## 失败模式与卡点（两个教学）

- **步骤1只点分裂键不生效**：两个教学都必须同时让摇杆给出方向（`line_after_split2.png`、`four_after_split1.png`）；无摇杆点击被忽略，不报错但也不分身。
- **同一次按住中连点第二次常被忽略**：直线教学同次按住间隔100ms/700ms的第二次点击只生效一次（仅2球），需松开重新起手；改为两次独立起手后稳定成功。
- **四方教学方向/角度容错很严**：当前场景队友在右下时，第一段必须水平向右（不是右上），第二段必须同一摇杆顺时针90°向下；错误方向组合触发 `分身方向错误！`（或 `分身角度错误！`），实验后重置为新队友、计数不增加。
- **四方第一段分裂后必须等待约1.2s再旋转**：仅等0.30s就旋转会触发“分身角度错误！”（`four_round2_complete.h264`/`four_r2b_finish_after.png`）；慢节奏加抓图校验后连续两轮稳定成功。
- **首分裂点击在重置/过渡瞬间偶发漏触发**：若截图确认仍单球/只有2球（`four_r2b_after_split1.png`、`four_slow_r3_after_split2.png`），不要继续后续步骤；退出重进可重置整段（计数清零）或用后续新一轮从头来。成功轮均先抓图确认两球再进行旋转。
- **步骤3要快速连点**：出现“连续分身或吐孢子…”文案后如等待约20s会超时重置为新尝试/新队友且不计数（`line_r2_finish_later.png`→`line_r2_finish_after2.png`；`four_slow_r3_finish_later.png`）。
- **退出重进 vs 单次内失败重置**：退出重进会把计数清零并恢复完整倒计时（已知）；单次内失败只换新队友、保留计数（`four_slow_r3_finish_later.png` 仍2/3）。
- 界面头部体重随时长衰减，且成功中合后显示为克/千克，只作界面文本记录，不等同精确消耗/质量守恒。

## 产物与证据（ignored）

- 更新 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`：新增 `training_tutorials_m3h.line_four_part` 与 `.four_way_four_part`（步骤/坐标/慢节奏成功配方/时间线/失败模式/证据索引，两个教学均 `status: completed`、`verified_for_version: ["19.7.3(83001217)"]`）。
- 更新 `docs/workstreams/m3-device-training.md`（本节）。
- 原始截图/录像仅在 ignored `artifacts/m3h/`：`01_start.png`…`24_four_fresh_try.png`、`line_*`、`four_*`、`four_demo_frames/`、`four_demo_full.h264`、`four_slow_r1/r2/r3*.png`、`four_final_*.png` 及各 `.h264`；未提交截图/录像/昵称/UID/APK。

## M3H 后门禁更新

- **通过**：`直线四分中合` 教学 3/3 + 训练完成；`四方四分中合` 教学 3/3 + 训练完成；两者的方向、坐标、时序与重置规则已记录（版本绑定 `19.7.3(83001217)`）。
- **未证/保留**：动态停球/松手惯性；其他合作技巧（八分中合/三角侧合/旋转合球等带锁或未进入）；精确消耗/冷却/延迟、摇杆曲线等仍未标定。
- **仍禁止**：本次未进行匹配/真实对局、未碰手机模块；不启用任何真实对局宏。

---

# M3I — 合作技巧解锁检查与后续标定

## 范围与环境

- 日期：2026-12-30；`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API28 / 1920×1080 横屏 / density 480 / root 关闭）；ADB `emulator-5556`；运行态 `19.7.3(83001217)`。
- 仅进入 `训练营 → 技战室 → 合作技巧` 做解锁状态检查；未开始匹配、未进入真实对局、未操作手机第三方模块。
- 结束已 `ldconsole quit --name QiuQiuCleanE0`；`runninglist` 为空；`adb devices -l` 仅剩手机；无 scrcpy 残留进程；未创建任何触控会话。

## 解锁状态检查结果（优先）

### 前置已完成技巧（M3H 产出）

- 合作技巧列表里 `直线四分中合`、`四方四分中合` 卡片左上显示灰色 **E** 评级徽章（无“未通过”标签）；点开详情右侧明确显示 `评级：E`；底部原文提示：`去实战中亲手使用技巧提升技巧评级吧`；仍显示 `开始训练` 按钮。
- 证据：`artifacts/m3i/01_technique_room.png`（列表总览）、`05_line_completed_detail.png`（直线评级E+提示）、`06_four_completed_detail.png`（四方评级E+提示）。

### 后续技巧锁定状态与条件

| 优先级 | 技巧 | 界面状态 | 解锁条件原文（截图） | 证据 |
| --- | --- | --- | --- | --- |
| 1 | 八分中合 | 锁图标；详情标题 `八分中合 未解锁` | `解锁条件:直线四分中合达到C或最高段位达到钻石I` | `02_eight_detail.png` |
| 2 | 三角侧合 | 锁图标；详情标题 `三角侧合 未解锁` | `解锁条件:四方四分中合达到C或最高段位达到钻石I` | `03_triangle_detail.png` |
| 3 | 旋转合球 | 锁图标；详情标题 `旋转合球 未解锁` | `解锁条件:八分中合达到C或最高段位达到大师I` | `04_rotation_detail.png` |

详情描述（仅阅读，未进入教学）：

- 八分中合：`向队友侧方连续分身两次，再向队友所在垂直方向分身，然后将球快速中合给队友，合球速度更快。`
- 三角侧合：`轻拉摇杆进行分身，使所有分身集中于一个点，用于给单侧的队友快速合球，是高级技巧的常用基础操作。`
- 旋转合球：`环绕队友进行连续三次分身，当分身围绕队友时进行中合，在移动实现快速合球，可用于吞噬对手或定向的快速逃跑。`

## 结论与卡点

- 三项目标技巧当前全部锁定；解锁要求前置技巧达到 **C** 评级（或最高段位钻石I/大师I），而当前直线四分中合、四方四分中合在完成 3/3 教学后仅获 **E** 评级（E 低于 C）。
- 已完成卡片底部原文明确提示 `去实战中亲手使用技巧提升技巧评级吧`——提升评级需进入实战；任务卡明确禁止匹配/真实对局，因此：
  - 未尝试改账号/匹配/实战解锁；
  - 未点开锁定技巧进入教学（详情面板无 `开始训练` 按钮，仅有预览与解锁条件）；
  - `八分中合`、`三角侧合`、`旋转合球` 的步骤原文/坐标/方向/时序均未标定，`verified_for_version: []`，不夸大；
  - 因无已解锁后续技巧，本轮未对交叉吐集球进行额外复测，M3G 结论保持（仅动作触发、计数0/3、`verified_for_version: []`）。
- 下一步需要 lead 决定是否允许通过其他合法官方途径提升评级（当前任务卡禁止，未执行）；否则三项高级合作技巧保持未证。

## 产物与证据

- 更新 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`：新增 `training_tutorials_m3i`（`status: blocked_all_targets_locked`、前置评级E观察、三项锁定条件原文/证据、阻塞原因、清理与交叉吐未复测说明；`verified_for_version: []`，锁定观察绑定 `lock_state_observed_for_version: ["19.7.3(83001217)"]`）。
- 更新 `docs/workstreams/m3-device-training.md`（本节）。
- 原始证据仅在 ignored `artifacts/m3i/`：`01_technique_room.png`、`02_eight_detail.png`、`03_triangle_detail.png`、`04_rotation_detail.png`、`05_line_completed_detail.png`、`06_four_completed_detail.png`；未提交截图/APK/日志。
- 验证：YAML 解析通过；`pytest tests/device -o addopts="" -q` **101 passed**；`ruff check src/qiuqiu/device tools/device_probe tests/device` 通过；`git diff --check` 通过；代码/测试未改。

## M3I 后门禁更新

- **解锁检查完成**：两项前置完成状态/评级E与三项后续锁定状态/条件均有截图证据。
- **未进行高级标定**：八分中合/三角侧合/旋转合球仍锁，未进入、未验证。
- **未改动既有验证结论**：直线四分中合3/3、四方四分中合3/3、中吐3/3、吐孢子分身3/3保持；交叉吐仍0/3未完成；动态停球仍未证。
- **仍禁止**：不通过匹配/真实对局/改账号解锁；本次未进行匹配或真实对局。
