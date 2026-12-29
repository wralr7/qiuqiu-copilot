# M3Q — 真实只读流 → WorldSnapshot 观察原型（零控制）

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。独占 `QiuQiuCleanE0`；**只读视频，零触摸/零控制 socket、禁止匹配/真实对局/碰手机模块**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/vision/snapshot_adapter.py`、`docs/workstreams/m3m-vision-snapshot-adapter.md`、`src/qiuqiu/device/vision_live_probe.py`、`docs/workstreams/m3o-scrcpy-latest-frame.md`、`src/qiuqiu/vision/live_state.py`、`src/qiuqiu/world/models.py`。

## 目标

1. 复用 M3O 的成熟只读探针逻辑（真实 scrcpy 视频 socket、12字节头/PTS/config/SPS-PPS、M3K/M3J、最新帧调度、时钟对齐），将每帧 `ScrcpyVisionOutcome`/`LiveVisionFrameResult` 接入 M3M `VisionSnapshotAdapter`：
   - accepted 帧 → `WorldSnapshot`：`ui_state` 对应 lobby/menu 等页面级状态、`timestamp_ms` 来自帧/观察、`confidence` 来自观察、`provider=StateProviderKind.VISION`、`provider_verified=False`、`entities=[]`、`mode="unknown"`（无 validated profile 不猜）、`stale=False`；用 `WorldSnapshot.is_stale/is_fresh` 复核。
   - 被拒绝/被最新帧调度跳过/unknown/low_confidence/stale/geometry/错误帧 → fail-closed `WorldSnapshot(ui_state=UNKNOWN, stale=True, entities=[])` 与 reason；不得回退上一帧已知状态、不得把 skipped 帧伪装成 accepted。
   - 可新增 `SnapshotProbeAdapter`/包装器或直接在探针中注入 snapshot adapter；不修改 M3J/M3K/M3M core 语义；不产生任何触摸/控制/对局动作。
2. 在干净 QiuQiuCleanE0 做只读实机探针约 10–15s（≥200 帧观察），输出脱敏 JSON 到 ignored `artifacts/m3q/`：
   - 总包/解码帧/真实分类 accepted、skipped、rejected 分布；`snapshot` accepted 数、ui_state/provider/stale/entities 统计、entities 始终为空、timestamp/frame_age 分布、snapshot 生成耗时、最终 snapshot 字段；零 control socket/触摸/错误/清理证据。
   - 若实际页面不是 lobby（例如启动页/登录页），如实记录 unknown/reason；不得为了拿 lobby 状态发送触摸。可以等自动进入 lobby，但不导航。
3. 增加无设备测试（fake adapter/observations，覆盖 accepted→快照字段、skipped/rejected→UNKNOWN+stale、无旧状态泄漏、无实体/UID/坐标、清理），保持 tests/device 137+ 通过；ruff 通过。
4. 文档 `docs/workstreams/m3q-live-snapshot-probe.md`：接口、字段映射、真实统计、限制（仍仅页面级、无实体/HUD/坐标/模式、无控制/匹配）。结束关闭模拟器/scrcpy；不提交截图/视频/日志。

## 验收

- 真实只读 scrcpy 流产生可核验的 `WorldSnapshot` 序列（accepted 与 fail-closed unknown 分明），零触摸/零控制/未匹配；测试/lint 通过并本地提交。
