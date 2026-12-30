# M6I — 手机经典模式 HUD 门禁基础移动/停止试跑

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。独占物理手机（ADB serial 私聊；禁止碰模拟器? 本轮只手机）；**用户授权手机测试小号进入普通巨逃经典模式并关闭影响测试的模块**。只允许基础移动/停止，**禁止 split/spit/merge/attack、盲目按钮、真实对局未验证动作**。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6F 已可逆禁用 9 个手机 hook 包并标定手机几何：逻辑/ADB 2712×1220 ROTATION_90，scrcpy 原帧 2712×1224（有效 rows 2..1222，y_screen=y_video-2），已在手机 `巨星大逃杀·经典` 100 人局只读观察到第 4 名。M6G 手机 HUD gate（2941 帧：HUD 2649/2649、非 HUD 误报 HUD 0）和 M6H 手机 HUD-gated 基础控制 runner（fake 测试）已合并 main；现在做首次手机经典模式受控移动/停止。

## 目标

1. 检查手机状态（9 个 hook 包仍 disabled-user/无相关进程、游戏/测试小号登录态、当前页面可能在结算层）；允许菜单点击/结算继续/返回大厅，但记录菜单输入审计。确认 `巨星大逃杀 → 经典` 可进入（用户指定经典模式，不等百人）。
2. 使用 **M6G `PhoneMatchStateClassifier`/`PhoneMatchStateGate` + M6H `run_phone_basic_control`/`ScrcpyPhoneTouchBackend`** 实现/调用手机 CLI runner（可新写 `tools/device_probe/phone_classic_control.py` 或等价；不修改 M6H 门禁语义）：
   - 用 `ScrcpySession(video=True, control=True)` 获取最新原始 2712×1224 视频帧/外源时间戳与本地单调时钟；先验证/确认 scrcpy 触摸坐标系在手机横屏 ROTATION_90 下的映射（可在进入对局前对安全区域/菜单做必要校准，或先证明 `ScrcpyTouchController` 坐标与服务端一致；若无法确认映射，停手并报告，不盲发）。
   - 入场前/结算/加载/未知帧禁止输入；进入对局后预检连续高置信新鲜 `IN_MATCH_HUD`（age≤500ms，conf≥0.60），才允许最多 3 次短移动：默认安全区 `(1356,878)→(1844,878)` hold 300ms（或 M6H 配置，避开 HUD/按钮），pointer0 only；每次 down/move/up 前与 hold 中复查 gate，blocked/result/loading/unknown/stale/future/低置信/异常立即 `stop_all()` 并中止；每次移动后观察 `phone_playfield_change_ratio`/画面变化；无可见变化即停；全部触点释放。
   - 禁止任何 split/spit/merge/attack/按钮点击/未验证动作；记录真实 HUD gate 结果、触点坐标/时间线、可见变化、存活/结算第几名/段位或技巧评级（如可见，不猜）、cleanup。
3. 证据/交付：
   - ignored `artifacts/m6i/`：H264/帧、gate 时间线、输入审计（down/move/up 次数/坐标/0 button/0 split/spit）、门禁 block/拒绝、清理证据、结算截图索引。
   - 更新/新建手机 profile `knowledge/profiles/phone-test-19.6.0-m6i-control.yaml`（只写实际验证坐标/移动/门禁结果；未验证保持空/unknown，不覆盖 M6F profile；不写序列号/昵称/UID）；更新 `docs/workstreams/m6i-phone-classic-control.md`；新增无设备/纯逻辑测试若需；保持 tests/device 171+ 通过；ruff 通过。
   - 结束关闭 scrcpy/清理触点；若手机停在结算层可保留显示但不留后台抓取；不要禁用新的无关系统服务、不要卸载/改账号数据。
4. 账号保活：不要输入/记录用户名/密码；若测试账号仍登录可用，不切换账号。

## 验收

- 手机经典模式内仅发生有限 HUD 门禁保护的基础移动/停止；任何 blocked/异常停止释放；无 split/spit/feed/attack/按钮；有实际位移/门禁/存活/结算证据或明确卡点。
- 不提交原始媒体/个人标识；测试/lint 通过并本地提交。
