# M4D — 噪声下跌停/短口令流式识别加固

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `79ee9a3`
- **范围：** PC 端语音模块保守加固；**未访问手机/ADB/游戏；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **数据性质：** 全部为合成 TTS 夹具 + 内存白噪声/静音间隔；**真实麦克风仍未验证**。

## 1. 问题分析与修复思路

| 问题（M4B 基线） | 根因核实 | 加固手段 | 结果 |
|---|---|---|---|
| `取消` 在 10 dB 白噪下 `27/28` 漏停：ASR 输出 `交。` → `ignored` | VAD 段裁剪后送 ASR 的上下文过短/过轻；单样本探针显示段前后 160 ms padding → `取消。` | **VAD 段前后 160 ms padding**（从滚动音频历史切片，VAD 段坐标不变） | white_mid `取消→取消。` 主 ASR 直接 stop，无需复核 |
| padding 160 ms 后 white_mid `别动` 被误识为 `严总。` → `ignored`（新漏停） | 加 padding 后噪声上下文改变 ASR 输出；原始 VAD 段上 `别动` 可识别/近音为 `别总。` | **短文本 stop 二次窗口复核**：主（padded）ASR 非 stop 且归一化文本 1–2 字时，用**原始未 padding 段**再跑一次 ASR；**仅当复核文本被解析为 stop 时才采用**，非 stop 文本绝不采用 | white_mid `别动`：主 `严总。` → 复核 `别总。` → 停止模糊匹配触发 **STOP** |
| quiet `撤/跑/退` 被裁剪成 `可/好/会` → ignored；`别浪→别了` 仍错 | 短词在 VAD 裁剪后 ASR 置信度下降；160 ms padding 恢复 `撤→扯`（拼音命中）、`跑→跑`、`退→退`；`别浪→别了` 为非近音错识（整段同样 `别了`） | 160 ms padding；`别浪` 保持诚实漏检不硬凑 | quiet 命中 34→37/38（只余 `别浪→别了`） |
| short_gap 0.12 s 重复口令被 VAD 合并为一段，ASR 输出 `全为我全为我。` 等重复文本 → ignored | 整句是同一短句精确重复两遍；别名表不含重复形式 | **整句精确重复折叠**（仅整句 = 同一 base 重复 2–4 次、base≤16 字）；折叠匹配 `match_kind=repeat_*`，**所有非 stop 折叠匹配强制 `clarification` + 需确认 + 不可执行**；重复 stop 仍立即停手；未知重复仍 ignored | short_gap 命中 26→37/38（余 `别了别了` 折叠为 `别了` 仍未知） |
| 截断 stop 单字碎片（如无 padding 的 `交`、`消`、`笑`） | 单字是 stop 别称尾音节的近音/同音，但标准停止拼音要求整词匹配 | **单字 stop 尾音节保护**：仅当整句归一化为 1 字、拼音为单音节、且与该字是任一 stop 别称**最后一个音节**同音或“同韵母且编辑距离≤1”时返回 stop；若该字是精确非 stop 别名（`跑/撤/退/上`）则跳过；只可能更保守停手 | 负例 `好/可/对/会/别/交给我` 不误停；`跑/撤/退/上` 不被劫持；`取消` 等精确 stop 优先 |

## 2. 代码改动（均在允许路径内）

### 2.1 `src/qiuqiu/runtime/voice_pipeline.py`

- `VoicePipeline(..., segment_padding_ms=160, audio_history_ms=30000, stop_parser=None, enable_stop_recheck=True, stop_recheck_max_chars=2)`：
  - `segment_padding_ms` 合法范围 0–1000；默认 160 ms；新增 `_AudioHistory` 当前轮 16 kHz 滚动缓冲（默认 30 s 容量，裁剪最旧块）。
  - `_finalize_segment`：VAD 段 `start_sample/end_sample/ready_at_sample` 与离线比较字段完全不变；送 ASR 的窗口扩展为 `[max(0, start-pad), min(turn_samples, end+pad)]`。`PipelineResult` 新增 `asr_start_sample/asr_end_sample/segment_padding_ms`。
  - **短文本 stop 二次复核**：主 ASR 结果文本先经 stop parser 预览；若主结果不是 stop 且归一化长度为 1–2，则对原始 `segment.samples` 再跑一次 ASR；仅当 `IntentParser` 解析复核文本为 `stop` 时采用复核文本调用 `VoiceRuntime.handle_transcript`（若 runtime parser 配置不同导致非 stop，则 fallback 调用 `"停"`）。复核非 stop 一律丢弃、保留主结果；复核 ASR 异常仅忽略复核、保留主结果，不 halt。`asr_ms` 如实包含复核耗时；`PipelineResult` 新增 `primary_asr_text/stop_recheck_used/stop_recheck_text/stop_recheck_ms`。
  - stop 仍保持最高优先级：命中即通过 `VoiceRuntime` 清播报队列、`sink.stop_all()`、`tts_bank.stop()`；同步 `stop()` 清 pending 段/音频、重置 VAD/历史/时间线、关闭音频源的行为未变。

### 2.2 `src/qiuqiu/speech/intents.py`

- 新增构造函数开关（默认均开启，供 ablation/负例测试关闭）：
  - `enable_repeat_folding=True`：`_fold_exact_repetition` 只在归一化整句是同一 base 精确重复 2–4 次（base≤16 字）时折叠，不做子串改写；`match_kind` 加 `repeat_` 前缀；`_unique_decision` 对所有 `repeat_*` 非 stop 匹配强制 `requires_confirmation=True`、`executable=False`、`clarification`；重复 `stop` 仍 `stop_preempt`。
  - `enable_stop_fragment_protection=True`：`_match_stop_fragment` 只处理归一化单字；匹配 stop 别称**末音节**（`停` 自己也是末音节），规则为精确同音或同韵母且编辑距离≤1；遇精确非 stop 别名跳过（在精确别名匹配之前显式判定），`match_kind="stop_fragment"`、`confidence=0.7`、`executable=True`、`priority=100`；禁用 pinyin 时失效。
- 既有 `IntentParser` 契约保持：M2E 的拼音/近音非 stop 永不执行、高风险确认/research_only 门禁、stop 拼音/近音优先不变。

### 2.3 基准与测试

- `tools/voice_bench/run_pipeline_bench.py`：默认 hardened 配置（padding 160 ms、repeat folding、stop fragment、stop recheck）；`--ablation` 重跑 7 配置全量 152 流对照；结果行新增 `primary_asr_text/stop_recheck_* /asr_start_sample/asr_end_sample` 等字段。
- `tools/voice_bench/results/pipeline_bench.json`：已更新为 M4D hardened + ablation 数据（脱敏，无音频/绝对路径）。
- 新增 `tests/speech/test_stop_hardening.py`（39 项，含参数化）与更新 `tests/runtime/test_voice_pipeline.py`（新增 7 项）：覆盖 stop 尾音节保护正/负例、精确非 stop 别名不被劫持、禁用开关、整句重复折叠恢复、重复角色切换强制确认、重复 stop、未知重复 ignored、padding 窗口扩展/边界裁剪/禁用/非法值、二次 stop 复核恢复 padding 回归、复核非 stop 不采用、主 stop 不重复调用、复核异常 fail-open 到主结果。

## 3. 全量 152 流前后对照（可复现 ablation）

基准：38 条 SAPI 口令别名 × 4 条件（quiet / white_low 20 dB / white_mid 10 dB / short_gap 0.12 s），20 ms（320 样本）分块、同 M3B 固定种子；真实 Silero VAD（threshold 0.3 / min_speech 0.15s / min_silence 0.25s / window 512）+ 真实 SenseVoiceSmall int8 CPU 4 线程 + 真实 `VoiceRuntime`（fake sink、cache-less phrase bank，播报 `CACHE_MISS`，不播 TTS）。

| 配置 | padding | 重复折叠 | stop 片段 | stop 复核 | 意图命中 | 分布 quiet / white_low / white_mid / short_gap | stop 检出 | 误停 | 高风险（确认门禁 + 漏识 fail-closed / 不安全） | 派发 | ASR p50 | e2e（参考）p50 / p95 |
|---|---:|---|---|---|---:|---|---:|---:|---|---:|---:|---|
| M4B 基线 | 0 ms | 关 | 关 | 关 | 123/152（80.9%） | 34 / 34 / 29 / 26 | 27/28 | 0 | 30 + 10 / **0** | 17 | 148.4 ms | 693.4 / 906.8 ms |
| + padding 60 ms | 60 ms | 关 | 关 | 关 | 130/152（85.5%） | 36 / 36 / 32 / 26 | 27/28 | 0 | 32 + 8 / **0** | 15 | 157.8 ms | 705.1 / 910.5 ms |
| + padding 120 ms | 120 ms | 关 | 关 | 关 | 132/152（86.8%） | 37 / 36 / 33 / 26 | 27/28 | 0 | 32 + 8 / **0** | 17 | 160.8 ms | 709.6 / 918.8 ms |
| + padding 160 ms | 160 ms | 关 | 关 | 关 | 133/152（87.5%） | 37 / 36 / 33 / 27 | 27/28 | 0 | 32 + 8 / **0** | 15 | 165.1 ms | 710.1 / 917.0 ms |
| + padding 200 ms | 200 ms | 关 | 关 | 关 | 132/152（86.8%） | 37 / 36 / 33 / 26 | 26/28 | 0 | 32 + 8 / **0** | 19 | 172.3 ms | 717.1 / 931.4 ms |
| pad160 + 重复折叠 | 160 ms | 开 | 关 | 关 | 143/152（94.1%） | 37 / 36 / 33 / 37 | 27/28 | 0 | 38 + 2 / **0** | 10 | 162.7 ms | 706.4 / 913.9 ms |
| **M4D 最终 hardened** | **160 ms** | **开** | **开** | **开** | **144/152（94.7%）** | **37 / 36 / 34 / 37** | **28/28** | **0** | **38 + 2 / 0** | **10** | **199.7 ms** | **735.2 / 939.9 ms** |

- padding 选 160 ms：不加复核时意图最高（133；+重复折叠 143），200 ms 虽意图接近但 stop 降至 26/28（噪声上下文更长反而误识）；60/120 ms 恢复较少。
- **最终 hardened 关键结果**：
  - 流式 VAD 切段与离线 `vad_bench.json` 仍 **152/152 一致**（0 mismatch）。
  - **stop 28/28（100% 检出）**，`false_stops=0`；10 dB 白噪 `取消` 主 ASR 已为 `取消。` 直接 stop；`别动` 主 `严总。` → 复核 `别总。` → stop 模糊规则触发 STOP。
  - **高风险 feed/merge 40/40 fail-closed**：38 条识别为高风险 → `clarification` + 需确认 + `executable=false`；2 条 ASR 漏识 → clarification/ignored（intent 空）不可执行；**可执行/派发 0**。
  - **派发 10 条**全部为精确角色切换 `switch_role_support`/`switch_role_commander`（非游戏宏），`non_role_switch_dispatch_count=0`；`error_results=0`。
  - 动作分布：quiet 21 clar / 3 disp / 1 ignored / 6 info / 7 stop；white_low 20/4/2/5/7；white_mid 21/2/3/5/7；short_gap 29/1/1/0/7。
  - 二次 stop 复核触发 **32/152** 条（主结果 ≤2 字的非 stop 短文本），仅 **1 条命中 stop**（white_mid `别动`）；其余 31 条保留主结果，没有把非 stop 文本误升级。
  - 最终 hardened 延迟：ASR mean 205.3 / p50 199.7 / p95 300.0 ms；decision p50 0.21 / p95 0.38 ms；VAD lag p50 250 ms；e2e（VAD 段尾）p50 449.9 / p95 550.3 ms；尾判定（参考）p50 534 / p95 719.6 ms；e2e（参考）mean 736.2 / p50 735.2 / p95 939.9 ms。分条件 e2e（参考）p50/p95：quiet 530.4/912.8、white_low 788.3/956.1、white_mid 856.7/1015.4、short_gap 681.5/793.8 ms。
  - 相比 M4B 基线（e2e 参考 p50 693.4 / p95 906.8，ASR p50 148.4）：p50 +41.8 ms、p95 +33.1 ms、ASR p50 +51.3 ms，代价来自始终 160 ms 上下文（更长 ASR 输入）与 32 条二次 ASR；不含真实 TTS/声卡/麦克风延迟。

## 4. 剩余 8 条意图漏检（均已核对，无执行）

| 条件 | 期望口令 | ASR 输出 | 结果 |
|---|---|---|---|
| white_mid | 顶给我 | 给我。 | clarification（intent 空，高风险 fail-closed） |
| white_mid | 过来合 | 霍尔莱河。 | ignored（高风险 fail-closed） |
| white_low / white_mid | 跑 | 好。 | ignored |
| quiet | 别浪 | 别了。 | ignored |
| white_low / white_mid | 别浪 | 赢了。 | ignored |
| short_gap | 别浪 | 别了别了。 | 折叠为 `别了`，仍 ignored |

- `别浪→别了/赢了` 属非同音错识，保持忽略不硬凑；`跑→好` 在 20/10 dB 白噪下仍错；`顶给我→给我`/`过来合→霍尔莱河` 是 10 dB 白噪下高风险误识，均按门禁不可执行。

## 5. 测试与验证

- 新增/更新测试：`tests/speech/test_stop_hardening.py`（39 项）、`tests/runtime/test_voice_pipeline.py`（新增 7 项；原 M4B 3 项精确段长断言显式改为 `segment_padding_ms=0`，继续校验原始段送 ASR；其余原有测试语义不变）。
- 全量 `pytest`：**443 passed, 2 skipped**（工作树快进后基线为 397 passed, 2 skipped；本次新增 46 项全部通过）。
- 全仓 `ruff check .`：**All checks passed**。
- `pipeline_bench.json` 已扫描：无本机绝对路径/用户名/音频；未提交模型/WAV/录音/日志。
- 未访问手机/ADB/游戏；未改共享文件或主工作区。

复现：

```powershell
$env:PYTHONPATH = "src"
.venv\Scripts\python.exe tools\voice_bench\run_pipeline_bench.py --ablation
.venv\Scripts\python.exe -m pytest tests\speech\test_stop_hardening.py tests\runtime\test_voice_pipeline.py -q
.venv\Scripts\python.exe -m pytest
.venv\Scripts\ruff.exe check .
```

## 6. 限制、风险与下一步

1. **真实麦克风仍未验证**：所有数据来自合成 TTS/内存白噪；M3B mic 探针 ~−64 dBFS/0 段，M4D 未做真实采集。不能把合成 stop 28/28 宣称为 E6 真实麦克风门禁通过。
2. **Stop 保护范围有限**：单字片段保护仅覆盖 stop 别称末音节近音（`交/消/笑/要/下/动/手` 等，保守停手可能带来误停）；二次复核只对主结果 ≤2 字触发；更长的非同音误识、其他噪声/回声/多人声仍可能漏停，真实漏停率需实测；`取消→交。` 在 padded 主 ASR 下已恢复，但未加 padding/复核的旧路径靠单字片段保护兜底。
3. **延迟增加**：默认 160 ms padding 让送 ASR 音频更长，所有段 ASR p50 从 ~148 ms 升至 ~200 ms；32/152 短文本段额外一次原始段 ASR（每条 +~70–200 ms）。e2e（参考）p50 从 693→735 ms。若真实场景延迟敏感，可评估“仅短文本/高风险段加 padding 或复核”的自适应策略，但需重新验证 stop 召回。
4. **剩余 8 条意图漏检**（表 4）与短间隔重复文本覆盖限制；重复折叠只处理整句 exact 重复 2–4 次、base≤16 字，子串重复不折叠；重复非 stop 一律需确认。
5. **假阳性/误停权衡**：单字 `要/下/动/手/交/笑/消` 等会直接 stop（保守，优先停手）；精确非 stop 别名 `跑/撤/退/上` 不被劫持；真实对话中单字噪声触发误停率尚未测。
6. **管线仍为同步 API**：无后台采集线程/真实设备验证；`SoundDeviceAudioSource` 仍只有 fake 单测；TTS/声卡播放延迟未计入基准。
