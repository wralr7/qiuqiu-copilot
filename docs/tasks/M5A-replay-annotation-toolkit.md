# M5A — E5/E7 分段录像、事件对齐与双标注一致性工具（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只做离线回放/标注工具与测试；不提交截图/视频/日志/个人数据。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

[validation-plan.md](../research/validation-plan.md) §7 E5 要求对高阶动作收集成功/失败分段录像，统一阶段 `PREP/S1/S2/S3/FEED/MERGE/RESULT/ABORT`，阶段边界帧差 ≤2 帧、阶段序列一致率 ≥80% 才能推进；§9 E7 需要结构化只读观察记录。M5/M6 现在受真实对局授权/段位门禁阻塞，但可先把**离线回放与双标注一致性工具**做扎实，后续采集即可直接用，且不需要任何游戏控制。

## 目标

1. 新增独立包 `src/qiuqiu/review/`（或在批准的新文件内）实现可复用的离线回放标注模型与算法：
   - `StageLabel`（PREP/S1/S2/S3/FEED/MERGE/RESULT/ABORT）、`ReplayFrameRef(frame_index, pts_ms)`、`StageInterval(stage, start_frame, end_frame)`（起止含/半开规则明确）、`ReplayAnnotation`（schema_version、source_id 匿名标识、帧数/帧时间表或摘要、阶段区间、annotator_id 别名、success: true/false/unknown、metrics 可解释字段、notes；**拒绝 UID/昵称/本机路径/任意额外字段**）。
   - 严格校验：阶段顺序合法、区间不重叠/越界、frame/pts 单调、RESULT 与 ABORT 互斥、未知/缺失用 None 不猜；JSON 往返无损；不把社区假设升级为事实。
   - `ReplayEvent`（timestamp_ms、kind、可选 normalized x/y/pointer、label）与 `align_events_to_frames(frame_pts_ms, events)`：用 bisect 精确定位最近前帧/区间，明确边界与未来事件，不假设固定 FPS；可接受显式外源帧 PTS。
   - `build_annotation_template(...)`：由帧 PTS/帧数（可选事件、可选 E5 指标字段模板）生成带空阶段槽/保留字段的模板 JSON；若需要 contact sheet，只输出到调用方指定的临时/ignored 目录，绝不写仓库资产；无原图时也能工作。
   - `compare_annotations(a, b)`：计算逐帧阶段序列一致率、各 stage 起止帧差、边界 ≤2 帧判据、序列 ≥0.80 判据、共同/缺失/互斥 stage 报告，输出结构化 agreement（含是否 eligible、原因）；边界/帧数不一致/空标注 fail-closed 不宣称 e5 通过。
   - `AnnotationStore`/CLI `tools/review/replay_annotate.py`：`template`/`validate`/`compare` 三个子命令，读写 JSON；输出脱敏摘要；不访问设备/网络。
2. 测试 `tests/review/test_replay_annotation.py`：
   - 合法/非法区间、顺序、重叠、越界、RESULT/ABORT 互斥、未知/None、额外字段/敏感字段拒绝、JSON 往返；
   - 事件对齐边界（等于帧 PTS、帧间、早于首帧/晚于末帧、重复/非单调帧 PTS 拒绝）；
   - 双标注一致率 0.80 边界（恰好通过/低于失败）、边界差 2 vs 3 帧、缺失/多出 stage、帧数/时间表不一致、空/损坏输入 fail-closed；
   - template/CLI 临时目录往返、无设备/网络访问；全仓 938+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m5a-replay-annotation.md`：模型字段、阶段规则、事件对齐、双标注判据、CLI 示例、为何这只是工具而非动作验证/对局授权。不要提交原始视频/截图/个人数据。

## 验收

- 能在离线样本上生成模板、校验标注并对双标注计算与 validation-plan 一致的 ≤2 帧/≥80% 判据；所有不确定/损坏/敏感输入 fail-closed。
- 无设备访问、无动作执行、测试/lint 通过，本地提交并汇报。

