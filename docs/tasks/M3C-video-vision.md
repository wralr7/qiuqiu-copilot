# M3C — H.264 帧解码与屏幕状态/视觉骨架（离线）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 已快进到 M2 最终 main），分支 `feat/m2-core`。**禁止访问手机/模拟器/ADB**；可只读访问设备 worktree 的 ignored 截图/视频作分析，不得修改设备 worktree。只编辑分配路径，不改共享文件/主工作区；完成后写本 worktree 的 `ops/local/worker-report.md`、本地提交并汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/architecture.md`、`docs/research/e0-client-19.6-clean.md`、`src/qiuqiu/world/models.py`、`src/qiuqiu/device/scrcpy.py`、`docs/workstreams/m2-device.md`。

## 目标

1. **帧解码适配**：新增 `src/qiuqiu/vision/video_decode.py`（只拥有 vision 新文件），把 scrcpy 录出的 Annex-B H.264 字节流/文件解码为带时间戳的 BGR 帧（优先 PyAV；或 OpenCV；依赖写入 `requirements-vision.txt`，不改共享 pyproject）。支持从文件/字节序列读取、资源释放、损坏/截断输入的明确错误。测试用小型合成 H.264（ffmpeg 在本地生成，不提交大文件）或本机已存在的 `D:\QiuQiuCopilot-wt-device\artifacts\probe\video_animated.h264`（只读，存在则测真实流，否则 skip 并说明）。不要提交 H.264/图片。
2. **屏幕状态接口与基线**：新增 `src/qiuqiu/vision/screen_state.py`，定义 `ScreenObservation`（timestamp、ui_state、confidence、evidence）与 `ScreenStateProvider` 协议；实现一个保守的基线分类器（可用颜色/布局/OCR-free 模板/简单特征，但必须可解释、可离线运行；低置信度一律 `unknown`）。
3. 用 current clean E0 的 ignored 截图（路径 `D:\QiuQiuCopilot-wt-device\artifacts\m2d\`，存在才用；只读、不复制到仓库）挑选少量标注明确的页面做基线验证：例如 `lobby`、`modes`、`rules`、`settings`、`training_tab`、`unknown`。至少列出挑选的截图文件名、标签、切分（train/held-out）、准确率/混淆与局限；样本很少时只能称“smoke baseline”，不能声称泛化。测试中不依赖这些不存在于仓库的图片（用合成图/条件 skip）。
4. 将 `ScreenObservation` 与既有 `GameUiState`/`WorldSnapshot` 的关系写清（纯视觉暂不伪造实体/UID/坐标）；输出 `docs/workstreams/m3-vision.md`：API、解码结果、基线指标、失败模式、下一步（实时 VisionStateProvider/实体检测尚不做）。
5. 测试放 `tests/vision/`；不得发散实现游戏宏或读取内存。全仓 pytest/ruff 在 worktree 尽量通过；只拥有新增文件与 `requirements-vision.txt`、`docs/workstreams/m3-vision.md`。

## 验收

- 有真实 H.264 解码帧数与耗时或明确可复现失败；资源清理和截断处理有测试。
- ScreenState 基线只使用允许的 ignored 截图作只读评估，结果诚实标注样本少/局限；低置信 fail-closed。
- 没有访问设备、没有修改主工作区或知识卡；本地提交并汇报 commit、帧数/耗时、分类指标与限制。
