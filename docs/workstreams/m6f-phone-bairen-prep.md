# M6F — 手机端真实对局基线与普通巨逃/百人准备

## 1. 结果摘要

- 日期/时段：2026-12-30（周三）13:35–13:44 +08:00；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `71bf3fa`。
- 手机：物理 Android 15 / SDK 35；原生竖屏 `1220×2712`，density `480`；游戏横屏逻辑显示 `2712×1220`，`ROTATION_90`。文档不记录手机序列号、昵称、UID、用户名。
- **可逆清理完成**：只对 9 个确认的第三方注入/hook 包执行 `am force-stop` + `pm disable-user --user 0`，不卸载、不 `pm clear`、不改系统关键包；重启一次（恢复至 `sys.boot_completed=1` 耗时 **38.5 s**）后全部保持 `enabled=3`（disabled-user）、`stopped=true`，相关进程 0，游戏正常冷启动并保持测试小号登录态。
- **手机运行态基线**：base APK `19.6.0(1960)`；游戏内账号设置页实测运行态版本 `19.7.3(83001217)`。
- **手机几何/映射**：ADB 截图/输入逻辑尺寸 `2712×1220`；scrcpy 3.3.4 视频头与解码帧 `2712×1224`，上下各 2 行为编码填充，有效画面行为 `2..1221`。静态画面像素比对确认视频→屏幕映射 `(x, y-2)`，无需额外旋转；ADB 菜单点击验证逻辑坐标 1:1 命中。
- **当前模式/百人状态**：`全部玩法` 显示“当前可玩 15 个玩法”；`巨星大逃杀` 可用。周三 13:38 点击 `百人竞技` 时按钮置灰，屏幕原文为“百人竞技每日18-次日1点开放；周末、节假日12-次日1点开放”，未尝试绕过。
- **真实只读观察**：在 `巨星大逃杀·经典` 成局并只读观察到 **第 4 名**；从点击开始到入场约 9.6 s，手机 HUD 在约 13:39:00.7 首次可见，13:42:11 仍在 HUD，13:43:19 已显示结算“表现不错！再接再厉 / 第4名 / 点击屏幕继续”。对局内 **0 输入**，录像 `ScrcpySession(video=True, control=False)`，100.601 s / 2941 帧 / 0 PTS 重复或回退 / 无 control socket。
- **HUD 门禁结论**：M6B `ConservativeMatchStateClassifier` 要求固定 `1920×1080`；对手机截图 `2712×1220`、scrcpy 原帧 `2712×1224` 及有效裁剪帧 `2712×1220` 均返回 `unknown / unsupported_frame_geometry`，门禁 `allowed=false`（`low_confidence`，置信度 0）。按“不能高置信识别就停手”的要求，**未发送任何移动/停止输入**，未做缩放硬套或阈值放宽。

## 2. 手机基线与可逆清理

### 2.1 清理前

- 设备连接正常，Android 15（SDK 35），`wm size` 原生 `1220×2712`，`wm density` 480；前台当时为系统设置。
- 游戏包 `com.ztgame.bob`，`versionName=19.6.0`，`versionCode=1960`。
- 原有无关 disabled 包 3 个，未触碰：`com.snda.wifilocating`、`com.android.stk`、`com.android.devicelockcontroller`。
- 只读扫描确认 9 个第三方注入/hook 包，均为 `installed=true`、清理前 `enabled=0`（未处于 disabled 列表）；`org.lsposed.manager` 有运行进程，`me.jsonet.jshook` `stopped=false`。

| 包名 | 版本 | 清理前 stopped | 清理后（重启后）enabled / stopped | 结果 |
|---|---|---:|---|---|
| `com.luoren.injector` | 1.0.0 | true | 3 / true | disabled-user |
| `com.lockball.xposed` | 0.1.0 | true | 3 / true | disabled-user |
| `org.lsposed.manager` | 2.0.1 | false（有进程） | 3 / true | disabled-user |
| `org.lsposed.corepatch` | 1.0 | true | 3 / true | disabled-user |
| `me.jsonet.jshook` | 1.3.1 | false | 3 / true | disabled-user |
| `com.wengui.hook` | 0.5.4 | true | 3 / true | disabled-user |
| `top.hookvip.pro` | 4.1.7 | true | 3 / true | disabled-user |
| `com.tianshu.injector` | 2026.11.22 | true | 3 / true | disabled-user |
| `com.platinmods.injector` | 7.4.0 | true | 3 / true | disabled-user |

### 2.2 执行与验证

- 逐包执行 `adb -s PHONE_SERIAL shell am force-stop <pkg>`（9/9 rc=0）及 `adb -s PHONE_SERIAL shell pm disable-user --user 0 <pkg>`（9/9 rc=0，全部输出 `new state: disabled-user`）。
- 未执行 `pm uninstall`、`pm clear`，未修改系统关键包；原 3 个无关 disabled 包保持不变。
- 执行一次 `adb -s PHONE_SERIAL reboot`：13:35:01.799 发起，13:35:40.3 前达到 `sys.boot_completed=1`，耗时 38.5 s；重启后无密码锁屏用 `wm dismiss-keyguard` 正常解除（未尝试任何凭据）。
- 重启后复核：9 包全部 `installed=true / enabled=3 (disabled-user) / stopped=true`；`pm list packages -d` 同时包含 9 个目标包和原 3 个无关包；`ps -A` 无相关 hook 进程。
- 游戏冷启动成功：`am start -W -n com.ztgame.bob/com.unity3d.player.UnityPlayerActivity`，`Status: ok`、`LaunchState: COLD`、`TotalTime: 2813 ms`，前台聚焦 `com.ztgame.bob/com.unity3d.player.UnityPlayerActivity`，无注入悬浮窗或异常遮挡。
- 保持 9 包为 `disabled-user`。如需恢复，逐包执行（仅在用户明确要求时）：
  `adb -s PHONE_SERIAL shell pm enable <package>`
  对应 9 个包名同上表；恢复后可能需重启一次以重新加载相关模块。

## 3. 登录态、运行态版本与模式状态

- 启动后直接进入游戏大厅并保持测试账号登录态；打开游戏菜单 → `账号和设置` 可见切换用户界面与测试账号登录态（不记录昵称/UID/用户名）。
- base APK：`19.6.0(1960)`；账号和设置页底部版本号：`19.7.3(83001217)`。
- 模式选择页显示 `全部玩法`（当前可玩 15 个玩法），并有 `巨星大逃杀` 卡片；进入后大厅标题为 `巨星大逃杀`，子选项 `经典`、`百人竞技`。
- `百人竞技` 在周三 13:38 点击后显示：
  - `百人竞技每日18-次日1点开放`
  - `周末、节假日12-次日1点开放`
  - `开始比赛` 置灰；未尝试绕过，未进入百人队列。
- 选择 `经典` 后 `开始比赛` 亮起，入口当前可用；依用户最新指示直接进入经典模式做只读观察。
- 可选社交关注未执行：未在跟踪文件或文档中使用用户名；避免在未确认中文输入路径时引入额外账号操作。

## 4. 手机几何、视频与输入映射

- 设备/逻辑显示：
  - 原生竖屏 `wm size = Physical size: 1220x2712`，`density = 480`。
  - 游戏横屏 `dumpsys window displays`：`init=1220x2712`、`cur=2712x1220`、`app=2712x1220`、`mDisplayRotation=ROTATION_90`。
  - `dumpsys input`：`orientation=1`，`logicalFrame=[0,0,2712,1220]`，`physicalFrame=[0,0,2712,1220]`。
  - ADB 截图：`2712×1220`（横屏）。
- scrcpy 只读视频：`ScrcpySession(video=True, control=False)`，`control_socket_present=false`、`touch_input_sent=0`。
  - 视频头/解码帧：`2712×1224`，H.264，device_name `23078RKD5C`；scrcpy 3.3.4 在上下各加入 2 行编码填充。
  - 有效内容为视频行 `2..1221`（半开区间 `[2,1222)`），`顶部 padding=2`、`底部 padding=2`。
  - 视频→屏幕：`x_screen = x_video`，`y_screen = y_video - 2`；屏幕→视频：`y_video = y_screen + 2`。
  - 无需额外旋转：`quarter_turns_clockwise_to_screen = 0`。
  - 静态账号设置画面全分辨率 RGB 比对：原始 offset 0 的 MAE `6.3573`（p99 79）；offset 2 的 MAE `1.8971`（p99 17），为五个候选偏移中最佳；证实有效画面垂直偏移 2 行、X 轴 1:1。
- 输入映射：`adb shell input tap` 使用逻辑坐标 `2712×1220`，实测：
  - `(2594,68)` 打开右上菜单；
  - `(2525,685)` 打开 `账号和设置`；
  - `(1325,560)` 打开模式选择；
  - `(1467,905)` 点击 `百人竞技` 显示未开放提示；
  - `(1250,905)` 选择 `经典`；
  - `(1352,1022)` 成功开始比赛并进入匹配/对局。
- 未验证 scrcpy 触摸协议的手机输入映射（本轮始终 `control=False`）；不得把上述截图像素映射直接等同于 scrcpy 触摸坐标。

## 5. M6B HUD 分类器兼容性

- 检查对象：`ConservativeMatchStateClassifier(min_confidence=0.60)` 与 `MatchStateGate(max_age_ms=500)`。
- 离线输入：手机 ADB 截图 `1220×2712×3`（H×W）、scrcpy 原始解码帧 `1224×2712×3`、以及裁剪有效画面后的 `1220×2712×3`。
- 结果：
  - 分类器：`state=unknown`, `confidence=0.0`, `reason=unsupported_frame_geometry`；
  - 门禁：`allowed=false`, `state=unknown`, `confidence=0.0`, `reason=low_confidence`。
- 原因：M6B 固定要求 `1920×1080` 布局；手机为 `2712×1220`（宽高比与固定区域均不同）。
- 遵循 fail-closed：**未缩放为 1920×1080、未修改阈值、未放行门禁、未发送对局控制输入**。手机端 HUD 若要获得控制授权，需另建手机分辨率专用几何/特征标定与版本化测试，不属于本轮。

## 6. 只读真实对局基线（巨星大逃杀·经典）

### 6.1 队列与入场

- 13:38:39.563 选择 `经典`，13:38:51.090 点击 `开始比赛`；13:38:51.398 创建输入锁。此后无任何游戏输入。
- 13:38:52.729 截图显示 `巨星大逃杀 58/100 正在匹配中 00:01`。
- 录屏约 13:38:58.98（视频 10.0 s）显示 `100/100`、`游戏即将开始`、`全场最佳`；约 13:39:00.48（11.50 s）仍为 `加载中...`；约 13:39:00.73（11.75 s）首次出现真实 HUD。
- 对局前菜单/入场点击共 9 次，全部发生在输入锁之前；锁后 `menu-tap` 守卫检查返回 exit 2、`reason=inputs_locked`。`menu_inputs.jsonl` 锁后记录 0 条。

### 6.2 HUD 观测

- 画面特征：顶部左侧 `防护盾: 0` 与队友栏；右上 `FPS 71–72`、网络延迟约 31–78 ms、`剩余人数`、绿色边框安全区小地图、`观战人数: 0`；左下半透明摇杆圆盘，右下闪电与短横线按钮（均未触发）。
- 剩余人数截图序列：13:39:13 `100` → 13:39:53 `92` → 13:40:19 `68` → 13:40:43 `50` → 13:41:15 `24` → 13:42:11 `12`。
- 13:39:31 出现“您已经30秒未进行操作，请恢复活跃，不然可能会被判定挂机哦~”；未发送任何恢复操作。
- 13:40:19 出现危险区域提示及红色危险区；13:40:43 出现“只剩下50人”和复活倒计时提示；13:41:15、13:42:11 出现“可以复活了/立即复活”按钮；均未点击。
- HUD 至少从约 13:39:00.7 持续可见到 13:42:11.2（≥190.5 s）；13:43:19.420 截图显示结算覆盖层。
- 结算可见文字：`表现不错！再接再厉`、`第4名`、`点击屏幕继续`。未在结算覆盖层发送任何输入，因此未继续到段位/技巧评级明细；本轮**未观测到可确认的段位积分或技巧评级变化**，不推断为 +0 或其它数值。
- 录像仅覆盖前 100.601 s（13:38:48.978–13:40:29.579）：包含大厅、队列、加载、HUD 和早期对局；结算由 13:43:19 截图记录，不在该 H.264 内。

### 6.3 输入与清理审计

- 对局内输入：**0**（无 down/move/up、无 split/spit/feed/攻击、无按钮点击、无 scrcpy control socket）。
- 录像统计：2942 包 = 1 config + 2941 帧；keyframe 5；PTS 重复 0、回退 0；读取错误 0；session/controller 清理正常；`read_only_video=true`、`touch_input_sent=0`。
- `artifacts/m6f/classic_menu/lock_guard_check.json`：exit 2，`status=blocked`，`reason=inputs_locked`。
- 结束后无 scrcpy 进程残留；手机仍保持游戏前台（结算覆盖层，零输入），账号/登录态保持可用。
- 原始截图、H264、日志仅保存在 ignored `artifacts/m6f/`，未纳入提交。

## 7. 证据索引（全部 ignored）

- 清理前/后：`artifacts/m6f/phone_inventory_before.json`、`hook_disable_log.json`、`phone_inventory_after.json`
- 截图：`02_game_launch.png`、`04_account_settings.png`、`06_mode_selector_phone.png`、`07_all_modes_phone.png`、`08_bairen_lobby_phone.png`、`09_bairen_status_phone.png`、`10_classic_lobby_phone.png`
- 映射：`artifacts/m6f/scrcpy_probe2/mapping_check.json`、`adb_during_record.png`、`nearest_frame.png`
- HUD 兼容性：`artifacts/m6f/hud_geometry_check.json`
- 输入审计：`artifacts/m6f/menu/menu_inputs.jsonl`、`artifacts/m6f/classic_menu/menu_inputs.jsonl`、`input_lock.json`、`lock_guard_check.json`
- 对局观察：`artifacts/m6f/classic_observe/classic_capture_summary.json`、`video_timeline.json`、`match_mapping_check.json`、`contact_sheet.jpg`、`transition_sheet.jpg`、`00_after_start.png` 至 `08_after_wait.png`
- 汇总：`artifacts/m6f/m6f_summary.json`

## 8. 测试与交付校验

- 未新增/修改运行时代码；新手机 profile 与工作流文档为本次交付。
- 计划校验：`pytest tests/device -o addopts="" -q`、`ruff check src tools tests`、`git diff --check`、脱敏 grep（手机序列号、已知昵称/UID/用户名不得出现在 tracked 文件）。
- 原始媒体/个人标识不入库；`ops/local/worker-report.md` 仅保留本地汇报并记录提交 SHA。

## 9. 下一步（18:00 后百人复跑）

1. 18:00 后在手机 `巨星大逃杀` 大厅点击 `百人竞技`，截图确认开放提示消失/按钮亮起、开放时段原文与队列状态；未成局前保持零对局输入。
2. 成局后仍使用 `ScrcpySession(video=True, control=False)` 只读采集 H.264、ADB 截图/时间线；记录实际 HUD 几何、帧率、队列、复活/危险区/结算。
3. 任何手机受控移动前，必须先完成手机 `2712×1220` 专用 HUD 分类/门禁标定并取得高置信 `IN_MATCH_HUD`；在此之前不得发送 down/move/up，也不得缩放套用模拟器 1920×1080 阈值。
4. 若后续另卡授权手机基础移动试跑，先设计并验证手机坐标安全区、scrcpy/ADB 触摸映射、`stop_all` 释放路径，再最多执行 3 次短动作，每次动作前及 hold 中复查新鲜 HUD。
