# M4H — 训练营宏实机受控回归（吐孢子分身）

## 范围与环境

- 日期：2026-12-30；工作树 `D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`，基线 `3e3990a`。
- 设备：`QiuQiuCleanE0`（LDPlayer 9.1.40 / Android 9 API 28 / 1920×1080 横屏 / density 480 / root 关闭）；ADB `emulator-5556`；base APK `19.6.0(1960)`，运行态 `19.7.3(83001217)`；scrcpy `3.3.4`。
- 仅执行 `训练营 → 技战室 → 基础技巧 → 吐孢子分身 → 开始训练` 教学；未开始匹配、未进入真实对局、未操作手机或第三方模块。
- 结束已执行 `ldconsole.exe quit --name QiuQiuCleanE0`；`runninglist` 为空；`adb devices -l` 仅剩手机；无 scrcpy 残留进程。

## 结论（优先）

- **离线检测器先验证后实机**：对 `artifacts/m3f` 的 7 个已解帧目录共 **1482 帧**做范围审计，成功/完成区间与既有人工结论一致，零伪成功、零漏检、零无效帧；负例目录 `r2c_frames`、`obs1_frames`、`obs2_frames`、`stop1_frames` 共 822 帧均未触发成功/完成；`20_fresh_round.png`（技战室界面）为 `uncertain`，未被接受。
- **实机一次通过**：`SporeSplitTutorialRecipe.from_profile()` + `SporeSplitTutorialMacro` + `ScrcpyTrainingBackend` + 真实 `ScrcpyTouchController` + 真实 `TrainingSceneGuard`（有界异步缓存包装）完成三轮；看到 `1/3`、`2/3`、`3/3` 成功证据后才分别返回 True，最终 `TUTORIAL_DONE` 且完成页显示金色“训练完成”、`吐孢子分身`徽章、`完成吐孢子分身3次:3/3`。
- **时序未被 guard 破坏**：三轮 33 次触点均与宏计划配对，轮内偏移相对计划最大绝对偏差 **2.0 ms**；每次发送相对宏 trace 的最大延迟 0 ms（毫秒取整内），发送耗时最大 1 ms。
- **安全门有效且在线**：guard 首次同步检查后后台每 50 ms 用真实 `TrainingSceneGuard` 刷新；运行统计 `refresh_count=190`、`refresh_failures=0`、刷新耗时 p95 `0.090 s`/max `0.149 s`，触点路径最大观测缓存年龄 `0.1079 s`（上限 `0.75 s`），后台线程已停止，latched error 为空。

## 离线检测器（先于实机）

实现：`src/qiuqiu/device/training_visual.py`；轮询状态机：`src/qiuqiu/device/training_verification.py`；安全门缓存：`src/qiuqiu/device/cached_guard.py`。

固定 1920×1080 版式特征（不依赖昵称/UID/OCR）：

- 顶部结果 ROI：`x=280..1500, y=130..340`。金色掩码要求 `R≥200、G≥150、B≤190、R-B≥55、G-B≥20`。
- 成功提示：金色像素 `≥1500`、边界宽 `250..700`、高 `30..140`、宽高比 `≥2.5`、填充率 `≥0.04`、单行最大金色像素 `≥80`，并排除完成页布局。
- 完成页：金色像素 `≥20000`、边界宽 `≥700`、高 `≥100`，且中心绿色徽章 ROI（`x=760..1160, y=380..740`）与底部返回按钮 ROI（`x=760..1160, y=890..1040`）各 `≥15000` 绿色像素。
- 训练可操作/次轮提示：无结果横幅且亮色文字像素 `≥1000`（排除完成页布局）。
- 每个结果明确输出 `outcome`、`confidence`（`high`/`none`）、`reasons` 与全部指标；`invalid`、`uncertain`、`no_result`、`training_ready` 均不会被当作成功。第 1/2 轮只接受持续两帧的 `success_toast`，并在提示消失后要求次轮教学 UI 持续 `0.6 s` 才放行下一轮；第 3 轮只接受连续两帧 `completion`，单独出现 `success_toast` 不够。

### 离线证据（`artifacts/m3f`，未提交原始帧）

| 目录/真值 | 总帧 | 检测成功提示 | 检测完成页 | 误报/漏检 |
| --- | ---: | ---: | ---: | --- |
| `r1_frames`（成功 104–150） | 224 | 47 | 0 | 0/0 |
| `r2b_frames`（成功 109–155） | 225 | 47 | 0 | 0/0 |
| `r3_frames`（成功 110–154；完成 168–171、176–211） | 211 | 45 | 40 | 0/0 |
| `r2c_frames`（负例） | 195 | 0 | 0 | 0/0 |
| `obs1_frames`（负例） | 209 | 0 | 0 | 0/0 |
| `obs2_frames`（负例） | 209 | 0 | 0 | 0/0 |
| `stop1_frames`（负例） | 209 | 0 | 0 | 0/0 |
| **合计** | **1482** | **139** | **40** | **0/0** |

- 另有 21 帧落入 `uncertain`（均为成功/完成过渡或低对比度边界，未被接受）；`invalid=0`。
- `20_fresh_round.png`（技战室详情页）被分类为 `uncertain`，不触发成功或完成；`r1_after.png`、`r2b_after.png`、`cont1_after_split.png`、`cont1_later.png`、`cont2_after_split.png`、`r2c_after.png` 等人工负例均为 `training_ready`/`no_result`，无一被接受。
- 审计命令（需要本地 Pillow；原始 PNG 不入库）：

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_macro_regression.py `
  audit --artifacts-root artifacts\m3f
```

- 审计输出留存 ignored `artifacts/m3f/m4h_detector_audit.json`，`ok=true`、`errors=[]`。

## 实机受控回归

### 进入与初始确认

- 启动干净实例并进入 `吐孢子分身` 教学；首次打开 1/2 页 01:10 教学视频，关闭视频后进入交互教学。
- 交互场景初始倒计时 `02:56`，步骤 1 原文 `滑动屏幕任意区域均可移动球体`；目标区域在前一帧可见 `0/3`（`artifacts/m4h/06_target_0of3_crop.png`），交互步骤截图 `artifacts/m4h/07_interactive_0of3.png`。
- 实机运行前由 `preflight` 只读抓帧确认：前台 `com.ztgame.bob`、实际帧 1920×1080（`wm size` 返回竖屏逻辑 `1080×1920`，已按屏幕尺寸集合核验）、检测 `training_ready`、`confidence=high`；未在确认前发送宏触点。

### 执行配置

```powershell
.\.venv\Scripts\python.exe tools\device_probe\training_macro_regression.py `
  --adb D:\mygam\LDPlayer9\adb.exe --serial emulator-5556 `
  live --scrcpy-dir ops\local\tools\scrcpy-3.3.4 --training-confirmed `
  --artifacts-dir artifacts\m4h\run1
```

- 使用 `SporeSplitTutorialRecipe.from_profile()` 的已验证配方（坐标/时序与 M3F/M4A 一致）：每轮 11 次触点，计划轮内偏移 `[0,80,480,1030,1110,1190,1270,1350,1430,2360,2440] ms`。
- 验证参数：`verify_timeout_s=7.0`、`poll_interval_s=0.12`、`ready_persist_s=0.6`、`macro_timeout_ms=60000`。
- Guard 参数：首次同步校验；后台每 `0.05 s` 调用真实 `TrainingSceneGuard`；缓存最大年龄 `0.75 s`；后台失败锁存并使缓存失效，线程停止/缓存陈旧即拒绝下一次触点。只读实测 `foreground_state` 耗时 `60.7–74.2 ms`（5 次），raw screencap+解码耗时 `252.6–264.3 ms`（5 次）。
- 触发热路径只读取缓存并检查年龄；`ScrcpyTrainingBackend` 每次 down/move/up 仍调用 guard。若 guard 在 verify 末尾已失效，`verify_hook` 会先抛错，宏走异常清理路径释放触点。

### 实机时间线与截图证据（ignored `artifacts/m4h/run1/`）

| 轮次 | 宏 verify 开始→确认 | 视觉轮询结果 | 人工可核对的计数/页面证据 |
| --- | --- | --- | --- |
| 1 | `2839 → 7992 ms`（5.153 s） | `training_ready` → `success_toast` ×4 → `no_result` ×3 → `training_ready` ×3；成功于 +0.900 s 首次看到，次轮 ready 自 +4.147 s 起持续 ≥0.6 s | `round1_poll02_success_toast.png`：金色“操作成功！”+ `1/3` |
| 2 | `10434 → 15752 ms`（5.317 s） | `training_ready` ×2 → `success_toast` ×3 → `no_result` ×3 → `training_ready` ×3；成功于 +1.344 s 首次看到，次轮 ready 自 +4.291 s 起持续 ≥0.6 s | `round2_poll03_success_toast.png`：金色“操作成功！”+ `2/3` |
| 3 | `18194 → 22239 ms`（4.044 s） | `training_ready` → `success_toast` ×4 → `uncertain`（过渡）→ `completion` ×2；完成页于 +3.492 s 首次看到并连续确认 | `round3_poll07_completion.png`：金色“训练完成”+绿色徽章+`3/3`；`final.png`：最终完成页（完成页徽章与返回按钮均高亮） |

- 宏最终状态：`TUTORIAL_DONE`；`verify_calls=3`、`rounds_verified=3`、`stop_calls=1`、`stop_error=null`、`run_exception=null`。
- 最终抓帧检测：`completion`、`confidence=high`；指标 `gold_pixels=24974`、`gold_width=764`、`gold_height=145`、`green_badge_pixels=27997`、`green_button_pixels=37693`；`tutorial_done=true`。
- 最终页 `final.png` 可见目标 `完成吐孢子分身3次:3/3`、中央 `吐孢子分身` 徽章与底部 `返回` 按钮；原始 PPM/PNG 仅留 ignored `artifacts/m4h/`。
- 首次完整尝试即成功，未使用第二次完整尝试；未触发任何失败重试或自动重赛。

### 时序与清理

- 三轮共 33 次控制器调用，全部与宏轨迹配对（`paired_touch_count=33`、`unpaired_calls=0`）；每轮 11 次。
- 相对各自轮首触点的实际轮内偏移 vs 计划：三轮最大绝对偏差均 `2.0 ms`、最小偏差 `0 ms`、最大正向偏差 `2.0 ms`；相对宏 trace 的最大发送延迟 `0 ms`（毫秒时钟取整内）。
- Guard 统计：`refresh_count=190`、`refresh_failures=0`、`refresh_duration_s={min:0.0469, mean:0.0653, p95:0.0900, max:0.1487}`、`max_observed_age_s=0.1079`、`verify_calls=36`、`last_error=null`、`thread_alive=false`、`stopped=true`。
- 清理：`backend_active_after_cleanup=[]`、`controller_active_after_close=[]`、`cleanup_errors=[]`；scrcpy session 自动关闭并清理 reverse/remote jar/服务进程。
- 退出后 `ldconsole runninglist` 为空；`adb devices -l` 仅剩手机；`Get-Process scrcpy` 无进程；未匹配、未进真实对局、未碰手机模块。

## 验证与产物

- 新增 `src/qiuqiu/device/training_visual.py`、`training_verification.py`、`cached_guard.py`（未改共享 `__init__.py`）。
- 新增 `tools/device_probe/training_macro_regression.py`（`preflight`/`audit`/`live`；raw screencap 解析不依赖 Pillow，offline `audit` 才需要 Pillow）。
- 新增 22 项无需真实设备的测试：检测器正/负/无效例、raw RGBA/BGRA 解码、验证状态机（超时、瞬态 ready、第三轮仅完成页、非法帧、抓图异常）、缓存 guard（启动失败、后台失败锁存、陈旧缓存、停止失效、拒绝触点与异常清理）。
- 最终校验：`pytest tests/device -o addopts="" -q` **123 passed**；`ruff check src/qiuqiu/device tools/device_probe tests/device` 通过；`git diff --check` 通过；原始截图/录像/APK/日志未入库。
- 未新增 profile 配置，`knowledge/profiles/ldplayer-clean-19.7.3.yaml` 未改；既有 `training_tutorials_m3f` 验证结论未被改写。

## M4H 后门禁更新

- **通过**：吐孢子分身教学 3/3；M4A 离线宏 + M4C 适配器 + 真实 scrcpy 控制器 + 有界异步 `TrainingSceneGuard` 的受控实机闭环；视觉验证不把动作发送/时间到达当成功；三轮均先见成功证据再继续。
- **保留边界**：检测器绑定 1920×1080 / 运行态 `19.7.3(83001217)` 的固定 UI；本轮为一次成功实机运行（`n=1`），未泛化到其他技巧/对局/分辨率；动态停球、延迟/消耗等既有缺口不变；不得据此启用匹配或真实对局宏。
