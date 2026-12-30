# M6I — 手机经典模式 HUD 门禁基础移动/停止试跑

## 1. 结果摘要

- 工作树：`D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `5fd8e95`（含 M6G/M6H）。
- 设备：物理 Android 15 / SDK 35 手机；横屏逻辑与 ADB 截图 `2712×1220`、`ROTATION_90`；scrcpy 3.3.4 视频头/原帧 `2712×1224`，有效行 `[2,1222)`。文档不记录手机序列号、昵称、UID、用户名或凭据。
- **设置只读核查**：按用户补充要求，在输入前通过游戏 UI 只读记录操作/游戏/画面设置，未修改任何设置；`左半屏摇杆`、`仅表现`、`抬起分身`、`摇杆防误触关闭`、`分身阻尼开启`、`合球动画 0`、`摇杆灵敏度 0%`、`摇杆响应速度 0%`、`帧率 高`、`画面品质 高/分辨率 标准/抗锯齿 关闭`。当前版本未见独立“摇杆大小”滑块；截图量取常驻显示基座半径约 150px、摇杆帽半径约 79px。
- **scrcpy 触摸映射已实测修正**：scrcpy-server 3.3.4 要求触控消息的 `screen_width/screen_height` 等于视频头 `2712×1224`，而非有效画面 `2712×1220`。新增视频坐标适配层后，pointer0 的 DOWN/UP 均被系统接收，菜单点击 `(2615,68)` 成功打开顶部菜单并确认无指针残留。
- **实现**：新增 `tools/device_probe/phone_classic_control.py`（touch-test + run）、`tests/device/test_phone_classic_control.py`（3 项纯逻辑测试）、本文件及新 profile；未修改 M6G/M6H 门禁语义。
- **真实对局**：2026-12-30 14:45:05 进入 `巨星大逃杀·经典`，14:45:06 锁定菜单输入；14:45:23 离线确认高置信新鲜 HUD（`in_match_hud`, conf `0.7387`）。对局内共执行 **3 次 pointer0 基础移动尝试**（down3/move3/up3），split/spit/feed/attack/按钮均 0，每次 `stop_all()`、最终 active pointers 空、无 scrcpy 残留。
- **实际结果与关键失败边界**：
  - `run1` 角色存活：门禁 9/9 通过；动态摇杆出现且摇杆帽向右偏移约 196px，静态世界特征在释放后相对屏幕左移约 24px，**证明向右实际位移约 24px**；但画面变化率 `0.0734/0.0728 < 0.20`，M6H 保守停止。这是位移指标在稀疏开局的假阴性，不是摇杆未生效。
  - 两次运行之间（14:45:47 仍存活，约 14:46:05 已见复活倒计时 00:10）角色被淘汰；`run2` 在“复活倒计时/可复活”覆盖层期间发送了剩余 2 次输入。M6G 仍判 `IN_MATCH_HUD`（16/16 allowed，conf `0.740–0.742`），**这是门禁覆盖层缺口**；但固定摇杆帽始终在 idle 中心，未出现动态摇杆，不能把 `completed_max_attempts` 或高变化率 `0.258/0.309/0.391/0.393` 当作角色位移。
  - 结算：`第20名`、`表现不错！再接再厉`；后续通行证摘要 `15级 75/100`、`你超越了98人`、奖励 `+1/+3/+8`。未观察到可确认的段位积分/星级变化，不推断为 0 或其它值。

## 2. 手机状态与只读设置

- 开始前与结束后：9 个第三方注入/hook 包均在 `pm list packages -d` 且无相关进程；测试小号保持登录，未切换账号、未输入凭据、未截登录表单。
- 设置目录：大厅右上菜单 → `账号和设置` → `游戏设置` / `操作设置`（全部只读，无勾选/滑块/输入变化）。截图仅保存在 ignored `artifacts/m6i/`，滚动使用 ADB swipe，无对局输入。
- 关键值：
  - **操作**：默认方案；摇杆区域=左半屏摇杆；摇杆常驻=仅表现；分身触发=抬起分身；快捷技巧=开；摇杆防误触=关；分身阻尼=开；合球动画=0；摇杆灵敏度=0%；摇杆响应速度=0%；箭头跟随摇杆=关；测试版虚拟游标=开（全模式勾选）。
  - **游戏/画面**：帧率=高；画面品质=高；分辨率=标准；抗锯齿=关；长按孢子键连续喷射=开；边缘线辅助=开；语音=开；允许观战留言=开。
  - **摇杆大小**：设置页未见独立滑块；从 `match_wait/wait_02.png` 量取常驻显示基座外半径约 149–154px（中心约 `(459,1009)`，直径约 300px）、白色摇杆帽半径约 79px（直径约 158px）。这只是渲染尺寸，不等同功能命中区域。

## 3. scrcpy 触摸映射校准与修复

- 初始错误：`PhoneVideoTouchController` 之前直接用有效屏幕尺寸 `2712×1220` 作为触控消息 `screen_width/height`，并立即关闭 session。Android 日志显示仅首条 DOWN 被注入、UP 未被 server 处理，InputDispatcher 残留 pointer0，后续 DOWN 报 `addTouchingPointers ... already in ...`。
- 根因（scrcpy 3.3.4 源码核对）：`PositionMapper.map()` 要求 `position.getScreenSize() == videoSize`（`2712×1224`）；尺寸不匹配会静默返回 null，后续 UP/事件被丢弃。并且关闭 session/杀掉 server 前必须给 server 时间读取并注入 UP。
- 修复：
  - `PhoneVideoTouchController` 用视频头尺寸初始化 `ScrcpyTouchController`，把 M6H 的 `2712×1220` 有效坐标按 `video_x=round(x*2712/2712), video_y=round(y*1224/1220)` 映射到视频消息坐标。
  - touch-test 在 UP 后等待至少 350–500ms 再关闭；session cleanup 前也保留等待窗口，降低系统残留 pointer 风险。
  - 首次残留已用匹配的 pointer0 UP 清除；未重启、未改系统设置。
- 验证：大厅菜单 tap `(2615,68)` 的 DOWN/UP 同时出现在系统日志，截图 `08_after_menu_open.png` 显示菜单打开；`active_pointer_ids_after=[]`、session cleanup issues 空。报告：`artifacts/m6i/touch_menu_video/menu_open_touch.json`。
- 注意：有效画面到视频帧的视觉映射仍是 `y_video=y_screen+2`；触控消息采用视频像素空间由 server 再映射回逻辑显示。两者不能混用尺寸。

## 4. 设备侧 CLI 与安全边界

- `tools/device_probe/phone_classic_control.py`：
  - `touch-test`：仅单次 pointer0 tap + UP + 等待释放，写忽略报告，做跑前映射校准。
  - `run`：`ScrcpySession(video=True, control=True)`；`PhoneLiveFrameProvider` 读原始 2712×1224 H.264、显式 PTS、`AlignedMonotonicClock`、仅 keyframe 后解码；`PhoneMatchStateGateSource` → M6H `run_phone_basic_control` → `ScrcpyPhoneTouchBackend`。
  - 无按钮/split/spit/feed/attack API；只有 pointer0 down/move/up/stop_all；默认最多 3 次、hold300、安全区 `(1356,878)→(1844,878)` 可 CLI 覆盖为 M6H 安全区内配置。
  - 每次 gate 结果写 `gate_checks.jsonl`；关键阶段保存有效画面 PNG；H.264/packets/controls 报告均在 ignored artifact 目录。
  - 修复 `av.VideoCodecContext` 无 `close()` 的清理告警：只关闭文件句柄并释放引用。
- 纯逻辑测试：`tests/device/test_phone_classic_control.py` 覆盖视频坐标映射、越界拒绝、错误几何拒绝与委托顺序；`tests/device` 共 **214 passed**，`ruff` 通过。

## 5. 第一次受控移动（run1，角色存活）

- 配置：start `(1356,878)` → end `(1844,878)`，dx=`+488`, dy=`0`，方向 `0°`（右），拖拽长度占屏宽 `17.99%`；请求 hold300ms，实际 move→up `499.9ms`（多出的约 200ms 为多次新鲜 HUD gate 读取/处理开销），max_attempts=3。
- 门禁：9 次检查全部 `allowed=true`、`in_match_hud`；conf `0.73384–0.735758`；frame age 最大 `53.88ms`（≤500）；raw 2712×1224 裁剪生效。
- 输入与释放：down → move → up 各 1 次；`stop_all_calls=1`，active pointers 空，无 cleanup error。
- 摇杆响应：
  - 触点起点 `x=1356` 位于左半屏/右半屏分界；动态摇杆在触点处出现，活跃摇杆帽中心 `(1551.9,876.0)`，相对触点偏移约 `(+195.9,-2.0)px`，向右约 196px；说明拖拽 488px 超过最大行程并饱和，输入真实生效。
  - 常驻 idle 摇杆帽中心 `(458.8,1008.4)`；释放后恢复。
- 位移证据：静态灰色尖刺模板匹配（±70px 搜索，相关>0.99）：
  - before_move 相对 before_down：`(0,0)px`
  - before_up：`(-3,0)px`
  - post_release：`(-24,0)px`
  背景相对屏幕左移约 24px，对应角色向右实际位移约 24px（屏幕像素近似，不是游戏世界单位）。
- 失败/停止归因：M6H `phone_playfield_change_ratio` before_up=`0.073388`、after_release=`0.072792`，低于默认 `0.20`，runner 返回 `stopped_no_visible_displacement` 并停止，没有继续第 2/3 次。设置“左半屏摇杆”没有阻止分界处动态摇杆；“灵敏度0%/响应速度0%”也未阻止本次位移。真正问题是稀疏开局画面的全局像素变化率对实际 24px 位移不敏感，属于指标假阴性，需后续联合动态摇杆帽/静态特征位移证据标定。

## 6. 复活覆盖层误放行（run2，角色已淘汰）

- 时间线：14:45:47.849 ADB 截图仍显示存活；约 14:46:05.4 的 `run2` 预检帧已显示 `复活倒计时 00:10`、`再过2分11秒后死亡，将不能复活`；淘汰发生在两次 runner 之间约 10s 的无输入窗口，具体吞噬者未从视频确认。
- `run2` 配置：start `(900,700)` → end `(1100,700)`，dx=`+200`, dy=`0`，方向 `0°`，屏宽归一化 `7.37%`；max_attempts=2，hold300，实际 move→up `502.7ms` / `500.8ms`。
- M6G 结果：16/16 `allowed=true`，`in_match_hud`，conf `0.740391–0.74213`，frame age 最大 `49.97ms`；M6G 未把“复活倒计时/可复活”覆盖层归入 `RESULT_OR_OVERLAY`，故 M6H 发送了 2 次输入。
- 实际效果：`run2` 所有关键帧中固定摇杆帽中心始终约 `(459.0,1008.8)`，无动态摇杆/无偏移；死亡后指针输入不驱动角色。变化率 `0.258/0.309`、`0.391/0.393` 高于阈值，但来自死亡/观战场景变化，不是位移。
- 结论：`completed_max_attempts` 是门禁层结果，不代表控制成功；这 2 次尝试必须记录为“死后无效输入/门禁缺口”。本轮已用满 3 次尝试额度，未再开新局追加输入。下一卡应先在上游门禁加入复活倒计时/可复活/观战覆盖层阻断，并用本轮 `run2` 帧做回归，再继续真机控制。

## 7. 存活、结算与段位

- 14:47:21 左右结算覆盖层：`表现不错！再接再厉`、`第20名`。
- 结算继续（新目录 `artifacts/m6i/post_menu/` 单独审计，全部为继续/下一步/退出观战菜单点击）：通行证摘要 `15级 75/100`、`完成5局比赛 当前进度 2/5`；摘要页 `你超越了98人`、本局奖励 `+1/+3/+8`；随后退出观战回到 `巨星大逃杀·经典` 大厅。
- 未观察到明确段位积分/星级变化字段，记录为 `unknown_not_visible`，不推断增删值。
- 对局内输入总计：pointer0 down3/move3/up3；split/spit/feed/attack=0；对局内按钮=0；stop_all 各 runner 1 次；最终 active pointers 空；两轮 gate 无 blocked/stale/低置信/异常（但存在上述复活覆盖层误放行与位移指标假阴性）。

## 8. 清理与校验

- 结束后 scrcpy 进程 0，无后台抓取；手机停在经典大厅；9 个 hook 包仍 `disabled-user` 且无相关进程；14:46 之后 logcat 无 InputDispatcher pointer 残留/协议错误。
- 未修改游戏设置、未切换账号、未卸载/改 hook 包；原始截图/视频/日志/个人标识仅留 ignored `artifacts/m6i/`。
- `pytest tests/device -o addopts="" -q`：**214 passed**；`ruff check tools/device_probe/phone_classic_control.py tests/device/test_phone_classic_control.py` 通过（全仓 `ruff check src tools tests` 见 worker-report）；YAML 解析、`git diff --check`、敏感信息扫描通过。

## 9. 证据索引（均 ignored）

- 设置：`artifacts/m6i/10_game_settings.png`、`11_operation_settings.png`、`13..19_*.png`
- 映射：`artifacts/m6i/touch_menu_video/menu_open_touch.json`、`08_after_menu_open.png`、`touch_tab_bairen2/`
- 菜单输入锁：`artifacts/m6i/classic_menu/input_lock.json`、`menu_inputs.jsonl`
- runner：`artifacts/m6i/run1/control_report.json` + `gate_checks.jsonl` + `frames/`；`artifacts/m6i/run2/...`
- 关键帧：`run1/frames/004_attempt_1_before_up_allowed.png`、`005_attempt_1_post_release_allowed.png`、`run2/frames/001_preflight_allowed.png`、`004_attempt_1_before_up_allowed.png`、`post/01_after_moves.png`、`post/obs_06.png`
- 量测派生：`artifacts/m6i/analysis_summary.json`、`joystick_crop.png`、`run1_active_joystick.png`、`run1_left_crops.png`、`run1_contact.jpg`、`run2_contact.jpg`
- 结算/大厅：`artifacts/m6i/22_after_result_continue.png`、`23_after_pass_next.png`、`24_after_exit_post.png`、`post_menu/menu_inputs.jsonl`

## 10. 未知与下一步

- **P0 门禁缺口**：复活倒计时/可复活/死亡观战覆盖层仍被判为 HUD 并放行；必须先阻断并回归测试，任何此类覆盖层必须 `stop_all()` 且禁止输入。
- **P1 位移证据**：`visible_change_threshold=0.20` 在稀疏开局对真实移动假阴性；需结合动态摇杆帽位移/静态世界特征位移/存活状态，重新标定手机基础移动停止条件。
- **P1 时序**：实际 hold 约 500ms 而非配置 300ms（gate 轮询/处理开销）；后续需要明确动作时序预算与测量，而不是把配置值当成实际保持时间。
- **未知**：摇杆帽最大行程/渲染半径只在本局/当前皮肤测得；独立“摇杆大小”设置未找到；3 次尝试中只有 1 次存活真实位移；淘汰具体吞噬事件与段位积分变化不可确认。
