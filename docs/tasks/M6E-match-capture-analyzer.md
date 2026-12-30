# M6E — 真实对局录像自动分段与 E7 观察摘要（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只读 ignored M6A 录像/包时间线做分析，不提交原图/视频/个人数据；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6A 留下真实对局 H.264（`artifacts/m6a/run3/match3_capture.h264`）与包时间线 `match3_capture_packets.jsonl`（每包 index/pts_us/size/is_config/is_key_frame/header_elapsed_ms）；M6B 有 HUD/结算/其他分类器，M6D 有背景位移估计器。后续真实对局会持续产出录像，需要自动把原始捕获转成脱敏 E7 观察摘要（阶段区间/起止时间/帧数/门禁状态/位移统计），不再靠人工逐帧。

## 目标

1. 新增 `src/qiuqiu/review/match_capture.py`（或等价独立模块）：
   - 读取 H.264 文件 + ignored 包时间线 JSONL（或显式包元数据列表），校验包顺序、size 总和与 H264 文件长度、config/keyframe/frame 标记与 pts_us；不依赖猜测 fps。按非 config 包的 `pts_us/1000.0` 提供外源时间戳，解码 H264（复用现有 H264 解码器/PyAV，或逐帧解码但必须与时间线严格一一对应；帧数与非 config 包数不一致 fail-closed）。config 不产生画面帧。
   - 对每帧调用 M6B `ConservativeMatchStateClassifier`（可注入分类器/配置）；支持可选 M6D 位移估计（如成本高可默认关闭或对相邻 HUD 帧可选开启）；按连续状态切分 `MatchCaptureSegment`（state、start/end frame index、start/end elapsed/pts ms、frame count、confidence min/mean/max、reason/unresolved 标记）。
   - 产出 `MatchObservationSummary`：文件长度/帧数、HUD 段数量/总时长/帧数、result 段起止、other/loading/unknown 计数、所有状态转换边界（帧号与 ms）、HUD 有效率、已知 transition/未知项；可选 `body_motion` 统计（若启用 M6D：有效对数/零位移/非零/拒绝原因/均值范围）。**不输出原图、UID、昵称、实体坐标；不从 HUD 猜体重/模式/身份**；无法确认的字段写 unknown/limitations。
   - fail-closed：时间线缺失/损坏/长度不符/重复/回退 PTS/解码帧数不匹配/无有效画面 → 明确错误或 summary status=invalid，不产出看似可信的 E7 结论；空/全 unknown 如实报告。
2. CLI `tools/review/analyze_match_capture.py`（`--h264 --packets --out [--with-motion]`），输出脱敏 JSON；在 ignored M6A run3 上实跑：应复现 M6B 基准边界（约 HUD 607 帧/20.6s、result 821 帧、other 346、HUD→result 切换等；以实际帧数/边界为准并写文档）。输出 JSON 放 `tools/vision_bench/results/` 或 `artifacts/`？可提交脱敏聚合摘要（不含路径/原图），如 `tools/vision_bench/results/match3_e7_summary.json`（仅聚合，确认无个人数据）。
3. 测试 `tests/review/test_match_capture_analyzer.py`：
   - 用合成/伪造解码帧与元数据测阶段切分、边界、置信度、空/unknown、时间线长度/总和错误、PTS 回退/重复、帧数不匹配、config 不计帧、fail-closed；真实 M6A 文件若存在则条件 smoke，验证 summary 计数/边界与 M6B 基准一致（缺失 skip）；无设备/网络/动作/原图泄漏；全仓 1230+ 测试通过；ruff 通过。
4. 文档 `docs/workstreams/m6e-match-capture-analyzer.md`：格式契约、API、真实 run3 摘要表、与 M6B/M6D 的关系、限制（仅状态分段，无实体/模式/天梯分数；自动摘要不替代 E5 双标注或人工复核）。

## 验收

- 能离线把 M6A 捕获自动分段并产出可复核 E7 摘要，真实 run3 计数/边界与 M6B 基准一致；损坏/不匹配 fail-closed；测试/lint 通过并本地提交。
