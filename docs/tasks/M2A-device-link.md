# M2A — E0 客户端盘点与设备连接探针（独占手机）

工作树：`D:\QiuQiuCopilot-wt-device`，分支 `feat/m2-device`。你是本阶段**唯一允许访问手机**的会话。不编辑共享文件，不改主工作区；完成后写本 worktree 的 `ops/local/worker-report.md`、提交分支并向监工汇报。

## 必读

`AGENTS.md`、`STATE.md`、`docs/research/validation-plan.md` 的 E0、`docs/research/modes.md`、`docs/research/reuse-register.md`、`docs/architecture.md`。

## 目标

1. **E0 只读客户端盘点**：确认当前手机（ADB 路径 `D:\mygam\LDPlayer9\adb.exe`，序列号从 `adb devices` 读取）上的 `com.ztgame.bob` 版本/分辨率/当前前台界面。用 `adb exec-out screencap -p` 或 `uiautomator dump` 观察当前画面与 UI 文本，记录实际可见的模式标签、规则页、操作设置。**不得发送触摸/按键给正在进行的对局，不得启动匹配，不得 root/Frida/LSPosed，不得改装客户端。** 若当前只是大厅/设置页，可以做最小的返回/滚动导航以读取菜单，但每一步前确认不在对局；截图原图只放本 worktree 的 ignored `artifacts/`，仓库只提交脱敏文字结论。
2. **输出**：`docs/research/e0-client-19.6.md`（事实、菜单原文、未知项，尤其“巨星大逃杀/巨行星逃杀”实际标签）与 `knowledge/profiles/e0-candidates.yaml`（仅候选；`verified_for_version` 只能基于实际观察，未核实保持空；不要填猜测坐标）。
3. **设备连接探针**：检查/安装官方 scrcpy 3.x（可用 winget 或官方 release，记录来源和版本）。在不会干扰游戏的前提下，优先在系统设置页或自建测试页验证：连续帧捕获 ≥15 FPS 且持续 10 秒不掉线；能用 scrcpy 控制协议或可靠适配器做多指 DOWN/MOVE/UP（摇杆按住时能独立点击另一触点），任何退出/异常都释放全部触点。不要向游戏对局发送输入；若当前前台是活跃对局，停止注入，只完成只读部分并报告阻塞。不得依赖 Playwright/自建浏览器。
4. **代码**：把可复用部分放在 `src/qiuqiu/device/`（契约、ADB 发现、帧/输入后端之一）与 `tools/device_probe/`（可复现探针）；测试放 `tests/device/`。所有边界/超时/清理必须有测试。外部依赖若无法加入共享 pyproject，写 `requirements-device.txt` 并在报告中列出。
5. 记录实测：设备型号匿名化、Android/游戏版本、帧率、注入延迟、失败模式和未知项到 `docs/workstreams/m2-device.md`。

## 验收

- E0 文档不把未看到的内容写成事实；明确列出当前可见菜单和缺口。
- 帧捕获、触摸注入探针有源码、运行命令、实测结果和失败回退；无残留触点/后台进程。
- 没有修改主工作区、没有对游戏对局输入、没有提交原始个人截图/序列号/账号信息。
- 单元/夹具测试通过，本地提交并汇报 commit、结果、阻塞与下一步。

