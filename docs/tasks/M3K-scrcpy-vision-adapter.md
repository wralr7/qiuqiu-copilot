# M3K — scrcpy 视频包 → LiveVisionStatePipeline 适配层（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/模拟器/ADB/网络**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`src/qiuqiu/vision/live_state.py`、`docs/workstreams/m3j-live-vision-pipeline.md`、`src/qiuqiu/device/scrcpy_protocol.py`、`src/qiuqiu/device/scrcpy.py`（只读参考，不启动连接）、`docs/workstreams/m3-vision.md`。

## 目标

1. 新增 `src/qiuqiu/vision/scrcpy_adapter.py`（或等价独立文件）：
   - `ScrcpyVisionAdapter` 从注入的包源/包序列读取 scrcpy 视频包（复用现有 `parse_video_packet_meta` 常量与协议解析，不打开 socket、不启动进程）。输入包包含头解析后的 `pts_us`、`is_config`、`is_key_frame`、payload（或原始包 bytes + 解析器）；将 `pts_us / 1000.0` 作为**外源 PTS** 送入 `LiveVisionStatePipeline`。
   - **SPS/PPS/config 缓存与拼接**：缓存最近 config payload（可含多个 config 包，按协议顺序拼成配置段）；关键帧 AU 前拼接当前 config（若 keyframe 自身已带参数集也遵循明确规则，文档写清）；在未见过 config 前遇到普通/关键帧必须 fail-closed（明确 reason/异常），不把裸 P 帧/缺参数集包送入解码器。
   - 明确包边界/失败路径：config 包不产生画面；空 payload、畸形包头、缺失 pts、协议解析异常、PTS 倒退/重复、解码错误、缺 config、混合/截断 keyframe 均产生 fail-closed 结果或明确错误，不更新可信状态；与 `LiveVisionStatePipeline` 的 `decoder_failed`/`reset` 语义一致。
   - 保留/转发 M3J 的帧龄、几何、旋转、置信度、未知状态等所有门禁；适配层不绕过任何门禁、不猜测 FPS/时间戳、不产生实体/坐标/动作、不访问真实设备。可注入 `now_ms` 与 `LiveVisionConfig`。
2. 测试 `tests/vision/test_scrcpy_adapter.py`：
   - 运行时用小型合成 H.264（ffmpeg 或 M3J 测试夹具）封装成 scrcpy 协议视频包，覆盖 config+关键帧+后续帧、pts_us 精确转 ms、不规则 PTS、config 缓存更新、keyframe 前拼接、缺 config/坏包/PTS 倒退/重复/解码失败/reset、包源耗尽/异常、no network/subprocess/ADB 断言；验证结果走 M3J 门禁（geometry/age/low conf 等被拒）。
   - 全仓 785+ 测试保持通过；ruff 通过。
3. 文档 `docs/workstreams/m3k-scrcpy-vision-adapter.md`：API、包格式/缓存规则、失败路径、与真实 scrcpy socket 后续接入的前置条件（真实读取/线程/延迟尚未验证）。不提交视频/截图/模型。

## 验收

- 给出可复现的 scrcpy 视频包→外源 PTS→SPS/PPS 拼接→M3J 门禁的离线链路；缺 config/坏包/时间错乱全 fail-closed；无设备访问；测试/lint 通过并本地提交。

