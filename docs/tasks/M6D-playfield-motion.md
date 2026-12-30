# M6D — 真实对局全局画面位移估计器（离线，基于 M6A 帧）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只读 ignored M6A 真实帧/H264 做分析/基准，不提交原图/视频；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6C 已实现 HUD 门禁真实对局基本移动/停止 runner，但实机尚未成局，位移验证目前只用了 `playfield_change_ratio`（像素变化比例，不知道方向和位移）；M6A 真实帧（`artifacts/m6a/run3/` ignored）含 606 个 HUD 帧和结算/大厅帧。需要一个离线、保守的全局画面位移估计器，用相机跟随背景的平移来辅助验证移动（注意：游戏视角/相机行为需真实实测，不能直接等同于角色位移）。

## 目标

1. 新增 `src/qiuqiu/vision/playfield_motion.py`（或等价独立文件）：
   - `PlayfieldMotionConfig`：1920×1080/0 旋转 E0 前提；可配置安全 crop（排除右上小地图、左上护盾、右下按钮、顶部状态/底部边缘），灰度降采样尺度（如 1/4）、最小纹理/对比度阈值、最低相关置信度、最大位移/搜索范围；非法配置显式拒绝。
   - `estimate_playfield_motion(prev_bgr, curr_bgr, timestamp_ms: int | None, config) -> MotionEstimate`（或类 API）：输入两帧连续 BGR，校验尺寸/类型/具体 crop；使用 FFT phase correlation 或等价 numpy 方法估计全局平移 `(dx, dy)` 像素、位移方向/大小、置信度（峰值/次峰比等可解释指标）；不做真球体检测/不声称角色绝对位置。
   - **fail-closed**：非法帧/crop 无纹理/低对比度/低置信度/零位移不可靠/画面大幅切换（结算/加载/闪白）→ `valid=False`/reason，不返回猜测位移；时间戳非必需但若提供须合理/单调（说明 API 契约）。方向约定明确（背景平移 dx/dy 符号及“相机跟随下可能与角色移动相反”的说明）。
   - 可选 `MotionGate`/与 M6B HUD 分类器配合示例（不修改 M6B/M3 系列门禁）：只有在两端帧都为高置信 HUD 且估计有效时才作为位移证据；不产生动作。
2. 离线基准/分析（ignored M6A run3 H264/帧，若存在）：
   - 对真实 HUD 相邻帧、结算覆盖/稳定结算、入场/匹配过渡帧做统计：估计有效率、dx/dy 分布、置信度/耗时、错误切换帧被拒数；说明短局中角色未动/相机静止时的观察；如真实帧纹理不足导致大部分无效，诚实记录并评估是否需要更高分辨率/边缘特征/特征点法，不可硬凑。
   - 工具 `tools/vision_bench/run_playfield_motion_bench.py` 输出脱敏聚合 JSON 到 `tools/vision_bench/results/playfield_motion_bench.json`（无原图/路径）；性能指标（p50/p95）。
3. 测试 `tests/vision/test_playfield_motion.py`：合成纹理/噪声帧精确平移（多方向/亚像素/零位移）、无纹理/低对比度/尺寸不符/非法配置、crop 边界、大幅切换/闪白低置信 fail-closed、与实际 M6A 忽略帧（若存在）一致性 smoke、无设备/网络/动作导入；全仓 1180+ 测试通过；ruff 通过。
4. 文档 `docs/workstreams/m6d-playfield-motion.md`：API、符号约定、crop/算法、真实基准、局限（不是球体/角色追踪，相机行为待真实移动实测，不能单独授权输入）；不提交图像/视频/模型/个人数据。

## 验收

- 合成平移可复现、无纹理/切换/异常 fail-closed，真实 M6A 上有诚实基准；无设备/网络/动作；测试/lint 通过并本地提交。
