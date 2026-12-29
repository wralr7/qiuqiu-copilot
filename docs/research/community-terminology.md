# 社区口述术语归一化、关系图与冲突记录（M3D）

> 来源：`USER-ORAL-2026-12-30` — [用户口述：抖音、B 站、TapTap 常见球球技巧说法（原文）](user-oral-notes-2026-12-30.md)。
> 性质：**用户整理的社区口述/黑话，不是官方术语表，也未逐项实测**。原文完整保留，本文件只做归一化与冲突记录；所有术语与动作仍为 `community`（或既有 `hypothesis`），`verified_for_version: []`，**不得升级为 `tested`，不得据此自动执行游戏宏**。
> 机器可读条目：[community-terms.yaml](../../knowledge/community-terms.yaml)；校验脚本：[validate_terms.py](../../tools/knowledge/validate_terms.py)。

## 0. 覆盖率与校验结果

```text
OK: 54 terms, 105/105 source surfaces mapped (100%), 22 extra aliases,
    91 ambiguity notes, 28 technique cards
categories: mechanism=11, finisher=14, spatial=15, mindset=5, control=9
```

- 原文解析范围：`底层通用机制`/`操作与意识黑话` 列表项、两张术语表（名称列 + 别名/细分列，含 `反母（反向母体）` 括号别名、排除 `最主流`/`老说法` 注释）、`记忆框架` 四行（框架名 + 冒号后的代表词）、全文中的 `二分母/四分母/八分母/十六分母`。
- 原文 **105** 个独立 surface 全部且唯一映射到 **54** 个规范化条目；另有 22 个来自 M1/常见写法的补充别名（如“钩球/四分钩球/扎刺/垫球”等）。每条目显式列 `ambiguities`（共 91 条），全部 `evidence_level: community`、`verified_for_version: []`、`source: USER-ORAL-2026-12-30`。
- 引用校验：全部 `related_technique_ids` 都存在于 `knowledge/techniques.yaml`；全部技巧来源 ID 都已在 `source-register.md` 登记；所有技巧卡 `verified_for_version` 为空。校验命令：`.venv\Scripts\python.exe tools\knowledge\validate_terms.py`。

## 1. 四类记忆框架（口述版）

| 记忆类 | glossary category | 口述代表词 | 在整套技巧中的位置 | 关联技术卡（示例） |
|---|---|---|---|---|
| 基础功 | `mechanism` | 分身、中吐、交叉合、找合球点 | 所有终结技/空间技的输入、几何与目标点基础；先练停球/摇杆/分身/吐球/合球点 | `split`、`center_spit`、`cross_spit`（新增占位卡）、`straight_four_center_merge`、`triangle_side_merge`、`rotation_merge` |
| 终结技 | `finisher` | 侧涨、母体、花母、大炮、隐弹 | 在队友贴近敌人/合球点已明确时，把质量瞬间集中给队友完成吞噬；依赖基础功与团队配合 | `side_expand`、`mother_body`、`flower_mother_body`、`cannon`、`hidden_launch` |
| 空间技 | `spatial` | 弓箭、蛇手、冲击波、勾球 | 运球、拉开距离、打开视野、跨位置转移/接应；把基础功用于空间与节奏 | `bow_arrow`、`snake_hand`、`four_quarter_hook`、`immortal_guide` |
| 心理战 | `mindset` | 跳骗、反弹侧、回马枪、卡点反制 | 在终结技/空间技之上做假动作、骗位、预判反打；不是独立肌肉动作，而是时机与意图博弈 | 无独立卡；关联 `side_expand`、`mother_body`、`four_quarter_hook` 等 |
| （横切）操作与意识黑话 | `control` | 大摇杆、小摇杆、连屏、离屏、单动打法、格挡、听指令/倒数、炸刺开视野、诈胡 | 操作映射、设备/设置习惯、分工与口令、失败术语；不能直接变成动作宏 | 部分关联 `move`/`spike_scatter`；多数字段无对应技术卡 |

关系图（箭头表示“依赖/组合”，不是已证实输入步骤）：

```text
                    ┌─────────────────────────────────────────────┐
                    │ 基础功 mechanism：分身 / 中吐 / 交叉吐 / 合球点 / 四分-八分-十六分 │
                    └───────────────┬─────────────────────────────┘
                                    │
              ┌─────────────────────┼──────────────────────┐
              ▼                     ▼                      ▼
   终结技 finisher          空间技 spatial          心理战 mindset
   侧涨/母体/花母/大炮/隐弹   弓箭/蛇手/冲击波/勾球     跳骗/反弹侧/回马枪/卡点反制
   + 反母/跳母/抽母/倒计时     + 射击/反勾/留球秒合/       （叠加在终结技/空间技上的
   /弹侧/反弹侧/跳骗/十字架   后仰/拉扯/掏球/瞬移        时机、假动作与反制层）
   /仙人指路/拐弯吞杀
              │                     │                      │
              └───────────┬─────────┴──────────┬───────────┘
                          ▼                    ▼
                  操作与意识黑话 control（横切）
                  大/小摇杆、连屏/离屏、单动打法、格挡、听指令/倒数、炸刺开视野、诈胡
```

**框架冲突**：口述的“吞噬终结类”表把 `跳骗、反弹侧` 放在终结技，把 `回马枪` 放在运球/空间类；但“记忆框架”又把这三者归入心理战。`community-terms.yaml` 的 `category` 以记忆框架为主（`mindset`），并在对应条目 `ambiguities` 保留原表分类冲突，不把分类当成动作事实。

## 2. 与既有 M1 技术卡的对应、冲突与证据差异

| 口述词（规范条目） | 关联技术卡 | 口述说法（`USER-ORAL-2026-12-30`） | M1/既有来源 | 冲突、差异与处理 |
|---|---|---|---|---|
| 中吐 / 中分 / 原地合（`center_spit`） | `center_spit` | 三者并列，称为几乎所有花式的基础 | `WIKI-ADV`：停球回中后外侧分身朝中心吐；中吐与交叉吐区分 | **是否完全等同待确认**：`中分` 可能指分身体量/动作，`原地合` 可能指原地合球；暂只在术语层并列，不改写 `center_spit` 为已证实同义；technique 卡只加 `open_questions`。 |
| 交叉吐 / 交叉合（`cross_spit`） | `cross_spit`（新增 community 占位卡）、`triangle_side_merge` | 摇杆保持在圆盘阴影范围内，让多颗分身精准合到目标点，而不是乱合 | `WIKI-ADV` 记交叉吐原理；`WIKI-COMBO` 三角侧合含“不越阴影区” | “交叉合”是合球结果还是交叉吐输入层未分清；与三角侧合关系未证实。新增 `cross_spit` 仅承载口述+Wiki 概述，阶段写明 `unknown`，不可执行。 |
| 侧涨 / 侧胀 / 测涨，二分侧/四分侧/留球侧涨（`side_expand`） | `side_expand`、`triangle_side_merge`、`straight_four_center_merge` | 队友小球贴对方侧边，自己侧面分身并瞬间合给队友，队友突然变大吞掉对方；“最主流” | `WIKI-FANCY` 侧胀：队友小于对手、贴近、侧合 | 核心描述一致（侧向喂球让队友变大）；“涨/胀/测”是异体/同音写法，规范化 canonical 取“侧涨”；二分侧/四分侧/留球侧涨是否共用同一状态机、主流程度无数据。`side_expand` 卡补别名，但仍为 community、verified 为空。 |
| 母体（`mother_body`）及二/四/八/十六分母 | `mother_body` | 队友贴敌人，你分出去后快速合给队友；二分母/四分母/八分母/十六分母按分身规模区分母体，十六分母用于远距离冲 | `WIKI-FANCY` 母体：队友分身前铺垫，再迅速中合 | 方向一致；各规模档的球数/质量/16 上限影响未给，口述未改变 M1 步骤；卡补别名与 open_question。 |
| 花母 / 花式母体 / 三角母 / 交叉花母（`flower_mother_body`） | `flower_mother_body`、`triangle_side_merge` | 用三角、交叉、贴边完成母体，更难预判 | `WIKI-FANCY` 花式母体=三角侧合型母体 | “交叉花母”可能是额外交叉变体，口述未给步骤；不把“交叉花母”当作已证实同义；卡补别名与 open_question。 |
| 大炮 / 弹射大炮 / 体内炮 / 体外炮（`cannon`） | `cannon`、`hidden_launch` | 队友藏你体内或贴近，向敌人弹出，你同步给球；“弹射大炮/体内炮/体外炮”列为大炮别名 | `WIKI-FANCY` 大炮：两球重叠、队友分身飞出、快速合球；`WECHAT-FANCY` 摘要提“体内炮&体外炮”；`techniques-advanced.md` 曾把大炮写作隐弹的一种 | **层级冲突**：口述把大炮与隐弹分列，M1 进阶文档却把大炮归为隐弹子类。保留冲突，不合并卡；`cannon` 补“弹射大炮”别名与层级 open_question。 |
| 隐弹 / 隐身弹射（`hidden_launch`） | `hidden_launch`、`cannon` | 约 1/4 球藏进队友体内，从敌人和队友的缝里弹出，再侧涨，主打突然性 | `WIKI-FANCY` 隐弹：小球躲大球内，分身飞出，大球队友迅速合球 | 口述增加“约 1/4”“从缝里弹出”“再侧涨”，与 M1 高层定义不完全相同；比例与收尾未验证。 |
| 弓箭 / 贴边射分（`bow_arrow`） | `bow_arrow`、`triangle_side_merge` | 贴边四分把“箭”射向队友前面的合球点，适合拉开距离、打开视野 | `WIKI-FANCY`：母体升级版，短时间把大球转移到很远位置，用于卡点/偷队友/进圈/追击/视野外；`WECHAT-FANCY` 摘要提三角合球阴影区 | **强调重点不同**：口述强调“贴边四分→队友前方合球点”；Wiki 强调母体升级/远距离转移；摘要只给阴影区线索。三者可能同一动作的不同侧面或不同变体，完整步骤仍 `unknown`，保持 community、verified 为空。 |
| 勾球 / 钩球 / 跳勾 / 四分钩球（`hook_ball`） | `four_quarter_hook`、`rotation_merge`、`ball_lock` | 小母球绕队友边缘跳二分、四分、八分、十六分，把球勾出来，难度高 | `XHS-HOOK-SNIPPET`：勾球=旋转合球，注意队友分身、锁球、点吐手速快；M1 卡 `four_quarter_hook` 为 hypothesis，无完整步骤 | **形态冲突**：口述是绕边跳 2/4/8/16 分的“勾出”，摘要是旋转合球+锁球+点吐；两者未证实同一动作。`four_quarter_hook` 补“跳勾”别名与 open_question，保持 hypothesis/verified 为空。 |
| 反勾（`reverse_hook`） | `four_quarter_hook` | 反向勾球，用来骗对方掏球 | 无独立 M1 卡 | 仅一句用途，无步骤；暂关联 `four_quarter_hook`，不新增独立卡，不编造输入。 |
| 外包 / 外包蛇手（`outer_wrap`） | `outer_wrap`、`snake_hand` | 口述把“外包蛇手”列在蛇手别名/细分（直蛇手、旋转蛇手、外包蛇手） | `XHS-WAIBAG-SNIPPET`：“外包旋转蛇手”，斜向打后反向绕可帮队友清分身；M1 `outer_wrap` 为 hypothesis，与 `snake_hand` 分列 | **关系未证**：是蛇手子类、旋转蛇手变体，还是独立动作？保留 `outer_wrap` 独立 hypothesis 卡与 `snake_hand` 的关联/冲突；卡补“外包蛇手”别名与 open_question。 |
| 蛇手 / 直蛇手 / 旋转蛇手（`snake_hand`） | `snake_hand`、`launch`、`outer_wrap` | 连续“脚”：先吃队友分身，再避开母球，最后用弧度合回去，用于带球突进 | `WIKI-FANCY`：操作不唯一，通常侧前方分身，然后旋转合球或冲球给队友；可与弹射/母体/花母/锁球搭配 | 口述给的是三段式轨迹描述，Wiki 强调“操作不唯一”；是否应拆多个子型仍未知。卡补“直蛇手/外包蛇手”别名与 open_question。 |
| 射击（`shooting`） | `shooting` | 周围安全时快速运球推进，团战常用 | `WIKI-FANCY`：小体重玩家向前分若干分身，大球队友向前十六分，中吐合球；来源称依赖账号“内吐” | **可能同名异义或口述省略前提**：口述像安全时运球推进，Wiki 是“内吐射击”组合且依赖未验证账号属性；保持 community、不升级。 |
| 侧射（`side_shot`） | `side_launch` | 带骗球性质的空间运球，反侧射是其反向版本 | `WIKI-FANCY` `side_launch`：弹射时大球队友在侧方给小球队友合球，通常配三角侧合 | **同名冲突**：M1 的侧射是弹射子类，口述侧射是空间运球/骗球；未证实同一动作，术语条目只关联现有 `side_launch`，卡加 open_question，不擅自合并。 |
| 反侧射 / 反侧（`reverse_side_launch`） | `side_launch` | 反向版本；口述未给步骤 | 无独立卡 | 仅关联 `side_launch` 家族，待 E5 确认；与“反弹侧/反勾/回马枪”边界不清。 |
| 仙人指路（`immortal_guide`） | `immortal_guide`、`ball_lock` | 十六分朝一个方向冲，再快速把孢子集中吐到一个点，很吃手速 | `WIKI-FANCY`：直线 16 分后交叉吐，队友分身捡起，主要用于骗球 | “集中吐到一个点”与 Wiki“交叉吐/队友捡球/骗球用途”是否一致待 E5；卡加 open_question。 |
| 瞬移 / 弹射瞬移（`teleport_launch`） | `teleport_launch`、`launch`、`bow_arrow` | 老说法：分身加合球短时间移动一大段，用于追杀/逃跑 | `WIKI-FANCY`：`teleport_launch` 为弹射子类，两玩家一条直线向前弹射 | **双含义**：弹射子类 vs 老说法/统称；可能部分重叠但不等同，也与弓箭/大炮边界不清。保留现有卡与冲突条目。 |
| 留球秒合 / 留球 / 对流球（`leave_ball_quick_merge`） | `spit`、`center_spit`（仅关联） | 主动留一颗球在指定位置，队友从别的方向合给它 | 无独立卡；`commands.zh.yaml` 有 `hold_ball`（留球/留一半/保留球）指令意图 | **同词不同层**：口述是留接应球的技巧；命令“留球”是保留质量/形态的意图，不能互相触发；无独立卡。 |
| 后仰 / 后仰悬空锁 / 悬空锁（`back_lean_merge`） | `center_spit`、`triangle_side_merge`（仅关联） | 不靠正面对齐，用后仰轨迹接球，有分身时也能合 | 无独立卡 | “悬空锁”与 `ball_lock` 名称近似但未证实相关，禁止按“锁”字合并。 |
| 拉扯 / 惯性拉扯 / 捋球 / 聚球（`inertia_pull`） | `center_spit`、`spit`（仅关联） | 向外扯出中星球再中吐，整理乱球/调整节奏 | 无独立卡 | “中星球”定义、与停球/中吐关系未知；不编造步骤。 |
| 掏球（`pick_off_cells`） | `split`、`ball_lock`（仅关联） | 去吃对方小分身、母球，高风险反制 | 无独立卡 | 战术行为而非单一步骤；与勾球/锁球关系未知。 |
| 反母 / 跳母 / 抽母 / 倒计时 / 弹侧 / 反弹侧 / 跳骗 / 十字架 / 拐弯吞杀（各独立术语条目） | 分别关联 `mother_body`、`launch`、`flower_mother_body`、`side_expand`、`side_launch` 等家族卡 | 口述表/记忆框架给出原理级描述（详见 YAML） | M1 未收录独立卡 | **不新增独立技术卡**（证据只有一句口述），术语条目显式记录“无独立卡/映射到家族卡/待 E5”；特别保留 `倒计时`（远距离花母）与 `倒数`（听指令同步口令）的区别。 |
| 炸刺（`spike_scatter`）/ 炸刺开视野（`spike_vision`） | `spike_scatter`（新增 community 占位卡） | 碰绿刺被扎散，可开视野/清障碍，也容易翻车；故意碰刺换取信息 | `WIKI-FLASH-MERGE` 提到主动分身/扎刺会重置冷却；M1 无独立炸刺卡 | 口述未给散开数量/控制权/冷却；“炸刺”与“炸刺开视野”目的不同，术语拆成两条目；新增卡只写概述，步骤 unknown。 |
| 大摇杆 / 小摇杆 / 连屏 / 离屏 / 单动打法 / 格挡 / 听指令 / 倒数 / 诈胡（control 条目） | 多数字段无关联卡（`listen_commands` 关联终结技卡） | 操作映射、角色分工、挡路、3-2-1 口令、失败黑话 | E0 官方设置页有摇杆区域/灵敏度/响应等标签，但未确认这些口述名；M1 角色契约 support/commander 与单动打法相近但非同一层 | 不把它们写成官方设置或可执行动作；“倒数”与“倒计时”技能名严格区分；`诈胡` 只是失败俗语。 |

### 证据差异总结

- M1 知识卡：26 张原有卡全部 `verified_for_version: []`；`four_quarter_hook` / `outer_wrap` 为 `hypothesis`，其余为 `community`（无 `tested`/`official` 动作卡）。
- M3D 口述：所有 54 条术语 `evidence_level: community`、`verified_for_version: []`，无独立实测、无原始视频链接；只描述“玩家怎么说/怎么做的大概”，不能代替 E4/E5 受控证据。
- M3D 新增两张占位卡 `cross_spit`、`spike_scatter` 也是 `community` + `verified_for_version: []` + 含 `unknown` 的阶段/前提/时序，`TechniqueSpec.is_executable_for` 必为 `False`。
- **没有任何条目被升级为 `tested` 或 `official`，没有新增可执行游戏宏。**

## 3. 对 `knowledge/techniques.yaml` 的具体修改（已实施）

仅补充别名、来源引用、`open_questions`，并追加 2 张 community 占位卡；**未改任何已有 id，未填写 `verified_for_version`，未改既有步骤与事实结论**。

| 技术卡 id | 新增/补充内容 |
|---|---|
| `center_spit` | 来源加 `USER-ORAL-2026-12-30`；open_question：中分/原地合是否与中吐完全等同 |
| `four_quarter_hook` | 别名加“跳勾”；open_question：口述绕边跳 2/4/8/16 分 vs XHS“旋转合球+锁球+点吐”冲突 |
| `outer_wrap` | 别名加“外包蛇手”；open_question：口述把外包蛇手列为蛇手子类，是否独立于 `snake_hand` |
| `bow_arrow` | 别名加“贴边射分”；open_question：口述贴边四分射向合球点 vs Wiki 母体升级/远距离转移 |
| `side_expand` | 别名加“侧涨/测涨/二分侧/四分侧/留球侧涨”；open_question：细分是否共用同一状态机 |
| `mother_body` | 别名加“基础母体/二分母/四分母/八分母/十六分母”；open_question：各档规模/质量/16 上限 |
| `flower_mother_body` | 别名加“花式母体/三角母/交叉花母”；open_question：交叉花母是否独立变体 |
| `side_launch` | 来源加口述；open_question：同名冲突（弹射子类 vs 空间运球）与反侧射 |
| `teleport_launch` | 来源加口述；open_question：弹射子类 vs 老说法/统称 |
| `hidden_launch` | 来源加口述；open_question：约 1/4 球/缝隙/再侧涨，及与大炮层级冲突 |
| `cannon` | 别名加“弹射大炮”；open_question：与 `hidden_launch` 层级冲突 |
| `immortal_guide` | 来源加口述；open_question：集中吐 vs 交叉吐/骗球用途 |
| `shooting` | 来源加口述；open_question：口述安全运球推进 vs Wiki 内吐合球 |
| `snake_hand` | 别名加“直蛇手/外包蛇手”；open_question：口述三段式动作、外包蛇手子类关系 |
| `cross_spit`（新增） | 名称“交叉吐”，别名“交叉合/交叉吐球”，`community`；阶段/前提含 `unknown`，`timings: {}`，仅来源 `WIKI-ADV` + `USER-ORAL-2026-12-30` |
| `spike_scatter`（新增） | 名称“炸刺”，别名“扎刺”，`community`；只写口述概述与失败形态，阶段/前提含 `unknown`，来源 `USER-ORAL-2026-12-30` + `WIKI-FLASH-MERGE` |

原 26 张卡 id 全部保留，新增后共 **28** 张；所有卡仍通过 `TechniqueLibrary` schema/来源校验且 `is_executable_for` 为 `False`。

## 4. 歧义清单（重点）

完整 91 条歧义见 `knowledge/community-terms.yaml` 每条 `ambiguities`；重点汇总：

1. **同词异体/近音**：`侧涨/侧胀/测涨`；`勾球/钩球/跳勾/四分钩球`；`胀死/涨死`；`反母/反向母体/反母体`；`跳母/跳母体`；`抽母/弹出去母体`；`后仰/后仰悬空锁/悬空锁`；`拉扯/惯性拉扯/捋球/聚球`；`留球秒合/留球/对流球`；`炸刺/扎刺`。
2. **同名/近名异招或层级冲突**：
   - `弓箭`：口述“贴边射分/贴边四分射向队友前合球点” vs Wiki“母体升级版/远距离转移大球” vs 摘要“三角合球阴影区”。
   - `勾球`：口述“绕边跳二分/四分/八分/十六分” vs XHS“旋转合球+锁球+点吐”。
   - `大炮` vs `隐弹`：口述分列、大炮含“体内炮/体外炮/弹射大炮”；M1 进阶文档写“大炮是隐弹的一种”——层级未统一。
   - `瞬移`：M1 `teleport_launch` 弹射子类 vs 口述“老说法/统称（分身+合球短时间大位移）”。
   - `侧射`：M1 `side_launch` 弹射子类 vs 口述空间运球/骗球；`反侧射` 是反向版本。
   - `射击`：Wiki 内吐射击组合 vs 口述“安全时快速运球推进”。
   - `中吐/中分/原地合`：口述并列，但是否完全等同待确认；`交叉合/交叉吐` 也保留输入/结果层歧义。
   - `倒计时`（远距离花母终结技）vs `倒数`（3-2-1 听指令口令）：近似名称不同概念。
   - `留球秒合/留球` vs `commands.zh.yaml` 的 `hold_ball` 意图：同词不同层。
   - `悬空锁` vs `ball_lock`（锁球）：都含“锁”，未证实相关。
   - `体内拐/体外拐` vs `体内炮/体外炮`：形近但不同动作。
   - `炸刺` vs `炸刺开视野`：同一碰撞底层，目的不同，拆成两个术语条目。
   - `十字架` 只是“多视为侧涨特殊形态”，归类本身带不确定性。
   - `花母/交叉花母`、`三角母` 是否同一/额外变体未证实。
   - `外包/外包蛇手` 与 `蛇手/旋转蛇手`、`外包旋转蛇手` 是否同一动作未证实。
   - `蛇手` 是单动作还是动作族（M1 已标开放问题）。
   - `反弹侧/跳骗/回马枪` 原表与记忆框架分类不一致（已按记忆框架归 `mindset` 并保留原表冲突）。
   - `拉菲冲击波` 的“拉菲”可能只是社区冠名；`冲击波` 是否同义未知。
   - `大摇杆/小摇杆/连屏/离屏` 与 E0 官方设置项没有已确认映射。
3. **明确不升级**：所有口述条目均不写成 `tested`；新增卡不含完整输入步骤/时序/角度，不可作为自动执行依据。

## 5. 验证入口

- 词条/来源/引用自动校验：`tools/knowledge/validate_terms.py` + `tests/knowledge/test_community_terms.py`。
- 动作验证：仍需按 [validation-plan.md](validation-plan.md) 的 E4（基础动作几何/时序）与 E5（四分钩球/外包/弓箭等分段录像）收集多轮录像、双人标注和受控复现；口述只能作为实验假设，不能替代证据。
- 学习顺序见一页文档 [learning-path.md](learning-path.md)。
