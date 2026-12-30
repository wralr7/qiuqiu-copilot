# M6D — 真实对局全局画面位移估计器（离线，基于 M6A 帧）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`，基线：`3cf76ab`。
- 范围：**离线**只读视觉估计；**未访问设备/模拟器/ADB/网络、未调用 LLM/执行动作、未发送输入**；只读 ignored `artifacts/m6a/run3/` 的 H.264/时间线做分析/基准；**未提交原图/视频/模型/个人数据**。
- 新增：`src/qiuqiu/vision/playfield_motion.py`、`tests/vision/test_playfield_motion.py`（23 项）、`tools/vision_bench/run_playfield_motion_bench.py`、脱敏聚合 `tools/vision_bench/results/playfield_motion_bench.json`、本文件。未改 M6B/M6C/M3 系列门禁、`knowledge/*.yaml`、共享文件或设备/语音代码。
- 依据：M6C 的 `playfield_change_ratio` 只知像素变化比例、不知方向/位移；M6A run3 真实帧（H.264 1774 帧，607 视觉 HUD 帧，含结算/大厅/过渡）用于离线分析。

## 1. 定位、符号约定与不声称的内容

本模块估计**相邻两帧之间画面内背景内容的整体平移**，输出 `(dx, dy)` 像素、方向/大小、置信度、耗时与可解释特征摘要，作为移动验证的只读证据之一。它：

- **不做球体/角色检测**，不给出角色绝对位置、速度、朝向或相机参数；
- **背景平移 ≠ 角色绝对位移**。相机跟随时，角色移动方向通常与背景平移方向**相反**（例：背景向右移动可能对应角色向左移动）；相机是否跟随、跟随方式和灵敏度必须由真实移动实验实测，本模块不假设也不验证相机行为；
- 不产生任何动作/控制/语音，不修改 M6B HUD 分类器、M3 系列门禁或 `WorldSnapshot`；
- 只输出不可变 `MotionEstimate`（数值/证据摘要），不返回/保存原图，不输出 UID/昵称/本机路径。

**符号约定**（`claim_scope = "background_translation_only"`，模块常量 `DISPLACEMENT_CONVENTION` 同步记录）：

- `dx_px > 0`：背景内容在**当前帧相对上一帧向右**移动；`dx_px < 0` 向左。
- `dy_px > 0`：向下移动；`dy_px < 0` 向上。
- 坐标原点左上、+x 向右、+y 向下（与 `world/geometry.py`/M6B 一致），单位为**全分辨率像素**。
- `direction_deg`：0..360 顺时针从 +x 起算的位移方向；`direction_label`：中文八方向（右/右下/下/左下/左/左上/上/右上）；零位移时 `direction_deg=None`、`direction_label="静止"`。

## 2. API 与配置

### `PlayfieldMotionConfig`（frozen Pydantic，`extra="forbid"`、禁止 NaN/Inf）

| 字段 | 默认 | 语义/校验 |
|---|---|---|
| `safe_crop` | `(0.20, 0.78, 0.10, 0.88)` | 归一化 `(x0,x1,y0,y1)`；`0<=x0<x1<=1`、`0<=y0<y1<=1`；默认像素原始框 `x=384..1498, y=108..950`，按 factor=4 向下裁剪为 `(384,1496,108,948)`。用于排除右上小地图、左上护盾/麦克风、顶部状态、右下按钮/底部边缘。 |
| `downsample_factor` | `4` | 严格 int ∈ [1,8]；crop 先按 factor 取整裁剪，再按 factor×factor 面积平均降采样；降采样后尺寸须 ≥32×32。 |
| `min_texture_std` | `8.0` | 灰度降采样 crop 标准差下限（>0，<=255） |
| `min_contrast_range` | `15.0` | 灰度 `p95-p5` 对比度下限（>0，<=255） |
| `min_confidence` | `0.60` | 相关置信度下限（[0,1]） |
| `min_peak_correlation` | `0.10` | 绝对相关峰值下限（[0,1]）；防止低峰值假峰 |
| `min_aligned_similarity` | `0.90` | 按整数位移对齐后的重叠区域 Pearson 相似度下限（[0,1]） |
| `max_aligned_mean_abs_diff` | `12.0` | 对齐后重叠区域平均绝对灰度差上限（>0） |
| `max_displacement_px` | `64.0` | 全分辨率欧氏位移搜索上限（>0，且 <=0.45×min(crop 宽,高)） |
| `zero_motion_epsilon_px` | `0.10` | 估算幅值 <= 此值才归零并标记“静止”（>=0，<=max_displacement_px） |

非法配置（crop 顺序/范围/过小、factor 越界、负值/NaN/Inf/bool/字符串、单边缺失、max_displacement 超 crop 搜索范围、额外字段）在构造/`model_validate` 时 `ValidationError` 显式拒绝。

### `MotionEstimate`（frozen，`extra="forbid"`）

- `claim_scope: "background_translation_only"`
- `valid: bool`、`reason: MotionReason`（`ok`、`invalid_frame`、`unsupported_frame_geometry`、`invalid_timestamp`、`timestamp_non_monotonic`、`low_texture`、`low_contrast`、`low_correlation`、`low_peak_correlation`、`displacement_out_of_range`、`scene_change_or_low_similarity`）
- `timestamp_ms: int | None`
- `dx_px: float | None`、`dy_px: float | None`、`magnitude_px: float | None`、`direction_deg: float | None`、`direction_label: str | None`
- `confidence: float`（无效=0）；`elapsed_ms: float`（本次估计耗时，含预处理/FFT/校验，毫秒）
- `evidence: dict[str, Any]`：`crop_px`、`downsample_factor`、`downsampled_shape`、`texture_std_prev/curr`、`contrast_range_prev/curr`、`peak_value`、`second_peak_value`、`peak_ratio`、`confidence_measured`、`aligned_similarity`、`aligned_mean_abs_diff`、`overlap_fraction` 等；无效时仍保留已测特征，**不包含猜测位移字段**。

### 函数与类

- `estimate_playfield_motion(prev_bgr, curr_bgr, timestamp_ms: int | None = None, config: PlayfieldMotionConfig | None = None) -> MotionEstimate`
  - 纯函数、无状态；输入必须是 uint8 BGR `(1080,1920,3)`，否则 fail-closed（`invalid_frame`/`unsupported_frame_geometry`）；不修改输入数组。
  - `timestamp_ms` 可选；提供时必须是**非负严格 int**（拒绝 bool/float/字符串/NaN），仅存入结果用于消费方排序；缺失为 `None`。纯函数不强制跨调用单调。
  - `config` 必须是 `PlayfieldMotionConfig` 或 `None`，其他类型抛 TypeError。
- `PlayfieldMotionEstimator(config=None)`：持有配置；`.estimate(prev, curr, timestamp_ms=None)` 在可选时间戳上强制**跨调用严格递增**（`timestamp <= last` → `valid=False, reason=timestamp_non_monotonic`，不返回猜测位移；非法时间戳也不更新 last；无时间戳调用不改变 last）。`config`/`last_timestamp_ms` 只读属性。
- `MotionGate(motion_config=None, match_config=None)`（可选 M6B 配合示例）：
  - `.evaluate(prev_bgr, curr_bgr, *, prev_hud: MatchStateObservation, curr_hud: MatchStateObservation, timestamp_ms=None) -> MotionGateResult`。
  - 仅当两端都是 `IN_MATCH_HUD`、两端 confidence >= M6B `match_config.min_confidence` 且运动估计 `valid=True` 时 `usable=True, reason="ok"`；否则 `usable=False` 并给出 `prev_not_hud`/`curr_not_hud`/`hud_low_confidence`/`motion_invalid`，`estimate` 仅在运动阶段 invalid 时保留（无效估计）或成功时保留。结果无动作字段，**`usable=True` 只是位移证据可用，不是输入/动作许可**。

## 3. 算法（numpy FFT phase correlation + 可解释 fail-closed 门禁）

1. **帧校验**：uint8 BGR、1920×1080、3 通道；不符 → `INVALID_FRAME` / `UNSUPPORTED_FRAME_GEOMETRY`。输入数组只读（测试验证不变）。
2. **安全 crop + 灰度 + 降采样**：按 `safe_crop` 转为像素、按 factor 取整裁剪；`0.299R+0.587G+0.114B` 转 float32 灰度；factor×factor 面积平均降采样（默认 4 → 278×210）。默认 crop 避开右上小地图/左上护盾麦克风/顶部状态/右下按钮/底部边缘，但仍包含画面中央球体/文字等前景；不做 HUD 分类（由 M6B 负责）。
3. **纹理/对比度门**：prev/curr 都需 `std >= min_texture_std` 且 `p95-p5 >= min_contrast_range`；否则 `LOW_TEXTURE` / `LOW_CONTRAST`。平面/纯黑/纯白/闪白/低对比画面 fail-closed。
4. **FFT phase correlation**：
   - 对两帧灰度各自减去均值并乘 2D Hann 窗，`rfft2`；交叉功率谱 `F_curr * conj(F_prev)`，逐频点归一化为单位相位（`cross /= |cross|+1e-9`，DC 置 0）；`irfft2` 得相关面。
   - 全局峰值 `(peak_y, peak_x)` → 有符号整数位移（超过半宽/半高按 wrap 转负）；`peak_value = corr[peak]`。
   - **次峰**：排除峰值 ±2 降采样像素邻域后的最大值 `second_peak`；`confidence = clamp(1 - second_peak/peak_value, 0, 1)`（峰值/次峰比越高越接近 1；`peak<=0` 时 0）。
   - **亚像素**：对峰值 x/y 方向 3 点抛物线拟合（偏移限制 ±0.5 降采样像素），再乘 factor 得全分辨率 `dx/dy`。
5. **阈值门（按序）**：`confidence < min_confidence` → `LOW_CORRELATION`；`peak_value < min_peak_correlation` → `LOW_PEAK_CORRELATION`；`hypot(dx,dy) > max_displacement_px` → `DISPLACEMENT_OUT_OF_RANGE`。
6. **对齐一致性/切换拒绝**：用整数峰值位移 `(sx,sy)` 对齐两帧重叠区域，计算 Pearson `aligned_similarity` 与 `aligned_mean_abs_diff`（灰度，未窗化）；若 `similarity < min_aligned_similarity` 或 `mean_abs_diff > max_aligned_mean_abs_diff` → `SCENE_CHANGE`。该门用于拒绝**叠加式切换**（如 HUD→结算覆盖：背景相同导致相位峰值高、但顶部白字/面板已出现，相似度/差异下降）以及白闪/加载/排队/菜单等大幅切换。
7. **输出**：幅值 <= `zero_motion_epsilon_px` → dx=dy=0.0、magnitude=0、direction_deg=None、direction_label="静止"；否则 dx/dy/magnitude 保留 2 位小数，方向按像素向量 atan2 八方向取整（45° 半开扇区，22.5° 边界归顺时针下一个方向）。**零位移仅在纹理/对比度/峰值/置信度/相似度门均通过时有效**；否则 fail-closed，不猜测位移。

失败优先级与输出：任何 `valid=False` 时 `dx_px/dy_px/magnitude_px/direction_deg/direction_label=None`、`confidence=0.0`，`reason` 明确，evidence 保留已测特征（不含候选 dx/dy）；`elapsed_ms>=0`。

## 4. M6A run3 真实基准（1773 相邻对）

脚本 `tools/vision_bench/run_playfield_motion_bench.py` 只读 ignored run3 H.264/包时间线，流式解码 1774 帧、逐相邻对调用估计器（时间戳为当前帧 `header_elapsed_ms` 取整），输出脱敏 JSON（无原图/路径）。帧边界沿用 M6B 审计：other 0..345（346 帧）、HUD 346..952（607 帧）、result 953..1773（821 帧）；相邻对：other-other 345、HUD-HUD 606、result-result 820、跨边界 transition 2（345→346、952→953），合计 1773。

| 相邻对类别 | 对数 | 有效 | 有效率 | 无效原因 | 观察 |
|---|---:|---:|---:|---|---|
| HUD–HUD (346..952) | 606 | **583** | **96.20%** | low_correlation 17；scene_change 6 | 583 个有效对中 **569 个零位移**；14 个有效非零对集中在 **frames 901–947**（对手/球体活动窗口），全部为“右”、幅值 0.1–**13.03px**；dx/p95=0、dy/p95=0；confidence min 0.743 / mean 0.992 |
| Result–Result (953..1773) | 820 | **812** | **99.02%** | low_correlation 2；scene_change 6 | 有效对中 471 零位移 + 341 极小“下”向移动（dy p95=0.44/max=0.54px，UI 微动/动画）；**不满足 MotionGate（两端非 HUD）**，不作为对局移动证据 |
| Other–Other (0..345) | 345 | **331** | **95.94%** | low_correlation 7；scene_change 7 | 324 零位移 + 7 极小非零；包含菜单/排队/加载页静态对及切换被拒对 |
| Transition (跨边界) | 2 | **0** | **0%** | low_correlation 1（loading→HUD）；scene_change 1（HUD→result overlay，similarity 0.8847） | 两边界切换均 fail-closed |
| **总计** | **1773** | **1726** | **97.35%** | low_correlation 27；scene_change 20 | 有效对中 zero_motion 1364、nonzero 362；有效 confidence min 0.743 / p50 0.991；overall 延迟 p50 **71.68ms** / p95 **85.11ms** / min 46.67 / max 142.02 / mean 72.50ms（本机离线 observe，非实时端到端） |

**已知切换对（6/6 全部被拒，`switch_pairs.rejected=6/6`）**：

| 切换 | 帧对 | 结果 | reason / 关键证据 |
|---|---|---|---|
| menu→浅色过渡 | 188→189 | 拒绝 | low_correlation |
| 浅色过渡→排队 | 196→197 | 拒绝 | scene_change_or_low_similarity（aligned_similarity 0.9831 但 aligned MAD 46.495>12，颜色/背景大幅变化被 MAD 门拒绝） |
| 排队→加载 | 326→327 | 拒绝 | low_correlation |
| 加载→首个 HUD | 345→346 | 拒绝 | low_correlation |
| HUD→结算覆盖 | 952→953 | 拒绝 | scene_change_or_low_similarity（similarity 0.8847<0.90；相位峰值高但叠加文字已出现） |
| 结算覆盖→稳定结算 | 960→961 | 拒绝 | low_correlation |

**对“角色未动/相机静止”的诚实观察**：

- M6A 本局 **没有发送任何对局内输入**，玩家未执行移动；HUD 相邻对中绝大多数（569/583 有效对）为有纹理的零位移，符合画面基本静止。
- 但 14 个有效非零 HUD 对集中在对手/球体进入画面的窗口（frames 901–947），全部报告小幅“右”移（最大 13.03px）。这**不能**当作角色移动或相机平移证据：更可能是前景球体/昵称/粒子/背景动画影响了全局相位相关，或存在微小画面变化。它们通过纹理/峰值/相似度阈值，说明单纯全局平移法对**前景运动/局部动画**并非完全免疫；因此 MotionGate 必须结合 M6B HUD 门禁并仅作只读证据，且文档不把它解释为移动成功。
- Result–Result 中 341 个有效非零对均为极小纵向移动（max 2.2px），来自结算面板细微动画；同样被 M6B 门禁排除。
- 真正的**角色移动 + 相机跟随**尚未实测（M6C 仍因排队未成局/无移动数据）；相机行为、符号方向是否与角色移动相反、位移比例均待后续真实受控移动实验标定，不能从本基准推断。

## 5. 测试与验证

新增 `tests/vision/test_playfield_motion.py`：**23 passed**，覆盖：

- 配置默认值/合法自定义；全部非法配置（crop 顺序/越界/过小、factor、阈值越界/NaN/Inf/bool/字符串、max_displacement 超范围、额外字段）显式 `ValidationError`；
- 非法帧（None/非数组/灰度/RGBA/float dtype/720p/1280×1080）与非法 timestamp（负/bool/float/NaN/Inf/字符串）双侧 fail-closed、位移字段 None、confidence 0、合法 timestamp 保留、输入数组只读；
- 合成带限纹理帧：零位移有效（dx=dy=0、direction_label="静止"、direction_deg=None、高置信、无图像/UID 字段）；8 个方向整数平移（±8/±10px）验证符号约定 `+dx 右/+dy 下`、八方向标签、幅值/角度/置信度与容差；Fourier 亚像素平移（3.5/2.25、-6.25/1.5 px）验证亚像素输出与方向；
- 低纹理/纯色/低对比/高阈值 fail-closed；低置信、低峰值、严格 similarity、严格 aligned MAD 边界；无关纹理、白屏/闪白、大块叠加、超 max_displacement（80px 与自定义 4px）全部拒绝且不返回猜测位移；
- crop 边界：在 crop 外绘制极端 HUD/边缘块不改变结果（crop_px 断言 `[384,1496,108,948]`），自定义 crop `[480,1440,162,918]` 生效；
- `PlayfieldMotionEstimator` 严格递增 timestamp（重复/倒退→`timestamp_non_monotonic`，非法 timestamp 不更新 last，无 timestamp 不改变 last，后续合法递增可恢复）；纯函数可重复同 timestamp；
- `MotionGate`：双端高置信 HUD + 有效运动→usable/OK；prev/curr 非 HUD、低置信 HUD、无效运动（白屏）→对应不可用原因且无动作字段；构造类型校验；
- `MotionEstimate`/`MotionGateResult` frozen/extra forbid；
- 条件读取 ignored M6A e7 关键帧：15s vs 20s HUD 静态对有效零位移；HUD vs 结算覆盖/稳定结算/队列、覆盖 vs 稳定结算均拒绝；
- 基准 JSON 完整性校验（1774 帧/1773 对、各类有效数/原因、14 个有效非零 HUD 对 frames 901–947、switch 6/6 拒绝、阈值/ latency、无路径/原图/个人数据）；
- AST 检查 `playfield_motion.py` 不导入 socket/subprocess/urllib/http/requests/httpx/openai/anthropic/transformers/torch/llm/av/设备/语音/运行时/技能/动作包。

全仓 `pytest --tb=short`：**1230 passed, 2 skipped**；`ruff check src tests tools`：**All checks passed!**；未访问设备/网络，未执行动作，未提交原始素材。

## 6. 局限、失败模式与下一步

- **单局、短时、无移动、单主题**：仅 M6A run3 一局约 20.6s 的 `极限大逃杀（迷雾危机）` 单人局（无输入、玩家未移动、一个皮肤/主题、clean E0 1920×1080/0 旋转、运行态 19.7.3）；不能泛化到其他模式/皮肤/版本/分辨率/长对局；未验证真正角色移动时的背景平移与相机跟随。
- **背景平移 ≠ 角色绝对位移**：全局画面位移可能来自角色、相机、球体/对手/粒子动画、UI 动画或场景切换；本模块不检测球体/玩家，不提供绝对位置、速度、朝向；相机跟随时方向可能与角色移动相反，路径/倍率未知。**不能单独授权输入或判定移动成功**。
- 安全 crop 仍含中央前景球体/昵称；对手/前景运动可能导致相位相关偏差（14 个有效非零 HUD 对即为证据）。若后续真实移动实验显示偏差过大，可评估：前景掩码（排除中央球/昵称）、边缘/特征点法（ORB/光流）、更高分辨率、多区域中位数等；不得用放宽阈值/硬凑有效率的办法掩盖。
- `min_aligned_similarity`/`max_aligned_mean_abs_diff` 只能检测已对齐后的相似度/差异，对周期性重复纹理或大半个画面被遮挡等仍可能误判；继续保留 fail-closed 语义。
- 离线延迟约 72ms/对（p50），主要花在 1080p crop 转灰度/统计/FFT；不是实时保证，未测设备端到端延迟；若接入实时流需优化或降频，且不得放宽估计门禁。
- 未接入 M6C runner/设备控制/语音/MotionSnapshot；下一步需在获授权的真实受控移动实验（M6C runner 成局后）采集有/无输入、已知方向/时长的 HUD 序列，标定相机行为、背景位移符号/比例与前景偏置，再决定是否将其作为移动验证的辅助证据。
