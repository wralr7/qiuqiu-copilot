# M3L — 真实 scrcpy 视频流 → M3K/M3J 视觉门禁只读实测

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。独占 `QiuQiuCleanE0`；**只读视频/页面观察，禁止任何触摸输入、匹配/真实对局、碰手机模块**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/vision/live_state.py`、`src/qiuqiu/vision/scrcpy_adapter.py`、`docs/workstreams/m3j-live-vision-pipeline.md`、`docs/workstreams/m3k-scrcpy-vision-adapter.md`、`src/qiuqiu/device/scrcpy.py`、`src/qiuqiu/device/scrcpy_protocol.py`、`docs/workstreams/m3-vision.md`。

## 背景

M3K/M3J 已把 scrcpy 12 字节视频包→外源 PTS→config/SPS/PPS 缓存→H.264 解码→1920×1080/0 旋转/500ms 帧龄/置信度门禁离线实现并单测通过，但**从未接真实 scrcpy 视频 socket**。真实流可能出现的 config 包数量/顺序、关键帧边界、pts_us 行为、分包/单包多 AU、分辨率旋转与延迟必须实测。

## 目标

1. 新增 `tools/device_probe/vision_live_probe.py`（或等价）：
   - 启动干净 `QiuQiuCleanE0`；**本卡禁止任何触摸输入**，只观察启动后当前页面（大厅或已有画面）即可，不为导航发送触点。
   - 用现有 `ScrcpySession(video=True, control=False)` 读取真实视频 socket 原始 12 字节头包；按精确长度读取 `meta.size` payload，转成 `ScrcpyVideoPacket`/raw 交给 `ScrcpyVisionAdapter`；`now_ms` 使用本地单调时钟（到达/判定时刻），`LiveVisionConfig` 1920×1080/0 旋转/500ms 门槛；记录 config 包序列（是否多个、pts）、关键帧/普通帧、PTS 单调性、每帧解码耗时、`frame_age_ms`、accepted/reason、页面状态分布、socket/协议错误。
   - 运行至少 ~10s 或 ≥150 个视频包/≥30 个真实画面帧（以先到者/合理超时为限），输出脱敏 JSON 到 ignored `artifacts/m3l/`（不提交）；记录真实 config 顺序、pts_us/1000、frame_age p50/p95/max、decode+gate 耗时、accepted/拒绝分布、最终 classifier 页面。若真实流与 M3K 适配假设不符（如 config+keyframe 顺序/多 AU/重复 PTS），**不要修改 core 的 M3J/M3K 文件**；记录具体包头/原因并停止结论为 blocked，供 lead 派回内核修复。
   - 若全为未知页/geometry/reason 拒绝，如实报告；不把拒绝伪装成成功，也不降低门禁绕过。
2. 为探针的纯逻辑/包循环添加无设备测试（tests/device/，fake socket/packet 流、超时/短读/EOF/截断、清理），保持现有 123+ 测试通过；ruff 通过。
3. 更新 `docs/workstreams/m3l-scrcpy-vision-live-probe.md`：实测环境、真实包序列/延迟表、accepted 状态、限制（无实体/坐标/HUD、无控制）、后续 M3M 前置。结束关闭模拟器与 scrcpy，确认无残留；不提交截图/视频/APK/日志。

## 验收

- 真实 scrcpy 视频 socket 被读取并按 M3K→M3J 门禁处理，有可复现 JSON/延迟/状态证据；与适配假设不符则诚实 blocked 并给具体证据。
- 零触摸输入、零匹配/真实对局、零手机模块操作；测试/lint 通过，本地提交汇报。
