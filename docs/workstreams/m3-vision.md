# M3C — H.264 帧解码与屏幕状态视觉骨架（workstream: M3C-video-vision）

- 工作树：`D:\QiuQiuCopilot-wt-core`（lead 已快进到 M2 最终 main，当前起始 commit `52391d6`），分支：`feat/m2-core`。
- 范围：纯离线 Python；**未访问手机/模拟器/ADB**；仅只读使用 `D:\QiuQiuCopilot-wt-device\artifacts\` 下 ignored 截图/视频；未复制任何截图/H.264/图片入库；未修改设备 worktree、主工作区、共享文件或知识卡。
- 新增路径：`src/qiuqiu/vision/video_decode.py`、`src/qiuqiu/vision/screen_state.py`、`requirements-vision.txt`、`tests/vision/`、本文件。

## 1. 依赖与安装

`requirements-vision.txt`（不改共享 `pyproject.toml`）：

```text
av==19.1.0
numpy==2.6.0
```

实测环境：Windows、worktree `.venv`、Python 3.14.10、PyAV 19.1.0、numpy 2.6.0、pytest 9.2.0、ruff 0.17.8。ffmpeg 9.1 仅用于测试时在临时目录生成小型合成 H.264（不入库；ffmpeg 不存在时相关测试 clear skip）。

## 2. 公开 API

### `qiuqiu.vision.video_decode`

- `TimestampSource`：`pts` / `external` / `fps`，逐帧记录时间戳来源。
- `DecodedFrame`（frozen dataclass）：`index`、`timestamp_ms`、`bgr`（C-contiguous `uint8`，`(H, W, 3)` BGR）、`timestamp_source`、`width`、`height`。
- `H264FrameDecoder(source, *, input_format="h264", timestamps_ms=None, fps=None, timestamp_offset_ms=0.0, strict=True, max_frames=None)`：
  - `source` 支持 `bytes` / `bytearray` / `memoryview` / `str` / `Path`。
  - 单次遍历解码器；`__iter__` → `DecodedFrame` 生成器；`decode_all()` → 列表；`close()` 幂等；支持 `with`；耗尽、提前关闭生成器或显式 `close()` 都会关闭 PyAV container。
  - `closed` / `consumed` 状态可查；关闭后迭代抛 `DecoderClosedError`，重复迭代抛 `DecoderConsumedError`。
  - `strict=True` 默认给 libavcodec 设置 `err_detect=explode`，不静默 conceal 损坏/截断帧。
  - `max_frames` 可限制只解前 N 帧（早期停止不要求外部时间戳数量等于完整流帧数）。
- 便捷函数：`decode_h264_bytes` / `iter_h264_bytes` / `decode_h264_file` / `iter_h264_file`，参数与类一致。
- 明确错误类型：
  - `VideoDecodeError(ValueError)` 基类；
  - `EmptyVideoInputError`（空字节/空文件）；
  - `CorruptVideoError`（无 Annex-B 起始码、打开失败、无可解码帧、非法数据）；
  - `TruncatedVideoError(CorruptVideoError)`（已解出部分帧后发生截断/损坏）；
  - `DecoderClosedError`、`DecoderConsumedError`；
  - `TimestampUnavailableError`（无 PTS 且未给 `timestamps_ms`/`fps`）、`TimestampCountError`、`TimestampValueError`、`TimestampOrderError`。

**时间戳语义（重要）**：

1. 若传入 `timestamps_ms`，优先使用（来源 `external`），要求数量与解码帧数一致、有限、非负且非递减；典型来源是未来接入的 scrcpy 包头 PTS 转换。
2. 否则若容器帧有 PTS（如 MP4 测试夹具），用 `pts × time_base × 1000`（来源 `pts`）。
3. 否则必须显式传 `fps`，用 `index × 1000 / fps`（来源 `fps`，明确是合成/近似时间戳）。
4. 原始 Annex-B（scrcpy `video_animated.h264` 这类 payload 拼接文件）**没有逐帧 PTS**；两者都不给会抛 `TimestampUnavailableError`，绝不猜帧率。
5. 所有时间戳必须有限、非负、单调不减；`timestamp_offset_ms` 可平移到采集时钟。

**内存边界**：`decode_h264_file`/`decode_h264_bytes` 返回 `list` 会把全部 BGR 帧留在内存。真实 1224×2712 流每帧约 9.96 MB，296 帧约 2.95 GB；长流应使用 `iter_h264_file` / `iter_h264_bytes`（或 `max_frames`）。测试真实流使用流式迭代，不物化全列表。

### `qiuqiu.vision.screen_state`

- `ScreenPage`：`lobby` / `modes` / `rules` / `settings` / `training_tab` / `unknown`。
- `ui_state_for_page(page)`：`lobby → GameUiState.LOBBY`；`modes/rules/settings/training_tab → GameUiState.MENU`；`unknown → GameUiState.UNKNOWN`。基线**从不输出** `alive`/`dead`/`spectator`（没有局内证据）。
- `ScreenObservation`（frozen Pydantic）：`timestamp_ms`（属性 `timestamp` 为同值别名）、`ui_state: GameUiState`、`page: ScreenPage`、`confidence ∈ [0,1]`、`evidence: dict`（`baseline_version`、`features`、`reason`、命中规则与 margins 或 unknown 原因）。`is_unknown` 辅助属性。
- `ScreenStateProvider`（runtime-checkable Protocol）：`observe(frame_bgr, timestamp_ms) -> ScreenObservation`。
- `ConservativeScreenStateClassifier(min_confidence=0.60)`：实现 `ScreenStateProvider`，可解释颜色/布局规则基线，纯 numpy 离线运行。

### 与 `GameUiState` / `WorldSnapshot` 的关系

- `ScreenObservation` 是**页面级视觉观察**，不是 `WorldSnapshot`。它只回答“当前画面像哪类页面、置信度多少、依据是什么”。
- 未来 `VisionStateProvider` 可在满足帧龄、置信度、分辨率和 `GameProfile` 门禁后，把 `observation.ui_state` 填入 `WorldSnapshot.ui_state`；**纯视觉基线不生成实体、Cell、坐标、`entity_uid`、`GameProfileRef`，也不推断模式/赛季/内吐外吐**。
- `unknown` 或低置信度必须让上层进入安全停手/未知状态；不能触发宏或当成 `alive`。`WorldSnapshot.entities` 保持由未来检测器/已验证 provider 独立产生。

## 3. 解码实测结果

真实流（只读 ignored 文件，未入库）：`D:\QiuQiuCopilot-wt-device\artifacts\probe\video_animated.h264`

- 文件大小：4,071,915 bytes；ffprobe：H.264、1224×2712、`nb_read_frames=296`、`avg_frame_rate=25/1`（原始流无 PTS，容器帧 `pts=None`）。
- 实测解码：**296 帧**，流式迭代 + 每帧转 C-contiguous BGR，耗时 **4138.7 ms**（约 **71.5 fps** decode+BGR，单次 `pytest` 运行，Python 3.14.10 / PyAV 19.1.0 / numpy 2.6.0；CPU/线程调度会波动）。
- 帧尺寸/类型：`(2712, 1224, 3)`、`uint8`、C-contiguous；`timestamp_source=fps`（显式 `fps=30.0` 合成时间戳，首帧 0 ms、末帧 9833.333 ms）。该时间戳不是原始采集 PTS（原文件只保留了 payload，没有 scrcpy 包头 PTS）；M2D 文档中 29.84 FPS 是当时 scrcpy 包 PTS 口径，不能直接还原到本 raw 文件。
- 合成夹具（测试运行时由 ffmpeg 生成到临时目录，12 帧 96×64，不提交）：文件/字节解码、外部 `timestamps_ms`、显式 `fps` + offset、`max_frames`、MP4 容器 PTS 路径、资源释放/单次遍历/关闭后拒绝均有测试。
- 失败路径实测/测试：空输入 → `EmptyVideoInputError`；垃圾/无起始码/非法数据 → `CorruptVideoError`；截半流 → `TruncatedVideoError`；截尾 20 bytes → `TruncatedVideoError`/`CorruptVideoError`；外部时间戳数量不匹配 → `TimestampCountError`；时间戳 NaN/Inf/负/布尔 → `TimestampValueError`；非单调 → `TimestampOrderError`；原始流不给时间来源 → `TimestampUnavailableError`。

## 4. ScreenState smoke baseline

### 4.1 特征与规则（全部可解释、无 OCR、纯 numpy）

- 几何门禁：仅接受 1920×1080 同族的横屏 16:9 画面：`width ≥ 640`、`height ≥ 360`、`1.68 ≤ aspect ≤ 1.87`；竖屏、裁剪图、小图 → `unknown`（`unsupported_frame_geometry`）。非法帧（非 ndarray、非 HxWx3、非 uint8）→ `unknown`（`invalid_frame`）。
- 特征（像素归一化到 0..1，RGB 语义）：`mean_rgb`、`bright_fraction`、`pale_fraction`、`cream_fraction`、`center_pale_fraction`、`center_cream_fraction`、`warm_fraction`、`teal_fraction`、`navy_fraction`、顶部左/中/右页签胶囊区域 `tab_pill_fractions`（归一化区域：`(0.10–0.21, 0.23–0.33, 0.35–0.47) × (0.025–0.105)`，中心区 `0.20–0.80 × 0.22–0.80`）。
- 规则（全部条件同时满足；`confidence = min(0.98, 0.55 + 0.42 × min_margin)`，margin 为超出阈值的归一化余量）：
  - `settings`：`cream_fraction ≥ 0.40` 且 `center_cream_fraction ≥ 0.60`（浅黄绿设置面板）。
  - `lobby`：`warm_fraction ≥ 0.35` 且 `mean_r ≥ 0.45` 且 `pale_fraction ≤ 0.12`（暖色壁炉大厅）。
  - `rules`：`navy_fraction ≥ 0.12` 且 `center_pale_fraction ≥ 0.55`（深蓝底 + 中央浅色规则面板）。
  - `modes` / `training_tab`：`teal_fraction ≥ 0.35` 且顶部页签最大 `tab_pill ≥ 0.30` 且相对第二页签 `dominance ≥ 0.15` 且 `navy_fraction ≤ 0.12`（青绿模式菜单）；页签最大区在右侧 → `training_tab`，否则 → `modes`。
- fail-closed：无规则命中 → `unknown`（confidence 0）；规则命中但低于 `min_confidence`（默认 0.60）→ `unknown`（`below_confidence_threshold`，保留 `best_candidate`）；多条规则且分数差 < 0.10 → `unknown`（`ambiguous_rules`）。

### 4.2 标签、切分与指标（仅 smoke baseline）

只读使用 `D:\QiuQiuCopilot-wt-device\artifacts\m2d\` 下 ignored clean E0 截图，按**实际画面内容**标注（文件名不等于内容，例如 `18_lobby_clean.png` 实际是“荣耀回归”弹窗、`22_mode_menu_clean.png` 实际是公告弹窗、`51_default_game_settings.png` 实际是“账号设置”页）。

**Train（8 张，8/8 = 100%）**

| 标签 | 文件 | 实测预测 / 置信度 |
|---|---|---|
| lobby | `49_back_lobby.png`（主大厅壁炉） | lobby / 0.900 |
| modes | `23_mode_menu_no_popup.png`（推荐玩法模式菜单） | modes / 0.896 |
| rules | `36_star_escape_rules.png`（巨星大逃杀规则弹窗） | rules / 0.980 |
| settings | `51_default_game_settings.png`（账号设置页） | settings / 0.933 |
| settings | `52_default_game_settings_top.png`（游戏设置页） | settings / 0.924 |
| settings | `59_default_operation_top.png`（操作设置页） | settings / 0.980 |
| unknown | `01_launch.png`（更新/加载页） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `14_after_clear.png`（用户协议弹窗） | unknown / 0.000 (`no_rule_matched`) |

Train 混淆：`lobby→lobby 1`、`modes→modes 1`、`rules→rules 1`、`settings→settings 3`、`unknown→unknown 2`；无错分。

**Held-out（15 张，15/15 = 100%，加入 navy 守卫后）**

| 标签 | 文件 | 实测预测 / 置信度 |
|---|---|---|
| lobby | `07_lobby_after_close.png`（大厅+侧边菜单） | lobby / 0.947 |
| lobby | `50_lobby_menu.png`（大厅+侧边菜单） | lobby / 0.944 |
| modes | `45_after_return.png`（推荐玩法，与 23 近似，仅倒计时不同） | modes / 0.896 |
| modes | `46_peak_tab.png`（巅峰赛页签选中） | modes / 0.750 |
| training_tab | `47_training_tab.png`（训练营页签选中） | training_tab / 0.810 |
| settings | `53_game_settings_scroll1.png` | settings / 0.980 |
| settings | `60_default_operation_scroll1.png` | settings / 0.980 |
| settings | `58_game_settings_end.png` | settings / 0.980 |
| unknown | `04_after_install_wait.png`（“欢迎回家”弹窗） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `22_mode_menu_clean.png`（公告弹窗） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `24_all_modes.png`（全部玩法弹窗） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `35_star_escape_detail.png`（巨星大逃杀模式大厅） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `18_lobby_clean.png`（荣耀回归弹窗） | unknown / 0.000 (`no_rule_matched`) |
| unknown | `20_crop_label2.png`（1110×540 裁剪） | unknown / 0.000 (`unsupported_frame_geometry`) |
| unknown | `51_crop_version.png`（1100×200 裁剪） | unknown / 0.000 (`unsupported_frame_geometry`) |

Held-out 混淆（最终）：`lobby→lobby 2`、`modes→modes 2`、`training_tab→training_tab 1`、`settings→settings 3`、`unknown→unknown 7`。**rules 无 held-out 样本**（`36_star_escape_rules.png` 是唯一规则页，只能放 train；因此 15 张 held-out 不含 rules，规则的 held-out 性能未验证）。training_tab 只有 1 张，放在 held-out；其规则来自模式菜单三页签的布局先验（train 仅用 modes 页校准阈值）。

**后验修正如实记录**：在加入 navy 守卫前，held-out 为 **14/15**，错误为 `35_star_escape_detail.png`（越界页面，label=unknown）被误判为 `training_tab`（conf 0.698，unknown→training_tab 1）；其 `navy_fraction=0.272`，而真实模式/训练页为 0.004–0.055。随后增加可解释守卫 `navy_fraction ≤ 0.12`（仅青绿模式菜单允许），复评得到 15/15。**该阈值调整使用了 held-out 误报信息，因此最终数字不是盲测泛化结果；只能用于冒烟验证。**

**局限（不可声称泛化）**：

- 样本极少且全部来自同一次 clean E0 采集、同一分辨率 1920×1080、同一热更运行态（19.7.3(83001217)）；`45_after_return` 是 `23_mode_menu_no_popup` 的近重复，`07/50` 都是带侧边菜单的大厅。
- 规则页仅 1 张且只在 train；训练营仅 1 张且在 held-out；`unknown` 负例仅覆盖本次挑选的弹窗/加载/裁剪/越界页面。
- 颜色/布局阈值是手工设定，换节日皮肤、背景动画、亮度/HDR、其他分辨率/竖屏、语言或 UI 热更都可能误报或漏报；竖屏/非 16:9 一律 `unknown`。
- 不识别局内 `alive`/`dead`/`spectator`，不识别 HUD、球体、队友/敌人；没有 OCR、没有模板库、没有学习模型。
- 因而本节只能称 **smoke baseline**；任何泛化/生产可用性结论都需要更多会话、更多分辨率和独立标注集复验。

## 5. 测试结果

- `.venv\Scripts\python.exe -m pytest tests\vision`：**38 passed**（12.81s；含真实流解码、合成 ffmpeg H.264/MP4、资源释放/截断错误、合成图像分类、条件 skip 的 ignored clean E0 smoke 切分）。
- `.venv\Scripts\python.exe -m pytest`（全仓）：**315 passed, 2 warnings**（14.48s；警告来自 pypinyin `codecs.open` 弃用，与本工作流无关）。注：为跑通并行引入的语音测试，本 worktree `.venv` 另外本地安装了 `soundfile`/`pypinyin`，未改共享依赖文件。
- `.venv\Scripts\ruff.exe check src tests`：**All checks passed!**
- `tests/vision` 在缺少 `av`/`numpy` 时用 `pytest.importorskip` 跳过；依赖不存在于仓库的 ignored 截图用条件 skip，不依赖它们也能跑合成测试。

## 6. 失败模式与未接入部分

- **实时链路未接入**：尚未把 scrcpy socket 包头 PTS 转成 `timestamps_ms` 接入 `H264FrameDecoder`，也未接实时帧循环、`VisionStateProvider`、`WorldSnapshot` 组装、实体/球体/HUD 检测、模式/存活状态分类、OCR、TTS/callout、命令仲裁或任何宏。
- **不影响现有核心**：未修改 `src/qiuqiu/world/models.py`、`src/qiuqiu/skills/`、`src/qiuqiu/speech/`、共享 `__init__.py`/`pyproject.toml`；`qiuqiu.vision` 包仍不自动导入新模块，未安装视觉依赖时既有模块可独立工作。
- **PyAV 资源边界**：`decode_h264_*` 列表接口在长流上内存占用大；实时/长流必须使用 `iter_h264_*`，且调用方负责及时消费或关闭生成器。
- **时间戳边界**：原始 `.h264` 文件没有真实采集时间戳；接入实时 scrcpy 时必须用包头 PTS（`timestamps_ms`）而不是显式 fps 近似，否则帧龄/过期判断不可靠。
- **下一步**：
  1. 在设备链路任务卡放行后，把 scrcpy 视频包 PTS → `timestamps_ms` 接入流式解码，并输出 `DecodedFrame` 到实时 `ScreenStateProvider`；加入帧龄/置信度/分辨率 fail-closed 门禁。
  2. 扩采 clean E0 多 session、多主题/分辨率/页面的标注截图（仍只存 ignored），重做真正的 train/held-out 评估；再考虑模板/小模型或 OCR-free 特征升级。
  3. 实体/球体/UI 检测与 `VisionStateProvider → WorldSnapshot` 属于后续任务卡；本卡不实现游戏宏、不读取内存、不产出未验证坐标。
