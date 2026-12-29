# M3N — 屏幕状态分类器延迟优化（保持门禁与判定语义）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；可只读使用 ignored 截图作基准，不提交原始截图/视频/模型。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M3L 真实 scrcpy 视频只读实测（QiuQiuCleanE0，1920×1080，273 帧）证明 M3K/M3J 的协议、PTS、config/SPS-PPS 与解码链路全通（0 protocol/adapter/decode 错误），但 `ConservativeScreenStateClassifier.observe` 单帧 p50 ≈306.5ms / p95 ≈333ms，导致 244/273 帧 stale、accepted 仅 29/273。根因是全帧 `astype(np.float32)/255` 及多份全帧布尔/浮点掩码分配；不得靠放宽 500ms 或降低置信度门禁来掩盖。

## 目标

1. 优化 `src/qiuqiu/vision/screen_state.py`（及必要的等价辅助）：
   - 保持 `ConservativeScreenStateClassifier` 公开 API、特征语义、规则阈值、`ScreenObservation` 结果与 fail-closed 行为；避免全帧 float32 归一化和不必要的大数组分配，优先使用 uint8/int16 比较、就地/分块/少量视窗统计等可解释实现。
   - 目标：在真实 1920×1080 帧上 `observe` p95 显著降低（尽量 ≤50ms；若硬件限制下无法达到需给出每步 profile 与最佳结果），且不得增加误报/漏报或把 unknown 变 known。
   - 如为性能引入可选快速路径，默认必须保持安全语义；任何近似/降采样都需在文档说明误差与对照结果，不能悄悄改变规则。不要修改 M3J/M3K 门禁阈值。
2. 基准/回归：
   - 新增 `tools/vision_bench/run_screen_state_latency_bench.py` 与脱敏 JSON `tools/vision_bench/results/screen_state_latency.json`：在真实 1920×1080 截图（可只读 `D:\QiuQiuCopilot-wt-device\artifacts\m3f` 或 `m3h` 中已有帧；无 Pillow 则可运行时解码已有 H264/生成合成帧，原始图不入库）上测优化前后 p50/p95/内存分配与每页判定/置信度是否一致。
   - 扩展/新增测试：特征值与规则结果在多个真实/合成帧上保持一致、阈值边界、unknown/low-confidence/非法输入、资源只读；全仓既有 917+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m3n-screen-state-latency.md`：瓶颈分析、优化前后延迟表、决策一致性证据、仍为 smoke 分类器（不宣称泛化/实体检测）与真实链路再测步骤。不访问设备/不提交图片。

## 验收

- 在真实 1920×1080 帧上分类延迟明显下降且判定/置信度不劣化；门禁阈值未放宽；测试/ruff 通过并本地提交。

