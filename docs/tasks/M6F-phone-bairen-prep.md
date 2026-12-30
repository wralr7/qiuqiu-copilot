# M6F — 手机端真实对局基线与普通巨逃/百人准备

工作树：`D:\QiuQiuCopilot-wt-device`（lead 快进到最新 main），分支 `feat/m2-device`。**用户已明确授权：在物理手机上测试，关闭有影响的模块/应用；手机上已登录测试小号；目标模式为普通巨逃/百人模式**（2026-12-30）。禁止碰模拟器? 本轮手机专用；不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

- 用户指定以 **手机端普通巨逃（百人模式/百人竞技）** 为主，原因是真实玩家更多、模拟器对局不真实；百人竞技开放时间有限（周三 18:00–次日 1:00，周末/节假日 12:00–1:00）。
- 物理手机为 Xiaomi/Android 15、原生 1220×2712、density 480；游戏 `com.ztgame.bob` 19.6.0 已登录测试小号。只读包扫描发现多个注入/hook 包：`com.luoren.injector`、`com.lockball.xposed`、`org.lsposed.manager`、`org.lsposed.corepatch`、`me.jsonet.jshook`、`com.wengui.hook`、`top.hookvip.pro` 等；用户授权把有影响的可逆关闭。
- 用户游戏用户名在私聊中提供；**不得写入提交文件/报告/文档**，只在 ignored `ops/local/` 或消息中临时使用；社交关注为可选低优先级，若中文输入/UI 不可行则报告不硬凑。

## 目标

1. **手机基线清理（可逆，不卸载/不清数据）**：
   - 连接物理手机，记录 Android/屏幕/游戏版本/前台包；检查上述 hook/LSPosed 相关包与当前进程。
   - 使用 `am force-stop` 与 `pm disable-user --user 0`（仅对确认的第三方注入/hook 包；不改系统关键包，不 uninstall、不清账号数据）可逆关闭影响测试的模块；如需重启以使 LSPosed 卸载，执行重启并等 ADB 恢复（只做一次，记录耗时）。
   - 验证重启/关闭后无相关 hook 进程/包处于 enabled/运行（如 `dumpsys package`/`ps -A`/`pm list packages -d`），记录变更前后清单与恢复命令（`pm enable`），不提交个人标识/账号/序列号。
2. **手机端画面/输入映射标定**：
   - 启动游戏，确认测试小号已登录（不记录昵称/UID）和当前游戏运行态版本；确认游戏横屏实际分辨率/旋转（原生 1220×2712 可能横屏 2712×1220 或 scrcpy 旋转），用 `ScrcpySession(video=True, control=False 或已有安全只读方式)` 测量视频/截图映射、比例和 0 旋转；若需要点击导航，仅可点击菜单/入场且记录审计，不进入真实对局控制（本卡只准备）。
   - 新建手机 profile（`knowledge/profiles/phone-test-19.6.0…yaml` 或等价）记录实际 runtime/几何/视频↔屏幕映射、`scope: phone test alt`、hook 关闭状态；未实测字段保持 unknown，不复用 emulator 坐标/阈值。若手机分辨率/比例导致 M6B HUD 分类器/视觉阈值不适用，明确报告，不硬套。
   - 检查当前开放模式；如当前有可立即成局的真实模式，可只读进入观察/验证手机 HUD 分类器与门禁（菜单/入场点击可，进入后零控制输入），记录画面/队列/模式/开放时间；百人竞技等 18:00 后由后续任务复跑。
   - 可选：若社交关注 UI 可安全输入用户名并确认，再执行“关注用户”；无法输入中文或找不到入口就跳过并报告，不把用户名写入提交文件。
3. 交付：`docs/workstreams/m6f-phone-bairen-prep.md`（基线清理前后、手机 profile/映射、当前模式/证据、是否可进入百人、后续 18:00 复跑步骤）、手机 profile YAML；无设备 fake 测试若新增代码则补、保持 tests/device 171+ 通过；ruff 通过；所有截图/录像/日志仅 ignored `artifacts/m6f/`，不提交。
4. 保持手机游戏/账号可用；不要关闭与测试无关的系统服务；如需保留已禁用的 hook 包关闭状态以保障后续测试，记录恢复方式即可。结束后可保持手机连接，但不要留下 scrcpy/后台抓取进程。

## 验收

- 手机有可逆清理记录与干净验证；手机画面/输入映射/profile 或明确限制得到实证；当前模式/百人开放状态有截图索引；未发送任何未验证对局控制。
- 不提交个人标识/原始媒体；测试/lint 通过并本地提交。
