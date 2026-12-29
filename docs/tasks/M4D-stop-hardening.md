# M4D — 噪声下跌停/短口令流式识别加固

工作树：`D:\QiuQiuCopilot-wt-voice`（lead 快进到最新 main），分支 `feat/m2-voice`。PC 本地语音，**禁止访问手机/ADB/游戏**；只在 `src/qiuqiu/speech/`、`src/qiuqiu/runtime/voice_pipeline.py`、测试/工具/文档内改动，不改共享文件；完成后写 `ops/local/worker-report.md`、提交并汇报。

## 背景

M4B 合成 152 流基准：切段 152/152 与离线一致；高风险 feed/merge 40/40 fail-closed；但 stop 检出 27/28（10dB 白噪下 ASR 将“取消”识别为“交。”导致漏停），意图命中 123/152（80.9%，VAD 裁剪轻声短词/短间隔重复文本/白噪误识）。E6 要求 stop 漏停率为 0 才能作为上线式语音门禁；真实麦克风未验证。

## 目标

1. **Stop 保护/低延迟加固**（只允许更保守的停手，不允许把非 stop 误升级为可执行动作）：
   - 分析 `pipeline_bench.json` 中 28 条 stop 期望样本及漏检样本；实现可解释的 stop 专用保护（例如短低置信文本与 stop 别称的拼音/声学混淆匹配、VAD 段前后 padding 保留、或在 ASR 文本异常短且接近 stop 时直接 stop/保守确认）。`取消→交` 在 10dB 白噪下必须不再漏停；不得引入对明确非 stop 命令的误执行。
   - 在流式管线中保留/利用不确定短句的安全侧处理，同时保持 stop 最高优先级，同步清段、停 TTS/sink、关音频源。
2. **短口令流式命中改善**：评估 VAD 段前后 padding（如 60–200ms 余量）或重复文本折叠（仅在整句是同一别名/同一短句重复时；谨慎评估假阳性）对 quiet 短词裁剪和 short_gap 合并重复文本的恢复效果；采用前有前后对照数据。
3. 重跑 `tools/voice_bench/run_pipeline_bench.py` 与必要离线基准，输出更新 JSON；目标：stop 检出 28/28（或如无法保证，至少解释每条剩余漏检且不宣称通过 E6），高风险 feed/merge 仍 40/40 non-executed，意图命中不低于既有 80.9% 且尽量提高；所有改动有负例/假阳性测试。
4. 新增/更新测试（`tests/speech`、`tests/runtime`），保留现有 377 项通过；文档 `docs/workstreams/m4d-stop-hardening.md` 写改进前后表、剩余风险、真实麦克风仍未证。全仓 pytest/ruff 通过，本地提交汇报。

## 验收

- 漏停样本有可复现修复或诚实剩余；非 stop 不因新逻辑被错误执行；高风险门禁不放松。
- 指标基于真实合成流基准（非只理想文本）；本地提交并汇报。
