# M3S — 连续脚本补齐三角侧合/旋转合球（训练营）

## 1. 结果摘要

- 环境：`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 1920×1080 横屏 / 运行态 `19.7.3(83001217)`）；仅训练营技战室教学；未进入真实对局、未触碰手机/hook。
- 新增 `tools/device_probe/training_tutorial_runner.py`：连续运行三角侧合/旋转合球，脚本内完成截图→队友/球团/叶状球数识别→下一动作，不再需要人工在步骤间停顿；新增 `tools/device_probe/assets/teammate_handshake_gray.b64`（50×42 灰度握手图标模板）和 `tests/device/test_training_tutorial_runner.py`（4 项离线测试）。
- **实测三角侧合 90px 连续脚本结果：实际计数到 2/3，未取得 3/3/完成页。**
  - 3 次尝试的步骤2启动延迟分别为 `1000.8ms / 2484.4ms / 2248.3ms`，远低于此前约 20s 人工停顿；全程未出现“操作超时!”。
  - 尝试1：步骤1两次独立侧裂均形成2/4球；但步骤2队友模板匹配为假阳性（icon score 0.5926，误定位到左侧 `(458,435)`，目标角 -168.25°），十连点方向错，0/3 重置。
  - 尝试2：新轮 0/3，步骤2目标 -97.26°、端点 `(489,711)`，成功推进到 **1/3 / 第2次训练开始**。
  - 尝试3：1/3 轮，步骤1方向 -134.48°、半径90px，步骤2目标 +131.19°、端点 `(441,868)`，成功推进到 **2/3**。
  - 当前已停在 2/3 的新一轮起始画面（`artifacts/m3s/05_current_2of3.png`）。按用户最新最高优先方向（改走游戏内部函数/内存直控，停止追加纯触摸调参），未再发送任何触摸输入。
- **旋转合球**：脚本已实现（每轮按当前队友方向三段45°、半径可配；每次分裂后立即叶数确认；步骤1后立即停球+8连点），但本轮因用户最新方向停止纯触摸调参，**未在真机执行旋转脚本**，保持未验证/未完成；不夸大。
- 脚本完成度审计：旧版报告把“下一轮单球重置”当成成功轮数，`rounds_completed_reset_observed` 实际只是尝试完成数。已修复为 `attempts_finished` + `is_single_player_ball` 单球识别（避免教程箭头被计成叶），并保存诚实审计 `artifacts/m3s/continuous_run_audit.json`；修复后未再跑设备。

## 2. 当前模拟器只读状态（保留运行）

- `QiuQiuCleanE0` **继续运行**；`adb devices` 含 `emulator-5556`；当前前台 `com.ztgame.bob`，主进程 PID `2634`（另有 `:lebian.base`/`:lbcore`/`:pushservice`）。
- 基座 APK `19.6.0(1960)`；游戏内运行态 `19.7.3(83001217)`；Android 9/API28，物理 `1080×1920` density480，游戏横屏 `1920×1080`。
- 当前画面：三角侧合教学 `2/3`、新一轮起始单球（截图为 `artifacts/m3s/06_final_state_2of3.png`）；测试账号保持登录，未切换账号/输入凭据。
- 游戏设置自 M3R 只读快照后 **未修改**：四指方案、左半屏摇杆、常驻无、抬起分身、快捷技巧开、防误触关、分身阻尼开、合球动画0、灵敏度0%、响应速度0%、箭头跟随关、虚拟游标全模式开；画面品质高/标准分辨率/抗锯齿关；未见独立摇杆大小/帧率项。当前只读汇总保存于 `artifacts/m3s/emulator_state_readonly.json`（无账号/密码/昵称/UID）。

## 3. 连续脚本设计与安全边界

- CLI：`training_tutorial_runner.py [--adb] [--serial] [--scrcpy-dir] [--artifact-dir] [--radius] [--step2-radius] [--rounds] {triangle,rotation}`。
- 只使用 `ScrcpySession(video=False, control=True)` + `ScrcpyTouchController`；每轮开始/结束 `TrainingSceneGuard.verify()`；`finally` 释放 pointer 并关闭 session。
- 视觉（仅用于脚本几何与球数确认，不用于真实对局控制）：
  - 橙色球团 bbox 中心：下行采样橙色掩码，连通域面积过滤，忽略彩豆噪声；
  - 队友位置：灰度归一化互相关匹配握手图标，再在图标±70px内用圆形亮盘/环形背景 FFT 评分精修圆心；
  - 球数：中央教学区叶状高光连通域（已用 M3P/M3R 历史帧标定：1/2/4/8 球分别检出1/2/4/7-8；8球允许≥6以容忍一张叶子被脸/文字遮挡）。
- 三角侧合每轮：
  - 轮首 `target_angle=atan2(teammate-player)`；步骤1侧向 `side=target+45°`，半径 `--radius`（本次90），独立两次起手：hold0.65s→split pointer2 80ms→保持0.4s→UP，间隔补足1.2s；
  - split1 立即叶数确认2、split2 确认4（未达可在0.15s后复查一次；实测尝试2/3曾瞬时3/2，复查即4）；紧接同一截图重算当前队友方向，步骤2半径90px、hold0.45s+10次split 80ms/170ms，随后保存计数/下一轮截图。
- 旋转合球每轮（代码已备未执行）：
  - 轮首 `target_angle`；三段 `target, target+45°, target+90°`、半径 `--radius`（默认90，可传105）；
  - 同一指针沿三段移动，每段hold0.55s→split80ms→即时叶数确认2/4/8（未达可延时复查+最多3次总补裂，仍不达即中止并记录漏裂索引）；
  - 第三裂确认后hold0.6s→UP→等0.8s→停球 `(320,880)`60ms→等0.55s→8次split80/170ms→等待计数/下一轮。
- 安全：只含教学已验证的 pointer1摇杆、pointer2分裂、stop tap；不包含任何真实对局/匹配/攻击/按钮/吐孢子操作；异常、缺几何、几何超时均释放并停止。

## 4. 三角侧合 90px 实测逐轮证据

| 尝试 | 轮首计数/目标角 | 步骤1侧向/端点和球数 | 步骤2目标角/端点 | 结果 | 证据 |
|---|---|---|---|---|---|
| 1 | 0/3；玩家(959,539)→队友(1160,339)，target -44.86° | side +0.14°，endpoint(590,800)；split1=2、split2=4 | 模板假阳性 icon score0.5926，误为队友(458,435)，target -168.25°，endpoint(412,782) | **0/3 重置**（方向错；无超时） | `triangle_r90/round1_split1.png`、`split2.png`、`round1_after.png` |
| 2 | 0/3；player(1012,486)→teammate(1154,347)，target -44.39° | side +0.61°，endpoint(590,801)；split1=2、split2复查=4 | 队友(948,340)，target -97.26°，endpoint(489,711) | **1/3，第2次训练开始！** | `round2_split2.png`、`round2_after.png` |
| 3 | 1/3；player(852,540)→teammate(633,538)，target -179.48° | side -134.48°，endpoint(437,736)；split1=2、split2复查=4 | 队友(848,667)，target +131.19°，endpoint(441,868) | **2/3**（画面计数完成三角侧合3次:2/3） | `round3_split2.png`、`round3_after.png` |

- 成功轮证明：连续脚本内步骤1→步骤2无人工停顿即可在旧失败轮次成功；90px NW 方向（-134.48°，终点437,736）在尝试3使步骤1通过；步骤2按当前队友方向重算后十连点成功。
- 失败轮归因：尝试1不是半径/角度公式错误，而是**模板误匹配**（当时 split2 帧队友图标被周围元素干扰，icon score 0.5926 < 高置信；旧阈值0.55放行导致假队友坐标）。后续可将阈值提高/多帧确认/要求圆盘对比度或改用内部状态；按最新方向不继续纯视觉调参。
- 超时相关：三次步骤1→步骤2启动延迟 1.0–2.5s，均成功送入步骤2；尝试2/3步骤2后成功并进入下一轮/2/3，未出现“操作超时!”。此前约21s人工停顿导致的超时已通过连续脚本消除。

## 5. 当前未取得 3/3 的原因与边界

- 仅跑了 3 次尝试：第1次因视觉队友误判丢失一轮，后两次真实成功到2/3；未再做第4次连续尝试补最后一轮（用户最新方向要求停止追加纯触摸调参并转底层直控 adapter）。
- 脚本旧报告计数 bug：初始 `run_report.json` 的 `status=rounds_completed_reset_observed / rounds_completed=3` 是尝试次数；人工截图审计确认实际为2/3。脚本已修正报告字段为 `attempts_finished`、增加单球判定 `is_single_player_ball`，并将重置状态标为 `attempts_finished_next_round_observed`（不冒充成功/完成）。
- 旋转合球脚本未执行，未获得新计数/完成页；历史 M3P仍为1/3、M3R归因保留。
- 当前教学保留在 2/3 新一轮起始状态，模拟器不退出运行，供内核侧只读探测；不保证当前进程内存地址在重启后有效。

## 6. 测试与交付

- 新增 `tests/device/test_training_tutorial_runner.py`：方向/端点/球数阈值、合成图橙球+叶检测、单球大球判定、握手模板 N/C 匹配（4项）；`pytest tests/device -o addopts="" -q` 见 worker-report。
- 本轮无设置修改、无真实对局、无手机操作；原始截图/状态 JSON/运行报告仅在 ignored `artifacts/m3s/`；未提交个人标识/凭据。
- 后续由 lead 下发底层直控 adapter 任务：优先直连游戏内部摇杆/分身/吐球函数或内存字段，视觉仅作验证/安全门；训练失败自动重开继续；`QiuQiuCleanE0` 保持运行供只读探测。
