# M7C — 自由移动场景下的摇杆字段差分标定与直写复测

## 1. 结果摘要

- 环境：`QiuQiuCleanE0`（emulator-5556，Android 9/API 28，1920×1080 横屏，运行态 `19.7.3(83001217)`，基座 `19.6.0(1960)`）；宿主 `Ld9BoxHeadless.exe` PID `54880`，游戏 `com.ztgame.bob` PID `2634`。仅训练营教学；未匹配、未真实对局、未操作手机/hook、未改设置/账号。
- 从三角侧合失败页正常“返回”技战室；基础技巧区只有 `中吐集球 / 吐孢子分身 / 交叉吐集球`，**无独立基础移动教学**。选用已验证可移动的 `吐孢子分身` 教学，关闭 01:10 教学视频后进入活动步骤1“滑动屏幕任意区域均可移动球体”（0/3，02:57）。
- **差分找到真正摇杆向量：`anchor+0x3C` = X、`anchor+0x40` = Y（两个 float32）**，同样向量同时出现在 `+0x50/+0x54`、`+0x5C/+0x60` 两组副本；**`anchor+0x38` 原生触摸全程恒 0，不是摇杆**。M7A 把 x 写到 `+0x38`、y 写到 `+0x3C`（把真正的 x 写成 0），因此自然无位移；`+0x38` 单次写 0.5 后 250ms 也未被帧循环清 0/改写，说明它本就不是实时摇杆字段。
- 原生触摸阳性对照（2 次，仅诊断）：
  - `(500,800)→(650,800)`（右 150px，700ms）：`+0x3C/+0x50/+0x5C=+0.329442`，`+0x40/+0x54/+0x60=0`；self_x 持续变化、self_y 不变、radius=750；教学由步骤1推进到步骤2；球在松手后继续移动并最终停在 `self_x≈-97.5`。
  - `(500,800)→(500,650)`（上 150px，600ms）：`+0x3C/+0x50/+0x5C→≈0`，`+0x40/+0x54/+0x60=+0.329218`；self_y 从 -50 变为 -53.067（采样窗口内），self_x 稳定，radius=750；球继续上移并最终停在 `self_y≈-97.7`。
- **直写复测成功（仅 1 个候选）**：对 `+0x3C/+0x40` 写等效 `(0.5,0)`，500ms、约 20ms 重写 23 次，`self_x` 从 -50.0→-50.0424（Δ=-0.0424，采样内），`self_y`/radius 不变；教学从步骤1推进到步骤2；finally 恢复原值 `(0,0)` 首次读回验证成功。最终 live 向量 `+0x3C/+0x40=(0,0)`、`+0x50/+0x54=(0,0)`，球稳定停在 `(-50.45,-50,750)`（3 次间隔 1s 读取不变）。

## 2. 场景导航与安全边界

- 起始三角侧合活动页自然倒计时到 00:00 失败 → 失败页仅点“返回” `(1180,960)` 回技战室；无独立移动教学，选择 `吐孢子分身`（`(410,380)`）→“开始训练”`(1320,985)` → 关闭视频按钮 `(1700,118)` → 活动步骤1。
- 每个失败/超时只点“再玩一次”`(750,960)` 重开当前吐孢子分身教学；未退出游戏/教学到桌面，未进入匹配/真实对局，未点吐孢子/分身/攻击按钮。
- 原生触摸仅 2 次（右、上方向对照），由 scrcpy control pointer1 发出，ScrcpyTouchController 完成后 `active_pointers_after=[]`、`cleanup_errors=[]`。**观察到的游戏语义**：UP 后触摸 UI 消失，但内存摇杆向量 `+0x3C/+0x40` 不自动归零、球沿最后方向继续移动（需停球/重开）；因此“重开教学”把 6 个向量字段恢复 0（`+0x5C` 恢复默认 1.0）、self 重置 `(-50,-50,750)`。后续直写测试用 finally 恢复 `(0,0)` 才立即停止球，最终无残留输入。
- 无设置修改、无账号/昵称/UID 入库；原始截图/采样只在 ignored `artifacts/m7c/`。

## 3. 工具与测试

- 新增 `tools/device_probe/ld9_joystick_calibrate.py`：
  - `touch-diff`：`ScrcpySession(video=False, control=True)` + `ScrcpyTouchController` 发一次原生触摸；后台线程按约 10ms 间隔只读采集 `anchor-0x100..anchor+0x500`（0x600 字节）与 `self_base-0x40..+0x180`（0x1C0 字节）；记录 down/move/hold/up/post 时间线与 before/during/after 截图；纯函数 `analyze_samples()` 按 4 字节 word 对 baseline/down/hold/post 做众数差分并输出已知字段和 top changed。
  - `analyze`：离线重分析已保存 capture JSON。
- 扩展 `tools/device_probe/ld9_internal_control.py`：
  - `pulse_joystick` 采样新增 `joystick_x/y` 中间读回（M7A 缺项）。
  - `probe` 子命令：单次写 `(0.5,0)` 到旧 `+0x38/+0x3C`、不再重写，5–50ms 间隔读回 50–1000ms，finally 归零并读回；报告 overwritten/first_change_ms/时间线。
  - `pulse-candidate`：只允许差分验证候选偏移 `{0x3C, 0x50, 0x5C}`，等效幅度 ≤0.6、时长 ≤500ms、约 20ms 重写、先记录原始 8 字节（要求为 0）、finally 恢复原值并读回验证；不写其它字段。
- 测试：`tests/device/test_ld9_joystick_calibrate.py`（3 项：phase 边界、瞬态/持续字段差分、known 字段保留）；`tests/device/test_ld9_internal_control.py` 新增 probe×3、candidate×3 等，累计 26 项 M7A/M7C 相关离线测试（伪内存，不访问真实进程）。
- 扫描安全：沿用 M7A 普通可写区扫描（排除不可读 WRITECOMBINE/NOCACHE/GUARD）；候选复测前两次预扫描在 `0xa1ce0000` 遇瞬时 `ReadProcessMemory err=299` 并在重试后 fail-closed 退出（**未写任何内存**）；随后 fresh rescan 成功（该 region 0x8c0000 单独按 4MB/64KB/4KB 读取 0 失败），最终直写复测成功。

## 4. 原生触摸差分表（活动吐孢子分身教学）

| 项 | Touch1 右拖 `(500,800)→(650,800)` | Touch2 上拖 `(500,800)→(500,650)` |
|---|---|---|
| 开始/采集 | 15:48:07；样本 324 个，~10ms（末 t=3230.6ms） | 15:49:37；样本 278 个，~10ms（末 t=2731.4ms） |
| 时间线 ms | down 900.0 → move 980.3 → up 1681.2 → end 2281.5 | down 714.2 → move 795.0 → up 1395.8 → end 1896.3 |
| 保持时长 | 700ms | 600ms |
| `+0x38` 基线/按下/保持/释放后 | 0 / 0 / 0 / 0 | 0 / 0 / 0 / 0 |
| `+0x3C`（真 X） | 0 → **+0.329442**（t≈1010.8ms 起，20.5ms 后） | 原 +0.329442 → **≈-2.26e-7**（t≈820.9ms 起，25.9ms 后） |
| `+0x40`（真 Y） | 0 / 0 / 0 / 0（未变） | 0 → **+0.329218**（t≈820.9ms 起） |
| `+0x50/+0x54` | 0→+0.329442 / 0→0 | ≈0 / 0→+0.329218 |
| `+0x5C/+0x60` | 1.0→+0.329442 / 0→0 | ≈0 / 0→+0.329218 |
| self_x | -50.0 →（hold 末 -50.063）→ post 末 -52.958；约 15:49:27 到 ≈-97.5 后停止 | baseline≈-97.6 基本不变（-97.608→-97.55） |
| self_y | -50.0 全程不变 | -50.0 → hold 最低 -50.53 → post 末 **-53.067**；约 15:50:39 到 ≈-97.7 |
| radius | 750.0 不变 | 750.0 不变 |
| 视觉旁证 | before/during/after 截图：步骤1→步骤2，背景位移、球持续移动 | during/after 截图：步骤2仍可移动，球上移、步骤未变 |
| active pointers after | []（清理无错误） | []（清理无错误） |

- 归一化：右拖 150px 得 0.329442 → 半径 ≈455.3px；上拖 150px 得 0.329218 → 半径 ≈455.6px。即摇杆向量约 = 屏幕拖动像素 / 455.4px；屏幕 +X → 内部 X 正；屏幕向上（ΔY=-150）→ 内部 Y 正（屏幕 Y 负对应内部 Y 正）。内部 +X/+Y 都对应 self_x/self_y **减小**（世界坐标方向）。
- 3 组副本（`+0x3C/+0x40`、`+0x50/+0x54`、`+0x5C/+0x60`）在两次原生触摸中数值同步；主对 `+0x3C/+0x40` 被直接写后游戏也把 `+0x5C` 更新为 0.5，说明这些字段参与输入/方向同步，但本任务只直写主对，未直写副本（候选只用 1 个，符合最多 2 个）。

## 5. `+0x38` 不重写直写 probe 时间线

- 15:52:18，活动步骤1（0/3，02:17）；`write_count=1`、写耗时 0.0222ms；`immediate_readback=(0.5,0)`；10ms 间隔采样 250ms（42 个样点，最大采样间隔 10.56ms）。
- 全部 42 点（t=0..250ms）均为 `(0.5,0)`，`overwritten=false`、`first_change_ms=null`；无帧循环清 0/改写。
- before/after self `(-50,-50,750)` 不变（`after_delta dx=dy=d_radius=0`）；finally 写零读回 `(0,0)` 一次成功。
- 结论：`+0x38` 不是实时摇杆字段；它只是被 M7A 误写的普通/缓存字段（游戏未触碰，也不影响移动）。M7A 负结果主因是偏移错位，不是三角侧合锁位或覆盖。

## 6. 候选 `+0x3C/+0x40` 直写复测

- 时间 15:54:50；活动步骤1（0/3，02:57）；写前 `original_value=(0,0)`；目标等效 `(0.5,0)`；500ms、样本 20ms（24 点）、约 20ms 重写 23 次（首写 t=0.03ms、末写 t=480.66ms）；写延迟 p50 `0.0758ms`、max `0.1448ms`。
- 候选字段读回：保持阶段样点 `(0.5,0)`；`self` 从 `(-50,-50,750)` → `(-50.0424,-50,750)`，`peak_abs_dx=0.0424`、`peak_abs_dy=0`、`d_radius=0`。
- 画面/状态：after 截图（15:54:51）由“滑动屏幕任意区域均可移动球体”切换到“向对方连续点击吐孢子按钮，吐出孢子诱惑对方”，与原生触摸步骤1→步骤2一致；球心像素 before `(959,539)`→after `(960,539)`（相机跟随下 1px 量化，坐标位移为定量证据）。
- finally 恢复原值：`restore_verified=true`、`restore_readback=(0,0)`、`restore_attempts=1`；仅写 offset `0x3C` 的 8 字节（+0x3C/+0x40），未写其它字段。
- 收尾状态（15:55:09）：`+0x3C/+0x40=(0,0)`、`+0x50/+0x54=(0,0)`、`+0x5C=0.5`（游戏侧同步值，非实时摇杆）、self=`(-50.45,-50,750)`，连续 3 次间隔 1s 读取完全不变，球静止，无残留输入；教学仍在活动步骤2（02:14，0/3）。

## 7. 结论与后续

- **确认**：LDP9 当前版本（运行态 19.7.3）真实摇杆 float32 对为 `anchor+0x3C`（X）与 `anchor+0x40`（Y），三组副本同步；原生触摸按约 `px/455.4` 归一化，屏幕 +X→X正、屏幕上→Y正；内部 +X/+Y→self_x/self_y 减小。
- **直写有效**：`(0.5,0)` 500ms 使 self_x 下降 0.0424 并触发教学步骤推进；恢复 `(0,0)` 后球停止。
- **游戏输入语义**：原生触摸 UP 后摇杆向量不自动归零、球沿最后方向继续移动（非 scrcpy 指针残留；指针已释放），需停球/重开清向量。直写控制必须在 finally 显式写 `(0,0)` 并读回——本轮已验证 restore 后球立即停。
- **下一步（M7B/后续）**：以 `+0x3C/+0x40` 作为摇杆直控候选，先做只读函数交叉引用确认消费点；再评估直接调用/触发吐球、分身函数；视觉仍只做安全门/旁证。三角侧合 M7A 结论重写为“偏移错位”；可另做副本 `+0x50` 的对照（本轮未需要）。保持 `QiuQiuCleanE0` 运行供只读探测；不改设置/账号。
- **合并后修正（lead）**：`ld9_internal_control.py` 的默认主对常量由旧 `0x38` 改为 `0x3C`（`JOYSTICK_Y_OFFSET=0x40`），`pulse`/`probe` 默认写入真实的 `+0x3C/+0x40`；旧 `+0x38` 仅保留在 M7A 负结果记录与校准差分分析字段中。新增回归测试锁定主对偏移。

## 8. 证据（ignored `artifacts/m7c/`）

- `touch1_plus_x_capture.json`、`touch1_plus_x_analysis.json`、`touch1_plus_x_before.png`、`touch1_plus_x_during.png`、`touch1_plus_x_after_release.png`
- `touch2_up_y_capture.json`、`touch2_up_y_analysis.json`、`touch2_up_y_before.png`、`touch2_up_y_during.png`、`touch2_up_y_after_release.png`
- `probe_legacy_38.json`（+0x38 时间线）、`candidate_primary_3c.json`（直写复测）、`writes_candidate.jsonl`、`candidate_reports.jsonl`
- 场景/边界截图：`00_start.png`、`02_failure.png`、`03_room_after_return.png`、`04_room_top.png`、`05_selected_spore_split.png`、`07_interactive_ready.png`、`09_replay_ready.png`、`14_replay_after_touch2.png`、`23_replay_ready_candidate.png`、`24_after_candidate_primary.png`、`25_final_state.png`
- `menu/menu_inputs.jsonl`（仅菜单/再玩一次/返回点击）

## 9. 验证

- `pytest tests/device/test_ld9_internal_control.py tests/device/test_ld9_joystick_calibrate.py -o addopts="" -q`、全量 `pytest tests/device -o addopts="" -q`、`ruff check src tools tests`、`py_compile`、YAML、`git diff --check`、敏感扫描见 worker-report。
