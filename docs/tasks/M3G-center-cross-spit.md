# M3G — 训练营“中吐集球”与“交叉吐集球”标定

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进至最新 main），分支 `feat/m2-device`。独占 `QiuQiuCleanE0`；只允许训练营/技战室教学，**禁止匹配/真实对局、禁止碰手机第三方模块**。不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 必读

`docs/workstreams/m3-device-training.md`（含 M3F 配方与失败模式）、`knowledge/profiles/ldplayer-clean-19.7.3.yaml`、`docs/research/techniques-basics.md`、`src/qiuqiu/device/calibration.py`、`tools/device_probe/training_calibration.py`。

## 目标

启动干净实例，进入 `训练营 → 技战室 → 基础技巧`，依次实际进入并观察：

1. **中吐集球**（基础技巧，已无锁）：记录教学步骤文案、界面/按钮/虚拟摇杆坐标、完成条件（例如目标次数）、可用输入序列；按教学步骤操作，争取拿到真实计数成功/完成页或记录诚实失败时间线。重点验证停球/摇杆回中与连续吐孢子、多分身朝中心聚拢的关系（若该教学有分身/合球阶段）。
2. **交叉吐集球**（基础技巧，已无锁）：同上，记录它与中吐教学在摇杆/方向/分身上的差异，验证实际可触发步骤和计数/完成条件；无法完成则报告卡点。
3. 只在教学场景操作；若中途退出误入其他菜单立即返回，不点匹配/开始比赛。自建房间仍可能锁定，不要为解锁改账号/去匹配。
4. 更新 `knowledge/profiles/ldplayer-clean-19.7.3.yaml`（新增 tutorial 条目/坐标/时序；只把实际验证项标 `verified_for_version: ["19.7.3(83001217)"]`，未证保持空）与 `docs/workstreams/m3-device-training.md`（新增 M3G 节、命令、时间线、失败模式）。如确需新标定辅助，放 `tools/device_probe/` 并保持门禁；不提交截图/APK/日志。
5. 结束时关闭模拟器并清理触点/进程；跑现有 46+ 测试和 ruff，本地提交汇报。

## 验收

- 两个教学均有真实进入/步骤证据；至少能实际触发教学要求的关键动作与计数（或给出有截图/时间线的明确失败边界）。
- 坐标/时序与 runtime 版本绑定，未验证项不升级；全程不匹配/不碰手机模块；测试/lint 通过。

