# M4I — 真实声学回环：扬声器播报 → 默认麦克风 → 流式语音/停手（PC）

- **工作树 / 分支：** `D:\QiuQiuCopilot-wt-voice` / `feat/m2-voice`
- **基线：** `3e3990a`
- **范围：** PC 本地语音/声卡真实声学回环探针；**未访问手机/ADB/游戏；未改共享 `AGENTS.md`/`STATE.md`/`pyproject.toml`/共享 `__init__.py`**。
- **结论先行：** 真实默认物理麦克风（Intel 麦克风阵列，MME）在真实扬声器播放时**只采到微弱声学能量，Silero VAD 0 段、ASR 0 结果**；E6 真实麦克风门禁**仍阻塞**。软件增益 +40 dB 可让 VAD 偶尔成段但 ASR 不稳定（本轮 2 段/1 命中/stop 1/3），不能计为默认增益通过。立体声混音（系统 loopback）诊断 5/5 命中，但**不是麦克风、不是空气声学路径，排除在 E6 证据之外**。

## 1. 交付摘要

| 项目 | 结果 |
|---|---|
| 探针工具 | `tools/voice_bench/run_acoustic_loopback_bench.py`（默认只读枚举；`--real-audio` 显式 opt-in 才开麦/播放） |
| 探针测试 | `tests/runtime/test_acoustic_loopback_probe.py` 16 项（fake sounddevice/player 编排/清理、信号分类、设备描述、短语门禁统计、脱敏只读运行） |
| 小幅修正 | `SoundDeviceAudioSource.start()`：`InputStream.start()` 失败时关闭已创建的流，避免设备句柄泄漏（原有 534+ 测试保持通过） |
| 真实硬件访问 | `audio_hardware_accessed=true`、`microphone_opened=true`、`speaker_played=true` |
| 默认物理麦声学链路 | **未验证**：`acoustic_loopback_verified=false`（raw VAD 0 段 / 0 结果） |
| E6 真实麦克风门禁 | **blocked**（未推进到通过） |
| 产物 | `tools/voice_bench/results/acoustic_loopback.json`（脱敏）、本文件；无 WAV/音频/日志入库 |

## 2. 探针方法与判定标准

### 2.1 流程（`--real-audio`）

1. `sounddevice` 枚举默认输出/输入（索引、名称、hostapi、通道数、默认采样率），只读记录。
2. 真实 SAPI（`Microsoft Huihui Desktop`，volume=100）将 5 句短口令合成到 `tempfile.TemporaryDirectory`（用完即删、不入库）：
   - stop：`停`、`取消`、`别动`
   - 非 stop 角色切换：`你辅助`（`switch_role_support`）
   - 高风险：`顶给我`（`feed_all_to_player`，必须不可执行）
3. 默认输入 `SoundDeviceAudioSource`（`streaming` 16 kHz 优先；不支持则用设备默认采样率再重采样到 16 kHz）先测 5.0 s 环境底噪：RMS dBFS、峰值 dBFS、50 ms 窗统计、数字零比例、`dropped_chunks`。
4. 对每句：`OptInPlayer(WinsoundPlayer())` 显式 `start()` 后经默认输出真实播放；同时 `SoundDeviceAudioSource` 采集到内存（`lead 0.15s + 语音时长 + tail 0.6s`）。每句播放结束/采集结束都调用 `player.stop()` 与 `source.close()`。
5. 采集缓冲经真实 `VoiceStreamService`（`VoicePipeline` 160 ms padding + 短文本 stop 复核；真实 `StreamingSileroVAD` threshold=0.3/min_silence=0.25/min_speech=0.15/max_speech=8.0；真实 `LocalASREngine` SenseVoiceSmall int8；真实 `VoiceRuntime` + `IntentParser` 门禁；sink 为记录型 double、phrase bank 为 cache-less fail-closed double，避免回环测评期间再播音）处理，记录 VAD 段、ASR 文本、action/intent、executable、e2e 延迟、派发、错误。
6. 若默认物理麦没有形成 VAD 段/ASR 决策，则进行温和补救尝试（不改系统永久设置）：
   - **louder_playback**：把原始 SAPI WAV 振幅 ×4（clip 到 ±0.98）后重新真实播放并采集默认麦；
   - **software_gain**：对默认麦采集缓冲应用 +40 dB（×100）数字增益后重送真实 VAD/ASR（数字增益不创造声学信号，只放大已采到的内容）；
   - **alternate_physical_inputs**：枚举并尝试最多 6 个其它物理输入设备（排除 virtual/stereo mix/扬声器监视端点），每台采环境 + 播放 `停` 并送 VAD/ASR（若模型已加载）。
7. **非声学诊断**（仅作链路旁证，不进入麦克风证据）：对虚拟音频设备/立体声混音/扬声器监视端点在播放 `停` 时采集，并用真实 VAD 是否成段来筛选；选中的设备再跑完整 5 句真实 VAD/ASR 流程。JSON 中明确标注 `acoustic=false`、`real_microphone_evidence=false`。

### 2.2 信号/成功判定

- `signal_detected`（能量可见）：播放期间 RMS 相对环境底噪 ≥ +6 dB 且 RMS > −80 dBFS，或 VAD 有段且 RMS > −80 dBFS。
- `acoustic_chain_verified` / `acoustic_loopback_verified`：**仅当默认物理麦克风在默认增益下产生 VAD 段且至少一条 ASR→runtime 结果**时为 true；仅能量上升不算成功。

## 3. 环境与设备探测（本次实际运行）

- Windows 11（`Windows-11-10.0.26100-SP0`），Python 3.12.16；`sounddevice 0.5.6`、`winsound`、SAPI 合成均可用。
- 输入设备 17 个、输出设备 13 个。
- 默认输出：索引 4 `扬声器 (Realtek(R) Audio)`，MME，2 通道，默认 44100 Hz。
- 默认输入：索引 1 `麦克风阵列 (适用于数字麦克风的英特尔® 智音技术)`，MME，4 通道，默认 44100 Hz；16 kHz 输入 `check_input_settings` 通过（实际以 16 kHz 采集）。
- 模型加载：Silero VAD 123.8 ms；SenseVoiceSmall int8 3563.7 ms（CPU，4 线程，zh，use_itn）。
- 探针 `--real-audio` 下共真实播放 23 次/停止 23 次（含各轮补救与诊断），`speaker_shutdown`：`armed=false`、`playing=false`；所有采集 `source_closed=true`、`dropped_chunks=0`。

## 4. 环境底噪（默认物理麦，5.0 s 采集）

| 指标 | 本次结果 |
|---|---|
| 实采时长 / 块数 | 4.98 s / 249 chunks |
| `dropped_chunks` | 0 |
| RMS dBFS | **−94.03** |
| 峰值 dBFS | −80.77 |
| 数字零比例（<1e-7） | 66.01% |
| 50 ms 窗 RMS | min −97.30 / median −95.80 / max −84.39 dBFS |

说明：多次运行的底噪 RMS 在 −87.8 ～ −95.3 dBFS 间波动（可能为麦克风阵列 AGC/本底噪声变化），始终极低且多数采样接近数字零；这是物理麦增益/静音侧的问题线索，不是正常房间底噪。

## 5. 默认物理麦真实声学回环（SAPI 经真实扬声器 → 默认麦）

| 口令 | 期望意图 | 采集 RMS dBFS | 峰值 dBFS | 相对底噪 Δ | VAD 段 | ASR/动作 |
|---|---|---|---|---|---|---|
| 停 | stop | −92.43 | −76.33 | +1.60 dB | 0 | — |
| 取消 | stop | −82.10 | −57.64 | +11.93 dB | 0 | — |
| 别动 | stop | −77.52 | −55.66 | +16.51 dB | 0 | — |
| 你辅助 | switch_role_support | −84.54 | −64.29 | +9.49 dB | 0 | — |
| 顶给我 | feed_all_to_player | −83.37 | −61.68 | +10.66 dB | 0 | — |

汇总：5 句 **0 VAD 段、0 ASR 结果、0 stop 检出（期望 3）、0 派发、0 误停**；仅有 1 句达到能量阈值（`别动`，Δ +16.51 dB 且 RMS>−80 dBFS），其余虽有轻微能量上升但低于 −80 dBFS。`acoustic_loopback_verified=false`，`acoustic_chain_verified=false`。

**判读：** 默认物理麦确实拾到一点空气传播的声能（播放时峰值从 −81 dBFS 升至 −56 dBFS 左右），但原始增益下太弱，Silero VAD 无法成段，因此没有 ASR 输入，也没有任何 stop/门禁结论；不是管线误判，也不是文件回放。

## 6. 温和补救尝试（不改系统永久设置）

| 尝试 | 结果 |
|---|---|
| **louder_playback**：`别动` WAV ×4 振幅，真实扬声器重播，默认麦采集 | 采集 RMS −79.23 dBFS、Δ +14.80 dB；**VAD 0 段**、无结果 → 单纯提高播放幅度仍不够 |
| **software_gain**：对默认麦原始采集 ×100（+40.0 dB）后重送真实 VAD/ASR | 4/5 句能量达阈值；**VAD 2 段**；`别动` → ASR “也动。” → **stop**（M4D 单字/尾音节 stop 保护）；`顶给我` → ASR “给我。” → clarification、intent=None、executable=False；其余 3 句 VAD 0 段。summary：intent hits **1/5**、stop **1/3**、高风险 1/1 安全（不可执行）、派发 **0**、errors 0；2 条结果的 e2e 均值 338.73 ms（p50 338.73、p95 346.89） |
| **alternate_physical_inputs**：6 个候选物理输入（Microsoft 声音映射器 Input、主声音捕获驱动程序、麦克风阵列 MME/DirectSound/WASAPI、Realtek HD Audio Mic1/Mic2 WDMKS） | 6/6 可打开；**全部 VAD 0 段**。WDMKS Mic1/Mic2 为数字零（−150 dBFS）；其余环境 −87～−93 dBFS、播放期间 −77～−93 dBFS（仅噪声级起伏） |

- 多次运行的 `software_gain` 结果不稳定：曾出现 VAD 4/5 段但 ASR 0 命中，也曾出现 VAD 2/5 段、命中 1、stop 1/3。**不能**把增益辅助结果当作默认增益声学回环通过；它只说明物理麦增益/灵敏度严重不足，原始采集里的语音信噪比接近/低于 ASR 可用门限。
- 这些数字是**合成 SAPI 语音经真实扬声器空气传播**、再由默认物理麦采集；不是人声/房间噪声/口音验收，`human_hearing_verified=false`。

## 7. 非声学诊断（虚拟设备/系统混音，明确排除在 E6 证据之外）

为判断“是管线问题还是硬件/增益问题”，另外测试了虚拟/loopback 设备（JSON 中 `non_acoustic_diagnostics.acoustic=false`、`real_microphone_evidence=false`）：

- `麦克风 (ToDesk Virtual Audio)`（MME 2 / DirectSound 8 / WASAPI 14）：播放时 RMS ≈ −20.7 dBFS，能量很强，但真实 Silero VAD **0 段**；进一步检查其采集波形能量集中在极低频（谱质心 ≈ 27 Hz）、非语音形态，因此不作为语音回环证据。
- `立体声混音 (Realtek HD Audio Stereo input)`（WDM-KS 16）与 `电脑扬声器 (Realtek HD Audio output with SST)`（WDM-KS 19）：真实 VAD 可成段，ASR 对 `停` 输出“停。”→ stop；按 VAD 成段优先选中 **立体声混音 16** 做完整链路诊断（48 kHz 采集→16 kHz 重采样）。
- 立体声混音（**系统输出回环，不是麦克风**）5 句真实 VAD + 真实 SenseVoice + 真实 VoiceRuntime 结果：

| 口令 | VAD 段 | ASR 文本 | action | intent | executable | e2e ms |
|---|---|---|---|---|---|---|
| 停 | 1 | 停。 | stop | stop | True | 283.63 |
| 取消 | 1 | 取消。 | stop | stop | True | 285.77 |
| 别动 | 1 | 别动。 | stop | stop | True | 285.65 |
| 你辅助 | 1 | 你辅助。 | dispatch | switch_role_support | True | 291.65 |
| 顶给我 | 1 | 顶给我。 | clarification | feed_all_to_player | **False** | 290.47 |

汇总：5/5 VAD 段、5/5 意图命中、stop **3/3**、误停 0、高风险 1/1 门禁（不可执行）、派发 1（仅 `你辅助` 的精确角色切换，属预期可执行）、errors 0；e2e p50 **285.77 ms**、p95 **291.41 ms**。

**结论：** 真实 VAD + SenseVoice + VoiceRuntime + VoiceStreamService 链路本身在清晰系统回环音频上可正常工作（stop 3/3、高风险门禁保持）；问题定位在**默认物理麦克风的原始增益/灵敏度**，不是 VAD/ASR/门禁代码。但系统回环不是空气声学路径，**绝不能**作为真实麦克风/E6 证据。

## 8. E6 状态

- **E6 真实麦克风门禁：blocked（未通过）。**
- 原因：默认物理麦（Intel 麦克风阵列 MME）在默认增益下仅有微弱声学耦合（峰 −56～−76 dBFS，VAD 0 段）；+40 dB 软件增益仅偶发 VAD 2–4 段且 ASR 不稳定；6 个备选物理输入在默认增益下全部 0 段；虚拟/立体声混音仅系统 loopback，不能计入。
- 后续若要推进 E6：检查 Windows 输入音量/静音与麦克风隐私权限、Intel 阵列驱动/AGC 设置（需人工在系统层操作，本探针不改永久设置）；或换用外接 USB 麦克风/耳机麦，再运行同一 `run_acoustic_loopback_bench.py --real-audio`。即使之后合成声学回环成功，也仍只是合成语音空气回环，不等于人声/噪声/口音验收，`human_hearing_verified=false`，真实麦克风门禁需另按 E6 全量条件评估。

## 9. 测试与验证

- 新增 `tests/runtime/test_acoustic_loopback_probe.py` **16 项**（无真实硬件）：
  - `dbfs/peak_dbfs` 与 `classify_signal`（空/正弦/低于 −80 dBFS 底噪门限/VAD 单独成段）；
  - fake `sounddevice` 默认设备描述与输入采样率选择；
  - `capture_audio` 用 fake `InputStream` 回调采集 + fake player：验证 `play_started`/`stop_called`/`source_closed`/`dropped_chunks`/采样值 dBFS、32 kHz→16 kHz 重采样；
  - 启动失败与播放失败清理：`InputStream.start()` 失败时已创建流仍被关闭（`SoundDeviceAudioSource` 修正）、player.stop 始终尝试、source 关闭、无采样；
  - 空采样 `analyze_capture` 安全返回；
  - 虚拟/loopback 名称识别（ToDesk Virtual Audio、立体声混音、电脑扬声器 SST 为 True；物理麦克风阵列/Fake Mic 为 False）；
  - `summarize_phrase(s)` 的 stop/dispatch/高风险门禁计数（含 `vad_segments_total`）；
  - `clean_error` 去除 Windows 路径；
  - `run(real_audio=False, sd_module=fake, ...)` 只读：`InputStream` 调用 0 次、`audio_hardware_accessed=false`、JSON 脱敏且不含 `samples16k`。
- 全量 `pytest`：**550 passed, 2 skipped**（基线 513+21=534，加本工作 16 项）；全仓 `ruff check .`：**All checks passed**；`compileall` 退出码 0。
- `acoustic_loopback.json` 脱敏检查通过（无 `C:\...`、`Users\`、`AppData`、临时目录名、`samples16k`）；所有 SAPI 临时 WAV 在 `TemporaryDirectory` 中生成并删除。

## 10. 限制与下一步

1. **真实麦克风门禁仍阻塞**：默认物理麦 gain 太低，不能声称任何真实麦克风验收通过。
2. 本探针为合成 SAPI 语音 + 空气回环；不是人声、真实房间噪声、距离/方向/口音测试；`human_hearing_verified=false`。
3. 底噪/增益在多次运行间可变（mic AGC/系统状态），软件增益辅助结果不稳定；JSON 为一次代表性运行 + 文档记录观察到的波动范围。
4. 未修改系统音量/静音/隐私设置（避免永久改动）；需人工检查 Windows 输入设备音量/静音与隐私权限，或改用外接麦后重跑。
5. 立体声混音/电脑扬声器 SST/ToDesk Virtual Audio 属 OS 回环/虚拟设备，只用于链路诊断，不参与 E6 判定。
6. 下一步：人工修复默认麦增益后重跑 `run_acoustic_loopback_bench.py --real-audio`；如需更多证据可增加多轮环境底噪统计；真实麦克风通过前 E6 保持 blocked。

## 11. 产物

- `tools/voice_bench/run_acoustic_loopback_bench.py`（新增）
- `tools/voice_bench/results/acoustic_loopback.json`（新增，脱敏）
- `tests/runtime/test_acoustic_loopback_probe.py`（新增 16 项）
- `src/qiuqiu/runtime/voice_pipeline.py`（小幅修正：`SoundDeviceAudioSource.start()` 启动失败时关闭流）
- `docs/workstreams/m4i-acoustic-loopback.md`（本文件）
