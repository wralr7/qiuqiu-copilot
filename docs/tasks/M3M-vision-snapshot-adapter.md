# M3M — 视觉页面观察 → WorldSnapshot 的 fail-closed 适配（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/world/models.py`（`WorldSnapshot`/`GameUiState`/`StateProviderKind`/`GameProfileRef`）、`src/qiuqiu/vision/screen_state.py`（`ScreenObservation`）、`src/qiuqiu/vision/live_state.py`（`LiveVisionFrameResult`/`LiveFrameReason`）、`docs/workstreams/m3j-live-vision-pipeline.md`、`docs/workstreams/m3-vision.md`。

## 背景

M3J/M3K 已产出带帧龄/置信度门禁的页面级 `ScreenObservation`，但尚未接 `WorldSnapshot`。后续观察/语音/仲裁只能消费显式标记且通过门禁的世界快照；当前视觉没有实体、UID、坐标、模式/HUD 识别，适配层绝不能伪造这些字段。

## 目标

1. 新增 `src/qiuqiu/vision/snapshot_adapter.py`（或等价独立文件）：
   - `VisionSnapshotAdapter` / 纯函数 `observation_to_world_snapshot(...)`：输入 `LiveVisionFrameResult` 或 `ScreenObservation` + 明确 `now_ms`/`max_age_ms`（可注入）与可选 `GameProfileRef`；输出含 `WorldSnapshot` 与适配结果的不可变对象（例如 `VisionSnapshotResult(snapshot, accepted, reason, detail)`）。
   - 仅当来源为 accepted 的已知页面观察、时间戳/帧龄通过、置信度≥阈值、且 profile（若要求）匹配时，`snapshot.ui_state` 才使用观察页面状态；`timestamp_ms` 来自观察/帧 PTS，`confidence` 同上，`provider=StateProviderKind.VISION`，`provider_verified=False`，`entities=[]`，`mode` 不得猜（明确 `"unknown"` 或按已验证 profile 显式给出；无真实模式检测不得伪造）。**不创建任何 Entity/Cell，不写 UID/坐标/血量/队友/敌人/豆子**。
   - 所有拒绝（unknown/low_confidence/stale/future/geometry/解码/时钟/输入类型不对/profile 不匹配）fail-closed：返回 `accepted=False`、`WorldSnapshot.ui_state=UNKNOWN`、`stale=True`（或明确的 unknown/stale 快照）和 reason，不得保留旧已知状态；若 `WorldSnapshot` 的 `mode`/profile 约束需要，文档写清为何 `game_profile=None` 或如何处理。`WorldSnapshot.is_stale(now,max_age)` 也须对拒绝快照返回 True。
   - 可选的 `VisionStateProvider` 协议/适配（若已有接口）：只暴露 `snapshot()`/`observe`，不接真实设备/线程/语音；不修改既有 `WorldSnapshot` 模型语义。
2. 测试 `tests/vision/test_snapshot_adapter.py`：
   - 接受 known 页面 → 快照字段精确、entities 空、provider VISION/未验证、无 UID/坐标；年龄边界（等于最大年龄接受、超过拒绝、未来/负数、clock stale）、低置信/unknown/live rejected 不泄漏已知状态、profile 匹配/不匹配、非法输入、无旧状态复用；与 `WorldSnapshot.is_stale`/`is_fresh` 一致；monkeypatch 禁止网络/设备/子进程。全仓 810+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m3m-vision-snapshot-adapter.md`：API、字段映射表、拒绝语义、实体/模式仍 unknown 的证据边界、后续 M6 观察前置条件。不要提交截图/视频/模型。

## 验收

- 只把 accepted 的页面级观察转成无实体 `WorldSnapshot`；所有不确定/过期/拒绝路径 fail-closed 不回退旧状态；无设备访问；测试/lint 通过并本地提交。
