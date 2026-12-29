# M3J — 实时视觉状态管线：带外源 PTS 的 H.264 → 屏幕状态门禁（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/vision/video_decode.py`、`src/qiuqiu/vision/screen_state.py`、`docs/workstreams/m3-vision.md`、`src/qiuqiu/device/scrcpy_protocol.py`、`src/qiuqiu/device/scrcpy.py`（只读参考，不启动连接）、`knowledge/profiles/ldplayer-clean-19.7.3.yaml` 的 1920×1080/0 旋转环境。

## 背景

M3C 已有离线 `H264FrameDecoder` 和颜色/布局 `ConservativeScreenStateClassifier`，但实时链路未接：scrcpy 视频包带 PTS、需要把 PTS 显式传给解码/状态判断，并以帧龄、分辨率、旋转、置信度做 fail-closed 门禁；当前没有实体/UID/坐标检测，不可假造。

## 目标

1. 新增 `src/qiuqiu/vision/live_state.py`（或等价独立文件）：
   - `TimestampedVideoPacket`（pts_ms、编码字节/帧数据、可选 keyframe 标记）或等价输入，明确要求**外部 PTS**，绝不猜帧率；对非单调/倒退/重复 PTS、缺失时间戳、空包/损坏包给出显式失败或 fail-closed 结果。
   - `LiveVisionStatePipeline`：接收带 PTS 的 H.264 访问单元/包（用现有 PyAV 解码或在其上做增量封装；若 PyAV 对单独访问单元有限制，可明确要求完整 access unit/关键帧边界并在文档写清），输出每帧结果：`pts_ms`、解码后的宽高（不保存/不返回原图到结果中除非调用方显式需要）、`frame_age_ms`（基于注入 `now_ms` 函数）、`ScreenObservation`/状态、`accepted` 与 `reason`。
   - 门禁：默认要求 1920×1080、0 旋转/与 profile 映射一致（可注入配置但必须显式验证）；低置信度/未知状态、帧龄超过阈值（例如默认 500ms，可配置）、PTS 倒退/重复、解码错误、尺寸不符等全部 `accepted=False` 且状态为 `unknown`/明确失败原因，绝不把过期帧当实时状态。
   - 不访问设备/网络/进程；不产生真实实体/UID/坐标/动作；不修改 `screen_state.py` 既有语义；保持帧/资源释放正确。
2. 测试 `tests/vision/test_live_state_pipeline.py`：
   - 用既有 ignored H.264 视频（仅运行时读取，不入库）或运行时 ffmpeg 合成小 H.264 测带 PTS 解码；合成/伪造 provider 测帧龄/置信度/状态/时间倒退/重复/损坏/尺寸/阈值边界；验证不猜 fps、资源关闭、无设备访问；必要时 monkeypatch 禁止 socket/subprocess/ADB。
   - 全仓 550+ 测试保持通过；ruff 通过。
3. 文档 `docs/workstreams/m3j-live-vision-pipeline.md`：API、PTS/时间戳契约、门禁矩阵、与真实 scrcpy PTS 接入的后续前置条件、仍无实体/坐标/对局控制。不要提交截图/视频/模型。

## 验收

- 带外源 PTS 的离线解码→状态门禁可复现，过期/低置信/异常全 fail-closed；没有猜测帧率或伪造实时状态。
- 测试与 ruff 通过，无设备访问，本地提交并汇报。

