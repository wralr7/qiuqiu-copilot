# 设置说明归档与 E0 默认值对照（M3E）

> 来源：`USER-ORAL-SETTINGS-2026-12-30` — [用户口述：球球大作战设置说明（原文）](user-settings-notes-2026-12-30.md)。
> 性质：**用户整理的社区/经验性设置说明，不是官方设置文档，也不是当前版本的完整实测**。原文已完整保留；本文件与 [settings.community.yaml](../../knowledge/settings.community.yaml) 只做结构化、分层与对照，不把建议写成官方、不把社区口述升级为 `tested`，**不自动修改任何游戏/账号/隐私设置**。
> 对照基准：[e0-client-19.6-clean.md](e0-client-19.6-clean.md) §5 与 [e0-candidates.yaml](../../knowledge/profiles/e0-candidates.yaml) 的 `clean_emulator_baseline`：基础 APK **19.6.0 (1960)**，热更运行态 **19.7.3(83001217)**，干净游客态（LDPlayer 9.1.40，`QiuQiuCleanE0`，清数据后只读查看）。

## 0. 覆盖与校验

```text
OK: 35 settings, 48/48 source surfaces mapped (100%), 7 competitive-start bullets,
    41 ambiguity notes
categories: control=12, display=7, audio=5, social=10, recommendation=1
client observations: matches=12, name_differs=8, not_observed=14, device_specific=1
```

- 原文自动解析：`操作设置`/`画面与性能` 两段表格首列（含 `摇杆区域：左半屏/全屏/右半屏`、`自定义键位：位置、大小、透明度` 等选项子项）、`声音设置`/`游戏与社交` 列表项、`竞技玩家常用起点` 7 条 bullet 与末尾“不要直接照搬主播数值…”警示。
- **48/48** 设置名称/选项/别名唯一映射到 **35** 个结构化条目；每条包含 `id`、`canonical_name`、`aliases`、`category`、`claimed_effect`、`claimed_benefits`、`cautions`、`competitive_suggestion`、`evidence_level: community`、`verified_for_version: []`、`source`、`client_observation`、`ambiguities`。
- 校验命令：`.venv\Scripts\python.exe tools\knowledge\validate_settings.py`；测试：`tests/knowledge/test_settings_notes.py`。

## 1. 设置知识表（按类别）

> “竞技建议”列只是对原文 `competitive_suggestion` 的摘录，属于社区经验，**不是官方推荐，也不是客户端默认值**；空表示原文未给竞技起点建议。

### 1.1 操作设置（control，12 条）

| 条目 id | 规范名（原文别名/选项） | 口述作用与好处（社区） | 注意点（社区） | 竞技建议 | E0 观察 |
|---|---|---|---|---|---|
| `joystick_area` | 摇杆区域（左半屏/全屏/右半屏） | 决定哪块屏幕呼出摇杆；左半屏适合左手控方向、右手吐球/分身 | 右半屏易与分身键冲突、断触 | 左半屏 | **matches**：E0 选项 `全屏摇杆/左半屏摇杆/右半屏摇杆`，默认 **全屏摇杆** |
| `joystick_size` | 摇杆大小（大摇杆/小摇杆） | 控制有效操控范围；大摇杆好上手/锁球稳，小摇杆拉动快/上限高 | 新手先用偏大；不要照搬主播数值 | 无统一建议（null） | **not_observed**：E0 §5 无“摇杆大小”独立项 |
| `joystick_sensitivity` | 摇杆灵敏度 | 手指移动→球移动倍率；调高微调更灵敏 | 太高易拉过头、合球偏移 | 偏高或拉满 | **matches**：E0 默认 **0%** |
| `joystick_response_speed` | 摇杆响应速度 | 手指动作→转向延迟；拉满减少迟滞 | 设备差可能不稳定 | 偏高或拉满 | **matches**：E0 默认 **0%** |
| `joystick_anti_mistouch` | 摇杆防误触 | 过滤手掌/非操控手指误碰；高手常关闭 | 不是必开，看手型 | — | **matches**：E0 `开启摇杆防误触` **未勾选** |
| `split_trigger` | 分身触发类型（按下/抬起） | 决定按下还是松手触发；抬起可先对准再分 | 急打可能多一个抬手动作 | 抬起 | **matches**：E0 默认 **抬起分身** |
| `split_damping` | 分身阻尼（分身阻力） | 给连续分身加缓冲/阻力；新手开一点防乱按 | 花式常关闭避免卡顿；“关太低容易失控”表述不一 | 关闭或很低 | **matches**：E0 默认 **开启分身阻尼（已勾选）**，与建议不同 |
| `quick_tips` | 快捷技巧功能（快捷技巧） | 开放快捷连招/辅助，降低部分花式门槛 | 不代表自动锁敌，仍要自己瞄准 | — | **matches**：E0 默认 **开启快捷技巧功能（已勾选）** |
| `merge_animation` | 合球动画（动画速度） | 控制合并视觉动画；调低/关闭减少拖影 | 部分版本只是视觉变化，不能当绝对无敌 | 降低 | **matches**：E0 默认 **0**；“动画速度”独立项未观察 |
| `virtual_cursor` | 虚拟游标 | 显示摇杆虚拟控制点，新手合球更准 | 手搓熟练后作用下降 | — | **matches**：E0 默认 **开启测试版虚拟游标(所有模式)**，12 个模式复选全勾选 |
| `custom_key_layout` | 自定义键位（位置、大小、透明度） | 调整分身/吐球等按键，贴合多指习惯 | 不要太小，高速容易点不到 | — | **name_differs**：E0 只见 `自定义键位` 按钮，位置/大小/透明度未进入/未记录 |
| `tablet_fov` | iPad/平板视野适配（iPad/平板视野） | 扩大大屏有效视野，提前发现侧涨/炸刺/埋伏 | 手机端通常没有同样选项 | — | **device_specific**：E0 干净模拟器/手机式环境未见 |

### 1.2 画面与性能（display，7 条）

| 条目 id | 规范名（原文别名） | 口述作用/建议（社区） | 竞技建议 | E0 观察 |
|---|---|---|---|---|
| `frame_rate` | 帧率 | 决定每秒刷新次数；高帧率利于跟手 | 拉到设备稳定支持的最高档 | **not_observed**：E0 §5.2 无帧率设置项（录屏/解码帧率不是游戏设置） |
| `graphics_quality` | 画面品质（画质） | 控制贴图/特效/清晰度；旗舰机开高 | — | **matches**：E0 默认 **高**（超低/低/中/高/超高） |
| `resolution` | 分辨率 | 控制清晰度；卡顿降分辨率保帧率 | — | **matches**：E0 默认 **标准**（性能/标准/高清） |
| `antialiasing` | 抗锯齿 | 减少锯齿；开高边缘更清楚，发热可降档 | — | **matches**：E0 默认 **关闭**（关闭/2倍/4倍） |
| `ball_theme_effects` | 球主题/皮肤特效（球主题、皮肤特效） | 控制分身/合球等特效；竞技可降低/关闭减少遮挡 | 降低或关闭 | **not_observed**：E0 §5.2 无该独立项 |
| `watch_count_other_info` | 显示观战人数/其他玩家信息 | 显示当前观战或对局信息；可隐藏减少干扰 | — | **not_observed**：E0 有观战留言/提醒/弹幕/局内信号等不同项，无同名项 |
| `high_graphics_small_look` | 高画质“显小”类效果 | 声称影响小分身的视觉尺寸；高画质效果可能变化 | — | **not_observed**：E0 未记录，属口述经验/视觉差，不是已观察设置 |

### 1.3 声音设置（audio，5 条）

| 条目 id | 规范名 | 口述作用/建议（社区） | 竞技建议 | E0 观察 |
|---|---|---|---|---|
| `game_music` | 游戏音乐 | 营造氛围；认真打可降低/关闭 | 降低或关闭 | **not_observed**：E0 §5.2 只记录语音设置/魔灵语音，未记录游戏音乐 |
| `game_sfx` | 游戏音效 | 吃球/分身/炸刺反馈；保留有助于判断 | 保留（有助于判断） | **not_observed** |
| `operation_sfx` | 操作音效/按键音 | 确认分身/吐球触发，适合练节奏 | 练习时保留 | **not_observed**（E0 有“长按孢子键连续喷射孢子”“操作播报”等不同项） |
| `magic_voice` | 魔灵语音 | 语音交流；太吵可关闭魔灵语音 | 太吵可关闭 | **name_differs**：E0 开关名 `允许游戏中播放魔灵语音`，默认 **true**（已勾选） |
| `in_game_voice` | 局内语音 | 语音交流 | — | **name_differs**：E0 有 `语音设置：开启`，是否等同未确认 |

### 1.4 游戏与社交（social，10 条）

| 条目 id | 规范名 | 口述作用/建议（社区） | E0 观察 |
|---|---|---|---|
| `auto_network_optimization` | 自动网络优化 | 切换网络尽量保持连接，建议开 | **name_differs**：E0 `是否开启双网络通道` 默认 **false（未勾选）**；是否同一功能未证实 |
| `allow_spectate` | 允许观战（允许观战/展示战绩） | 方便朋友进入/查看；介意隐私可关 | **name_differs**：E0 `允许观战留言` 默认 **false（开启未勾选）**，另有隐藏观战提醒未勾选 |
| `show_stats` | 展示战绩 | 方便朋友查看；介意隐私可关 | **not_observed** |
| `cooperative_signals` | 合作信号 | 便于无语音沟通，建议保留 | **not_observed** |
| `quick_messages` | 快捷消息（快捷聊天） | 便于无语音沟通，建议保留 | **name_differs**：E0 `接收来自摇一摇及同局比赛人的快捷聊天` 默认 **true（已勾选）** |
| `team_invites` | 组队邀请 | 可限制，减少骚扰 | **name_differs**：E0 `正在比赛时屏蔽组队邀请` 默认 **false（未勾选）**；附近/推荐队友邀请屏蔽也均未勾选 |
| `stranger_messages` | 陌生人消息（私聊权限） | 可限制，减少骚扰 | **name_differs**：E0 `只接收互相关注的人私聊` **true**，`接收所有人私聊` **false** |
| `new_device_verification` | 新设备验证 | 提高账号安全，建议开启 | **not_observed**：账号安全子页未读；不自动改 |
| `device_management` | 设备管理 | 提高账号安全，建议管理/开启 | **not_observed**：不自动改 |
| `voice_secondary_password` | 语音二级密码 | 提高账号/语音安全，建议开启 | **not_observed**：E0 子页标签有“二级密码”但未进入，不能假定等同 |

### 1.5 竞技玩家常用起点（recommendation，1 条）

`competitive_player_start` 是**社区总结**，不是游戏页面/设置项，E0 状态 `not_observed`。7 条起点逐项映射到实际设置（与原文完全一致）：

| 原文起点 | 对应设置 id | 建议值 | E0 实际默认（对照） |
|---|---|---|---|
| 摇杆区域 | `joystick_area` | 左半屏 | **全屏摇杆**（E0 默认） |
| 分身触发 | `split_trigger` | 抬起 | **抬起分身**（相同） |
| 摇杆响应、灵敏度 | `joystick_response_speed`, `joystick_sensitivity` | 偏高或拉满 | **0% / 0%**（E0 默认） |
| 分身阻尼 | `split_damping` | 关闭或很低 | **开启**（E0 默认） |
| 合球动画 | `merge_animation` | 降低 | **0**（E0 默认已是 0） |
| 帧率 | `frame_rate` | 拉到设备稳定支持的最高档 | **not_observed** |
| 球主题和多余特效 | `ball_theme_effects` | 降低或关闭 | **not_observed** |

末尾警示原文保留：**“不要直接照搬主播数值，尤其是摇杆大小。主播手长、平板尺寸和你不同，先用大摇杆练稳，再逐步缩小。”** 该警示已写入 YAML `competitive_start_caution` 与 `joystick_size.cautions`。

## 2. 与 clean E0 实际可见设置的逐项对照

### 2.1 分层结果

- **matches（12）**：规范名与 E0 可见标签同名/同义，且记录到 E0 默认值：`joystick_area`、`joystick_sensitivity`、`joystick_response_speed`、`joystick_anti_mistouch`、`split_trigger`、`split_damping`、`quick_tips`、`merge_animation`、`virtual_cursor`、`graphics_quality`、`resolution`、`antialiasing`。
- **name_differs（8）**：E0 有相关项但名称/粒度不同，映射需保留歧义：`custom_key_layout`（自定义键位按钮 vs 子项）、`magic_voice`（魔灵语音 vs 允许游戏中播放魔灵语音）、`in_game_voice`（局内语音 vs 语音设置）、`auto_network_optimization`（自动网络优化 vs 是否开启双网络通道）、`allow_spectate`（允许观战 vs 允许观战留言）、`quick_messages`（快捷消息 vs 快捷聊天）、`team_invites`（组队邀请 vs 正在比赛时屏蔽组队邀请）、`stranger_messages`（陌生人消息 vs 互相关注私聊）。
- **not_observed（14）**：`joystick_size`、`frame_rate`、`ball_theme_effects`、`watch_count_other_info`、`high_graphics_small_look`、`game_music`、`game_sfx`、`operation_sfx`、`show_stats`、`cooperative_signals`、`new_device_verification`、`device_management`、`voice_secondary_password`、`competitive_player_start`。**未观察 ≠ 不存在**；只是 E0 §5 未记录/未展开，不能假定当前版本有或没有。
- **device_specific（1）**：`tablet_fov`（iPad/平板视野适配）——手机/模拟器环境未见，硬件/客户端专属候选。

### 2.2 关键差异（社区建议 ≠ 默认值）

1. **摇杆区域**：E0 默认 **全屏摇杆**；口述竞技起点推荐 **左半屏**。两者不同，且“左半屏减少误触/右半屏断触”未受控实测。
2. **摇杆灵敏度 / 响应速度**：E0 默认都为 **0%**；口述起点建议偏高或拉满。
3. **分身阻尼**：E0 默认 **开启**；口述起点建议关闭或很低；口述自身对“阻力大小方向”的表述也不完全一致。
4. **合球动画**：E0 默认已是 **0**；口述起点仍建议“降低”；是否纯视觉/是否影响合并判定未证实。
5. **分身触发**：E0 默认 **抬起分身**，与口述起点“抬起”一致。
6. **快捷技巧 / 虚拟游标 / 抗锯齿 / 画面品质 / 分辨率**：E0 默认分别为 开启快捷技巧、开启测试版虚拟游标(所有模式)、关闭抗锯齿、高、标准；均只是观察到的默认值，不是官方推荐。
7. **摇杆大小**：E0 无独立项，口述明确“不要照搬主播数值，先用偏大/大摇杆练稳”；不要假设存在该设置。
8. **平板/iPad 视野适配**：设备专属候选，不能在手机/模拟器上直接假设存在，也不能据此跨设备套视野/坐标。
9. **声音/社交/安全**：E0 只确认了部分项（语音设置开启、允许播放魔灵语音勾选、允许观战留言未勾选、双网络通道未勾选、快捷聊天勾选、邀请屏蔽均未勾选、只接收互相关注私聊勾选）；其余未观察。任何账号安全/隐私项不自动改。

### 2.3 E0 §5 可见但口述未覆盖的项（保持 E0 默认参考，不当作建议）

| E0 项 | E0 默认 | 说明 |
|---|---|---|
| 方案选择与设置 | `自定义方案1` 勾选；默认方案/自定义方案2/3 未勾选；按钮 `自定义键位` | 操作方案入口；口述未提方案切换 |
| 摇杆常驻 | `无` 勾选（仅表现/全固定未勾选） | 影响摇杆显示/固定方式，必须纳入输入 profile |
| 箭头转向跟随摇杆 | 未勾选 | 可能影响朝向映射，未标定 |
| 长按孢子键连续喷射孢子 | 勾选 | 影响吐球长按语义 |
| 开启弹幕 | 勾选 | 社交/视觉干扰 |
| 中显示自己和队友的圣衣和魔灵 | 未勾选 | 视觉遮挡/特效相关 |
| 边缘线辅助（指定皮肤） | 勾选 | 视觉辅助，需版本复核 |
| 屏蔽附近的人邀请 / 屏蔽推荐队友邀请 | 均未勾选 | 邀请设置细分 |
| 当宝箱可开启时，为我发送消息 / 当星际大奖赛开始时，向我发送消息 | 均勾选 | 推送设置 |
| 允许通过此手机号找到我 | 未勾选；`隐私权限管理` 按钮 | 隐私设置 |
| 团战队队友的箭头标识下显示昵称 | 勾选 | 信息显示 |
| 比赛中显示炫光按钮 | 勾选（文字置灰） | UI |
| 比赛中显示心动值 | 勾选 | UI |
| 语言设置 | 中文勾选；English 未勾选 | 影响 ASR/TTS/文本匹配语言 |
| 隐藏他人观战你的提醒 | 未勾选 | 观战提醒 |
| 比赛中显示队友标识 | 未勾选 | 视觉辅助 |
| 显示连杀特效（极速团战、极速自由） | 勾选 | 视觉特效 |
| 显示自身的球体重叠提示 / 显示队友的球体重叠提示 | 均未勾选 | 视觉辅助/可能影响视觉判断 |
| 是否显示局内信号 | 勾选 | UI |
| 比赛中显示操作播报 | 勾选 | 文本/语音播报 |
| 是否开启双网络通道 | 未勾选 | 网络相关，口述“自动网络优化”未必同一项 |
| 显示农场天气特效 | 勾选 | 非对局/视觉特效 |

## 3. 对 AI 自动操作的含义

### 3.1 会影响输入坐标/时序/视觉的设置（必须纳入 GameProfile/标定）

| 设置 | 影响层 | 对 AI/标定的含义 |
|---|---|---|
| 摇杆区域（全屏/左半屏/右半屏）、摇杆常驻（无/仅表现/全固定） | 触摸→方向映射 | 摇杆呼出区域、中心/死区、固定方式不同；**不能跨设置直接套坐标**，需 profile 记录并重新标定 |
| 摇杆大小（若存在）、摇杆灵敏度、摇杆响应速度、摇杆防误触、虚拟游标 | 摇杆映射/时序/显示 | 改变幅度-速度曲线、微调增益、转向延迟、多指过滤、控制点显示；E0 默认值与口述竞技值不同，标定必须记录实际值/哈希 |
| 分身触发类型（按下/抬起）、分身阻尼、快捷技巧功能 | 输入时序/触发 | 按下 vs 抬起差一帧/抬手延迟；阻尼/快捷技巧改变连续输入节奏；宏状态机必须等待/校验状态变化，不得按旧时序盲发 |
| 合球动画、球主题/皮肤特效、高画质“显小”效果、连杀/圣衣/魔灵/重叠提示等视觉项 | 视觉检测/遮挡 | 影响球体渲染大小、特效遮挡、边缘/重叠判断；视觉阈值/检测模型需按配置评估，不能假定“显小”技巧或动画=逻辑 |
| 帧率、画面品质、分辨率、抗锯齿、语言、显示观战人数/玩家信息 | 画面/延迟/文本 | 改变渲染清晰度、视觉阈值、视频帧时间戳与 OCR/文本；E0 的 scrcpy 帧率/分辨率不是游戏设置值；语言影响 ASR/OCR 词表 |
| 游戏音乐/音效/操作音效/魔灵语音/局内语音 | 音频/语音热路径 | 影响 VAD/ASR 信噪比与 TTS 播放；实时语音处理需本地/离线，不能依赖外部 LLM |
| 自动网络优化/双网络通道 | 网络时序 | 影响掉线/重连/延迟稳定性，未实测；不能当网络保证 |

**GameProfile 建议**：未来 profile 至少记录/校验 `game_version`/`runtime_version`、`mode`、`resolution`/`graphics_quality`/`antialiasing`、游戏内帧率档位（若存在）、`joystick_area`、`joystick_constant`（摇杆常驻）、`joystick_size`（若存在）、`joystick_sensitivity`、`joystick_response_speed`、`joystick_anti_mistouch`、`split_trigger`、`split_damping`、`quick_tips`、`merge_animation`、`virtual_cursor`、`custom_key_layout`/`ui_layout_hash`、`language`。任一关键项缺失/变化 → profile 不匹配，视觉/输入标定 fail closed，不跨设置复用坐标/时序。

### 3.2 不应由 AI/助手自动改的设置

- **绝不自动改**：账号安全项（新设备验证、设备管理、二级密码/语音二级密码、隐私权限管理、手机号查找等）；社交/隐私项（允许观战/展示战绩、组队邀请、陌生人消息/私聊权限、推送、语音隐私等）；以及任何声音/显示设置。
- 本卡只做知识整理与校验，**没有任何设置写入接口**；未来若要让用户显式授权修改操作/显示设置，也必须：只读当前值 → 记录备份与 GameProfile 哈希 → 用户显式确认 → 单步写入 → 回读校验 → 失败回滚 → 重新标定，不允许静默改设置。
- 口述的“建议开启/建议保留/竞技起点”是社区经验，**不是官方推荐**；实现不得将其当作默认或自动执行依据。

## 4. 验证与下一步

- 校验脚本：`.venv\Scripts\python.exe tools\knowledge\validate_settings.py` → 35 settings / 48/48 surfaces / 7 competitive-start / 41 ambiguity notes。
- 测试：`tests/knowledge/test_settings_notes.py` 覆盖原文提取、证据/来源/`verified_for_version` 约束、E0 对照键与默认值、竞技起点逐条一致、歧义/设备专属/未观察分层、校验器反例。
- 下一步（不在本卡执行）：在干净环境按后续任务卡只读盘点未观察项（摇杆大小、帧率、球主题/皮肤特效、显示观战人数/玩家信息、高画质“显小”、声音子页、账号安全/社交子页、平板/ iPad 设备差异）；对摇杆灵敏度/响应/阻尼/触发方式做 E3/E4 受控标定；把设置快照/hash 纳入 `GameProfile` 并做跨设置 fail-closed 测试。
