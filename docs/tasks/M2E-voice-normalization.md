# M2E — 真实 ASR 同音误识回归与口令归一化

工作树：`D:\QiuQiuCopilot-wt-voice`（先由 lead 快进到最新 main），分支 `feat/m2-voice`。你继续只做 PC 端语音链路；**禁止访问手机/ADB/游戏**。不改共享文件；完成后写本 worktree 的 `ops/local/worker-report.md`、提交分支并向监工汇报。

## 背景

M2C 已并入主线：SenseVoiceSmall int8 本地 CPU 解码 p50 ~56 ms，但合成口令原始精确匹配只有 SAPI 65.8% / edge 81.2%，错误集中在同音字（全喂我→全为我、给我合球→给我何求、报点→爆点、别浪→别了等）。核心 `IntentParser` 已有可选拼音回退接口，但当前 worktree 之前未安装 pypinyin；M2B 的 `src/qiuqiu/speech/intents.py` 已并入 main。

## 目标

1. 在本 worktree 的 `.venv` 安装 `pypinyin`（写入 `requirements-voice.txt`，不动共享 `pyproject.toml`），跑通并测试现有 `IntentParser` 的可选拼音回退。
2. **用真实 ASR 输出做回归**：基于 `tools/voice_bench/results/asr_bench.json` 的 54 条识别文本（期望意图→实际文本），写脚本 `tools/voice_bench/eval_intents.py` 调用 `IntentParser`，输出归一化前后指标：意图命中/恢复数、stop 是否正确、feed/merge 等高风险命令是否仍不可执行（当前知识卡为 research_only）、未知/非口令文本是否 fail-closed。不要只测“理想文本”。
3. **改进归一化**（只允许编辑 `src/qiuqiu/speech/intents.py` 及新增语音测试/文档）：让 ASR 同音误字能映射到正确意图；任意非精确匹配（拼音/近似）都不能绕过 YAML 的 `confirmation_required`、`research_only` 和最高优先级 stop 语义。`stop` 遇到同音/近音误识时宁可直接停手；非 stop 不可因模糊匹配变成无确认执行。对“别浪→别了”这类非同音错误，如无可靠办法就保留忽略/澄清并报告，不要硬凑。
4. 保持 M2B 原有 161 项测试继续通过（现在都在同一 worktree），新增至少覆盖 `asr_bench.json` 中所有识别错误的回归测试与若干假阳性/未知句测试。运行完整 pytest、ruff。
5. 更新 `docs/workstreams/m2-voice.md`：新增 M2E 结果表（原始意图命中、拼音归一化后、仍失败样本、风险）与下一步（真实麦克风/VAD）。不提交模型、WAV、日志或原始录音。

## 验收

- 在真实 ASR 输出上给出可复现的归一化前后数据；不把合成语音回环说成真实麦克风验收。
- 所有既有测试 + 新测试通过，高风险门禁不放松；未知/模糊输入 fail-closed。
- 本地提交并汇报 commit、恢复率、剩余错误与阻塞。
