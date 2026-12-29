# M3N — 屏幕状态分类器延迟优化（保持门禁与判定语义）

- 工作树：`D:\QiuQiuCopilot-wt-core`，分支：`feat/m2-core`。
- 范围：离线优化 `ConservativeScreenStateClassifier` 的 1080p 特征提取；**未访问设备/模拟器/ADB/网络**；只读使用 ignored 截图做基准，未提交原始截图/视频/模型；未修改 M3J/M3K 500ms/0.60 等门禁阈值。
- 修改：`src/qiuqiu/vision/screen_state.py`（仅内部 `_extract_features` 实现与私有整数常量/辅助；公开 API、常量、特征键/语义、规则阈值、置信度公式、unknown/fail-closed 均未变）。
- 新增：`tests/vision/test_screen_state_latency.py`（7 项）、`tools/vision_bench/run_screen_state_latency_bench.py`、脱敏 JSON `tools/vision_bench/results/screen_state_latency.json`、本文件。

## 1. 瓶颈分析（M3L 实测与复现）

M3L 真实 scrcpy 视频探针（QiuQiuCleanE0，1920×1080，273 帧）证明协议/PTS/decode 链路全通，但 accepted 仅 29/273、244/273 为 `frame_stale`，主因是 `ConservativeScreenStateClassifier.observe` 单帧 p50 ≈306.5ms / p95 ≈333ms。旧 `_extract_features` 每次：

- `image.astype(np.float32) / 255.0` 生成整帧 float32 RGB；
- 对 3 个通道重复做 `maximum/minimum`、`spread`、7 组全帧比较（bright/low_sat/pale/cream/warm/teal/navy/tab_pale），同时保留多份 2 MB 级布尔掩码与浮点临时数组；
- 再对掩码求均值和三个顶部区域切片。

本机复现（237 张 ignored 真实 1920×1080 PNG，冻结旧实现）：p50 **319.5ms** / p95 **351.4ms**（min 236.7 / max 375.8 / mean 314.5ms），与 M3L 观察一致。

## 2. 优化实现（精确、可解释、无近似）

阈值全部是从旧 float32 归一化比较推导出的**逐像素精确等价整数条件**（非近似、无降采样、无阈值改动）：

| 旧 float32 条件 | 整数等价条件 |
|---|---|
| `max_channel > 0.72` | `max >= 184` |
| `spread < 0.18` | `spread <= 45` |
| `max_channel > 0.65`（tab_pale） | `max >= 166` |
| `spread < 0.25`（tab_pale） | `spread <= 63` |
| `max_channel < 0.40`（navy） | `max <= 101`（`float32(102)/255 == 0.40`，不满足 `< 0.40`） |
| `red > 0.30` / `green > 0.30` / `blue > 0.15` | `r >= 77` / `g >= 77` / `b >= 39` |
| `red > blue + 0.04` | `r - b >= 11` |
| `green > blue + 0.03` | `g - b >= 8`（用 `g > b+7`，由 `rb>=11` 守卫避免 uint8 wrap 误判） |
| `red > green + 0.06` | `r - g >= 16` |
| `red > blue + 0.15` | `r - b >= 39` |
| `green > red + 0.08` | `g - r >= 21` |
| `blue > red + 0.03` | `b - r >= 8` |
| `blue > red + 0.08` | `b - r >= 21` |

实现要点（`_extract_features`）：

- **只读 uint8 通道视图**（`image[...,0/1/2]`），不再整帧转 float32；用 `np.maximum/minimum` 得到 max/min，uint8 减法得到 spread（无下溢）。
- 每 48 行分块处理：块内用 `np.subtract(..., dtype=np.int16)` 计算 `r-b`/`r-g`（只算 2 个 int16 diff），用 uint8 比较阈值生成 bright/pale/cream/warm/teal/navy 掩码并立即 `np.count_nonzero` 累加计数；分块临时数组小、缓存友好，不保留任何全帧布尔/浮点掩码。
- `tab_pale` 不再计算整帧掩码，只对三个小页签区域切片计算（与旧 `_region_fraction` 完全相同的区域边界取整）。
- 中心区 pale/cream 直接对已生成的块内掩码切片计数，不重复计算条件。
- 通道均值由整数和计算 `sum / (N*255)` 后 `round(...,4)`；分块累加使用 uint32（极大宽度自动回退 uint64 防溢出）。在全部 237 张真实帧与随机/极值合成帧上，特征字典（含 4 位小数均值/占比）与旧 float32 实现逐项完全一致。
- `ConservativeScreenStateClassifier.observe` 的控制流、阈值常量、候选规则、`confidence = min(0.98, 0.55 + 0.42*min_margin)`、ambiguous/low-confidence/unknown 判定及证据结构完全未变；仅 `_extract_features` 内部实现替换。`ScreenObservation`/`ScreenPage`/`ScreenStateProvider`/`BASELINE_VERSION` 等公开 API 不变。

## 3. 基准结果（真实 ignored 1920×1080 帧）

命令（脱敏 JSON 提交于 `tools/vision_bench/results/screen_state_latency.json`）：

```powershell
.\.venv\Scripts\python.exe tools\vision_bench\run_screen_state_latency_bench.py
```

产物摘要（真实 237 张 1920×1080 ignored PNG；安全只读；raw image 未入库）：

| 指标（ms） | 旧实现（冻结 float32） | 新实现（uint8/int16 分块精确） | 加速比 |
|---|---:|---:|---:|
| count | 237 | 237 | — |
| p50 | 319.542 | **49.747** | **6.42×** |
| p95 | 351.372 | **55.525** | **6.33×** |
| min | 236.707 | 33.000 | — |
| max | 375.821 | 62.606 | — |
| mean | 314.483 | 49.985 | — |

- 新实现 p50 约 49.7ms，相较 M3L 实测 306.5ms 已明显降低；p95 55.5ms，未完全压到 50ms 以下（目标为“尽量 ≤50ms”）。剩余成本主要来自 numpy 每次 observe 对 ~2M 像素的多次逐元素整型比较/差值运算（见下 profile），未通过放宽任何门禁/阈值来换取延迟。
- 基准脚本对旧实现每帧测 1 次、新实现每帧测 3 次取中位数；延迟为单机 wall-clock（min 33 / max 62.6ms 有负载波动）。

### 分步 profile（优化实现，首张真实 1080p 帧，5 次重复中位数，ms）

| 步骤 | ms |
|---|---:|
| `max_min_spread`（uint8 max/min/spread） | 13.266 |
| `diffs_int16`（r-b、r-g 两次 int16 差） | 10.498 |
| `bright_pale` | 1.077 |
| `cream` | 6.029 |
| `warm` | 3.295 |
| `teal` | 3.261 |
| `navy` | 3.204 |
| `count_nonzero` | 1.384 |
| `channel_sums`（uint32 分块求和） | 7.350 |

未单列的剩余为分块循环/中心区/顶部小区域统计与 Python 开销；整帧 profile 合计约 49ms，与端到端中位数一致。继续显著下降需要更底层的融合 kernel/并行/C 扩展或改变采样语义（本卡不允许近似/降采样），在纯 numpy 精确逐像素实现下本结果已接近本机限制。

### 判定一致性（同 237 帧）

| 项目 | 结果 |
|---|---|
| `exact_observation_matches` | **237 / 237**（整份 `ScreenObservation` 相等） |
| `feature_dict_matches` | **237 / 237**（含 `mean_rgb`/全部占比/页签占比） |
| `page_matches` / `confidence_matches` / `evidence_reason_matches` | 237 / 237 各自相等 |
| `max_confidence_abs_delta` | 0.0 |
| `mismatch_count` | **0** |
| 页面分布（旧=新） | lobby 7、modes 7、rules 1、settings 20、training_tab 2、unknown 200 |

阈值/规则/置信度/unknown fail-closed 均未改变；没有把 unknown 变 known，也没有误报/漏报。

## 4. 测试

- 新增 `tests/vision/test_screen_state_latency.py`（**7 passed**）：
  - 阈值边界显式特征断言：bright 183/184、pale spread 45/46、cream `r-b` 11/10 与 `g-b` 8/7、warm `r-g` 16/15、`r-b` 39/38、`r` 76/77、teal `g-r` 21/20、`b-r` 8/7、`g` 76/77、navy `max` 101/102、`b` 38/39、tab `max` 166/165 与 spread 63/64。
  - 与冻结旧实现的逐特征/逐观察精确对照：非 48 行对齐高度（360/720/1080）、边界值调色板随机帧、全边界纯色帧；只读 `frame.setflags(write=False)` 不修改输入。
  - unknown/低置信度（既有 borderline lobby）/严格阈值 0.99/非法帧输入 fail-closed 语义不变。
  - ignored 真实 1080p 帧（存在时）old vs new 全观察精确一致（样本 6 帧；缺失跳过）。
  - monkeypatch 禁止 `socket.socket/create_connection`、`subprocess.Popen/run`、`time.sleep`、`AdbClient/ScrcpySession/ScrcpyTouchController` 构造后分类器工作正常（无设备/网络/子进程）。
  - 校验提交的脱敏 JSON：237 帧、0 mismatch、全部匹配、页面分布一致、p50/p95 显著下降、未包含绝对路径/用户名/base64。
- 全仓：`.venv\Scripts\python.exe -m pytest --tb=short` → **933 passed, 2 skipped**；`.venv\Scripts\ruff.exe check src tests tools` → **All checks passed!**。
- 既有 `tests/vision/test_screen_state.py`（合成页面、unknown/low-confidence/非法帧/几何/时间戳/ignored smoke 切分）全部保持通过；公开 API/常量/`ScreenObservation` 未变。
- 基准脚本只读 ignored PNG（`D:\QiuQiuCopilot-wt-device\artifacts\m3f|m3h|m2d`），无设备/网络访问；无可用 PNG 时回退确定性合成帧并在 JSON 标注 `synthetic_fallback_no_ignored_frames`，不保存任何原图。

## 5. 未做/边界/后续

- **仍为 smoke 分类器**：M3C 颜色/布局规则与阈值未变，仅 clean E0 横向 1920×1080 家族的手工特征 smoke baseline；没有实体/球体/队友/敌人/刺球/HUD/UID/坐标/模式检测，也没有 OCR/学习模型，不宣称泛化。不同分辨率/主题/语言/UI 热更仍需独立数据复验。
- **门禁未放宽**：M3J 的 `max_frame_age_ms=500`、`min_confidence=0.60`、几何/旋转/unknown/PTS/解码等门禁与 M3K 适配层均未修改；未知/低置信度仍 fail-closed。
- **真实链路未在本卡重测**：本卡只做离线优化与 ignored 帧基准，未访问设备/模拟器/ADB；尚不能宣称 M3L 的 accepted ratio / frame_age 已达标。分类器 p50≈49.7ms 仍高于 ~30fps 的 33ms 帧间隔，持续 30fps 流仍可能产生排队积压（即使单帧延迟较 306ms 已降 6 倍）；必须在分离的设备任务卡中用 M3L 同款只读探针复测（同一 1920×1080、10s、同一 500ms/0.60 门禁），记录每帧 `frame_age_ms`、accepted/rejected 与 classifier 耗时，再决定是否启用任何实时/控制。
- **复测步骤**：设备 worker 以 `tools/device_probe/vision_live_probe.py` 相同只读参数（`--duration-s 10 --min-packets 150 --min-frames 30`，无 control socket/触摸）重跑，比较 accepted 数、`frame_stale`、`classifier_timing_ms` 与 `frame_age_ms` 分布；若仍积压，后续再评估事件循环异步丢帧/预过滤/并行/原生 kernel 等方案（不得降低门禁或把 stale/unknown 当实时状态）。
- **不提交素材**：只提交脱敏聚合 JSON 与基准脚本；原始 ignored 截图/视频/模型未入库。
