# M6H — 手机经典模式 HUD 门禁基础控制 runner（离线适配）

工作树：`D:\QiuQiuCopilot-wt-core`（lead 快进到最新 main），分支 `feat/m2-core`。**禁止访问设备/手机/ADB/网络**；只写离线代码、测试、文档。完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M6C 已有 1920×1080 真实对局 HUD 门禁基础控制 runner；手机 M6F 验证几何 `2712×1220` / scrcpy 原帧 `2712×1224`（上下各 2 行 padding），M6G 已提供手机专用 `PhoneMatchStateClassifier` / `PhoneMatchStateGate`（支持原帧 `evaluate_video_frame` 裁剪 `[2,1222)`、fresh/stale/future/重复/回退等 fail-closed）。需要把 M6C 的安全控制 runner 适配到手机几何，供设备线在手机 `巨星大逃杀·经典` 真实对局中做受控基础移动/停止；仍不发送 split/spit/feed/attack。

## 目标

1. 新增 `src/qiuqiu/device/phone_match_control.py`（或等价独立模块，不改 M6B/M6G/M6C 语义）：
   - `PhoneBasicControlConfig`：固定手机有效屏幕 `2712×1220`（scrcpy 原帧 `2712×1224` 由 gate 裁剪），安全移动起点/终点（归一化/像素均可，必须避开右上小地图、左上护盾/麦克风、右下按钮；默认建议从画面中心偏左起点拖动到右侧同 y，例如归一化约 `(0.50,0.72)→(0.68,0.72)`，核心常量显式、可测试；不引用未验证的 emulator 坐标），hold 300ms、最多 3 次，pointer 0 only；每次动作前、hold 中、释放前都必须经 `PhoneMatchStateGate.evaluate_video_frame`/或已裁剪帧 gate，要求 `allowed=True`（高置信新鲜 `IN_MATCH_HUD`）；任何 blocked/结算/加载/unknown/stale/future/低置信/异常立即 `stop_all` 并中止；无可见位移/change gate 可复用/实现手机像素变化阈值（不依赖 M6D 1920 crop，除非另写明确手机 crop；不造假）。
   - 触摸接口可注入（`TouchController`/fake，协议同 M6C/ M4C：down/move/up/stop_all），不导入真实 ADB/scrcpy/socket/进程；不启动设备；测试 fake controller 驱动完整路径；坐标/几何/配置非法 fail-closed；清理逆序、幂等、异常保留/重试语义清晰。
   - 可接受原始 2712×1224 帧或已裁剪 2712×1220；若用 gate，必须显式时间戳/本地 now；不把 M3C/M3J 页面分类器 unknown 当 HUD；不缓存旧 HUD 状态；不产生任何动作许可。
2. 测试 `tests/device/test_phone_match_control.py`：
   - fake gate/controller：高置信 HUD 放行→安全 pointer0 移动序列；result/overlay/loading/unknown/stale/future/低置信/重复/回退/异常 gate blocked 时不发送任何 touch 并 stop_all；hold 中 gate 失败立即释放；无可见位移停止；最多 3 次；坐标边界/配置非法拒绝；cleanup 失败/异常重抛；无 split/spit/feed/buttons（断言调用只有 down/move/up/stop_all 安全坐标）；无设备/网络/AST 导入检查；全仓 1288+ 测试通过；ruff 通过。
3. 文档 `docs/workstreams/m6h-phone-control-runner.md`：API、手机坐标/安全区、与 M6G gate/M6C runner 关系、失败路径、仍待设备实测（scrcpy 触摸映射/真实位移）；不提交原图/视频/个人标识。

## 验收

- 手机控制 runner 离线测试充分：每次输入有新鲜高置信 HUD gate、blocked/异常全 stop_all 中止、仅基础移动/停止；无设备/网络；测试/lint 通过并本地提交。
