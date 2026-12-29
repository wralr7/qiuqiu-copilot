# M3O — M3N 后真实 scrcpy 只读复测与最新帧调度

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。独占 `QiuQiuCleanE0`；**只读视频、零触摸/零控制 socket、禁止匹配/真实对局/碰手机模块**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M3N 将 1920×1080 屏幕状态分类从 p50 319.5ms 降到 49.7ms（真实 237 帧精确一致）；但 30fps 流约 33ms/帧，M3L 探针逐帧同步处理仍会积压导致 stale。需先同条件复测，再在不放宽 500ms/0.60 门禁的前提下改为最新帧/丢旧帧调度，保证消费的是最新可用画面。

## 目标

1. 先按 M3L 原参数运行同款只读探针（`ScrcpySession(video=True, control=False)`，零触摸），记录 M3N 后：总包/帧、解码/分类 p50/p95、frame_age 分布、accepted 比例/页面、stale 数。保存 ignored JSON（例如 `artifacts/m3o/baseline_after_m3n.json`）。
2. 在 `src/qiuqiu/device/vision_live_probe.py` / CLI 增加**最新的有界帧调度**（可开关，例如 `--latest-only` 或默认只读模式）：
   - 继续准确读取全部 scrcpy 包（config/keyframe/P 帧）并按 M3K 契约处理 config、关键帧依赖、PTS 单调与时钟锚定；不能在丢弃旧帧后丢掉 config 或误清 awaiting_keyframe。
   - 当解码/分类忙时只保留/处理**最新可解码帧**，明确计数跳过的旧帧/丢弃原因（如 stale-before-decode/drained-older）；不得把被丢弃帧送入分类器或伪装成 accepted；门禁阈值与 M3J/M3K/M3N 语义不改。
   - 对 PTS 已明显过期的包可在解码前跳过（仍验 PTS 单调与记录），但必须确保 config 更新、关键帧恢复与 reset 行为正确；真实流若出现异常/断流 fail-closed。
   - 再实机只读运行约 10–15s（至少 200 帧观察），记录：总包、解码帧、跳过帧、accepted/拒绝原因、accepted ratio、实际状态刷新率、accepted及decoded frame_age p50/p95/max、process 延迟、cleanup。目标：门禁不变下，处理/接受的最新帧 frame_age p95 <500ms、accepted 帧不被旧积压拖成 stale；若仍达不到，给具体数据与瓶颈，不夸大。
3. 增加无设备测试（fake packet/socket/时刻、忙时只保留最新、config/关键帧/状态/清理），保持 tests/device 132+ 通过；ruff 通过。
4. 文档 `docs/workstreams/m3o-scrcpy-latest-frame.md`：前后对比表、调度规则、丢弃计数、限制（仍页面级 smoke、无实体/坐标/HUD、无控制/对局）。结束关闭模拟器/scrcpy；不提交截图/视频/日志。

## 验收

- M3N 后真实流有同条件复测；最新帧调度在不降低门禁下避免旧帧积压，数据可复现且丢弃计数清楚。
- 零触摸、无匹配/真实对局/手机模块；测试/lint 通过，本地提交汇报。

