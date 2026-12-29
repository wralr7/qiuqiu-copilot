# Project State

- **Phase:** M0–M2 complete (`v0.2.0-m2`); M3 core training/knowledge merged; M4 in progress; active follow-ups: M3H four-part cooperative tutorials, M4C training device adapter, M4D voice stop/noise hardening.
- **Version model:** base APK **19.6.0 (1960)**, signed `O=ztgame`; clean online runtime auto-hotfixes to **19.7.3(83001217)** — calibration profiles bind to the runtime version and record base APK separately.
- **Target mode:** user "巨行星逃杀" = current client's official **巨星大逃杀** (2-player, start 1000 points; recommendation card inconsistently says 巨行星大逃杀). `巨行星`/`巨行星模式` is a separate mode; `团战巨行星` only appears in virtual-cursor settings and is not in the 15 playable modes.
- **Branch:** `main`; public repo `https://github.com/wralr7/qiuqiu-copilot` (MIT).
- **Last update:** 2026-12-30

## Closed milestones

- **M0:** DSH preset/project Skill, workspace, open-source repo, cross-session monitoring.
- **M1 (`v0.1.0-research`):** 31-source mechanics/technique research baseline; no verified automated techniques.
- **M2 (`v0.2.0-m2`):** offline core (world/geometry, IntentParser, fail-closed TechniqueSpec, macro state machine), local ASR/TTS probe + pinyin normalization (54 ASR outputs intent hit 70.4%→98.1%, stop 9/9, high-risk 14/14 remain non-executable/confirm), scrcpy 3.3.4 device video/multi-touch probe, clean LDPlayer E0 baseline, full tests/lint green.

## M3 merged results

- **M3B voice runtime/VAD (`15eaaa3`):** VoiceRuntime with stop preemption clearing announcements and stopping sink/TTS; clarification/research-only never dispatch; cached-phrase fail-closed/cooldown; Silero VAD synthetic bench (38/38 detected; coverage ≥90% quiet 34/38, 20dB/10dB noise 31/38; 0/5 silence-noise false segments; tail p50 336/620/644ms). Real microphone not verified; energy fallback has noise false positives.
- **M3C video/vision (`78d13af`):** PyAV Annex-B decode; real ignored H.264 296 frames, 4138.7ms (71.5fps) decode+BGR; explicit timestamps required (no guessed fps); conservative screen-state smoke baseline only (8 train/15 held-out same-session, rules only in train, post-hoc guard disclosed as non-blind).
- **M3D glossary (`b915df9`):** `USER-ORAL-2026-12-30` archived; 54 canonical terms, 105/105 source name/alias/slang mappings (100%), 91 ambiguity notes; community terms stay community/untested; techniques now 28 cards, all `verified_for_version: []`; one-page `docs/research/learning-path.md`.
- **M3E settings (`6580609`):** `USER-ORAL-SETTINGS-2026-12-30` archived; 35 settings, 48/48 names mapped, 7 competitive-start bullets; vs E0: 12 matches, 8 name differs, 14 not observed, 1 device-specific; no auto-setting changes.
- **M3A/M3F training camp (`10cfdc3`, `b444274`):** clean QiuQiuCleanE0, runtime 19.7.3(83001217), landscape 1920×1080, scrcpy/screenshot/input 1:1. Verified physical move hold (26.5% background change), 80ms spit produces spore, 80ms split release 1→2 cells, and **三连 `吐孢子分身` 教学 3/3 + 训练完成** with verified recipe: horizontal move (0.50,0.72)→(0.72,0.72) ~400ms → wait 0.50–0.60s → 3× spit at (1700,970) 80ms down/80ms gap → wait 0.85s → split at (1827,973) 80ms down/up; each new round must horizontally re-aim. Dynamic stop remains unverified because tutorial locks ball; self-room requires Gold II. No match or real-game input; phone LSPosed modules untouched.
- **M3G center/cross-spit (`38028c7`):** `中吐集球` **3/3 + 训练完成** with verified recipe: each round tap (320,880) 60ms without drag → wait ~0.40s → 10 spits at (1700,970) 80ms down/up, 80ms gap, without touching joystick; rounds 2/3 needed a second 10-spit group. `交叉吐集球` entered real tutorial and triggered split (1827,973), in-shadow joystick offset, and two-finger spit streams, but all 11 attempts remained 0/3; only action triggers verified, completion not verified.
- **M4A offline training macro (`d02a5a3`):** `SporeSplitTutorialMacro` reproduces the verified three-round recipe with strict profile/runtime/coordinate/verified checks, injected backend/clock/wait/verify hooks, no real sleep, stop preemption + `stop_all`, timeout/exception cleanup, and `TUTORIAL_DONE` only after third-round verify returns true. Offline tutorial-only; not a live-game macro.
- **M4B streaming voice (`8f3e5c5`):** streaming audio→VAD→ASR→VoiceRuntime pipeline; 152 synthetic streams (38 SAPI×4 conditions) segmented 152/152 consistently with offline; intent 123/152 (80.9%); feed/merge high-risk 40/40 fail-closed; dispatch 17 real envelopes all role switches; stop 27/28 (10dB white noise `取消→交。` missed), false stop 0; e2e reference-end→decision p50 690.7/p95 892.6ms. Real microphone and real TTS/speaker still unverified; E6 gate not passed.
- **M4C training adapter (`f132828`):** `ScrcpyTrainingBackend` adapts M4A macro to injected touch controller protocol with 1920×1080/0-rotation identity mapping only, guard before every touch, active-pointer tracking, fail-closed cleanup/LIFO `stop_all`, fake-controller 55 tests; full 3-round 33-touch integration via fakes; no real device code path.
- **M4D voice hardening (`bc18e45`):** 160ms VAD padding, ≤2-char stop recheck on original segment (only accept stop), exact whole-utterance repetition folding (non-stop repeats force confirmation), single-char stop-final-syllable protection. Synthetic 152 streams: intent 144/152 (94.7%), stop 28/28, false stops 0, high-risk 40/40 fail-closed (0 dispatched), VAD segmentation 152/152 unchanged; ASR p50 199.7ms, e2e reference p50 735.2/p95 939.9ms; real microphone still unverified.
- **M4E voice stream service (`2d7d261`):** `VoiceStreamService` with producer/worker daemon threads, bounded queue (block backpressure or emergency-stop overflow), thread-safe snapshots/context manager, and external `request_stop()` that stops sink/TTS/clears buffers/closes source even while slow ASR is blocked; late ASR results are discarded without dispatch. Benchmark service-level preempt stop p50 0.296ms (real VAD + fake blocking ASR + memory doubles); synthetic 152 streams with fake ASR scheduling validated 0 errors; real-ASR 8-stream subset stop 4/4/high-risk 4/4 gated/no dispatch; real microphone and real TTS playback still unverified.
- **M4G cached TTS playback stop (`e2a613f`):** `OptInPlayer` gate, `WinsoundPlayer` state/errors, locked `CachedPhraseBank`, `VoiceRuntime` stop serialization, `voice_wiring.py`; real SAPI+Realtek speaker opt-in 5/5 stop trials (`PlaySound` stop API p50 34.66ms/p95 35.08ms; first short phrase 187ms disclosed), queue cleared, post-stop playing false; physical silence/human hearing and real microphone remain unverified.
- **M4F cooperative camp macros (`e629d75`):** offline multi-pointer macros for verified M3H line/four-way recipes; line 28 events/4000ms per round, four-way 29 events/5430ms per round (pointer1 hold/arc, pointer2 splits), strict M3H profile/runtime/status/verified validation mutating 47 ways rejected, explicit per-round verify hook, third verify only DONE, stop/cleanup all active pointers; 162 tests; no device access.
- **M4I acoustic loopback (`c06ce53`):** real default output (Realtek MME) + default physical input (Intel mic array MME) tested; ambient RMS −94.03 dBFS, SAPI air-path loopback 5 phrases gave 0/5 VAD segments, 0 ASR results; +40dB software gain unstable (2/5 segments, 1 stop), alternate physical inputs 0 segments; system stereo-mix loopback (explicitly non-acoustic) got 5/5 VAD, 5/5 intent, stop 3/3, high-risk gated; E6 real microphone gate remains **blocked** at default gain; no audio committed.
- **M3J live vision pipeline (`397c7e5`):** offline external-PTS H.264 access-unit decoder + `LiveVisionStatePipeline`; mandatory explicit PTS, strict monotonicity, 1920×1080/0-rotation, 500ms stale threshold, 0.60 confidence and unknown/error fail-closed gates; config cache/real socket not included; 64 new tests, full core 785 passed/2 skipped, ruff passed.
- **M3H cooperative four-part tutorials (`deb6bf6`):** clean E0 training camp only; both `直线四分中合` and `四方四分中合` completed **3/3 + 训练完成** with verified multi-pointer recipes. Line: two independent right-offset starts with pointer2 split at (1827,973), hold/release timing, stop tap (320,880), then 8 split clicks (80ms down/up, 170ms gap). Four-way: right offset, settle, pointer1 hold ~1.2s, clockwise arc to (500,920), second split, stop tap, 8 split clicks; wrong directions/timing trigger explicit direction/angle errors. Locked higher cooperative tutorials were not entered yet.
- **M3I unlock check (`63a063d`):** after M3H both four-part tutorials show E rating; higher cooperative tutorials remain locked by real-match rank conditions: 八分中合 needs 直线四分中合 C or Diamond I; 三角侧合 needs 四方四分中合 C or Diamond I; 旋转合球 needs 八分中合 C or Master I. No higher tutorial entered; no match/real-game input or unlock workaround.

## Active cards

- `docs/tasks/M4H-live-training-macro-regression.md` — device worker, clean emulator training-camp only: offline-validated success detector + real scrcpy controller controlled M4A/M4C regression.
- `docs/tasks/M3K-scrcpy-vision-adapter.md` — core worker, offline: scrcpy video packet parsing + SPS/PPS caching into M3J live vision pipeline.

## Lead-verified checks

- On M4G commit `e2a613f`: full voice-worktree pytest 534 passed, 2 skipped; ruff passed; `tts_stop_bench.json` verified real_player.used=true, 5 trials, `real_microphone_verified=false`, `human_hearing_verified=false`.
- On M3I commit `63a063d`: device profile YAML parsed; M4H card's higher tutorials are explicitly locked behind real-match rank conditions; device tests 101 passed per worker.
- On M4E commit `2d7d261`: full voice-worktree pytest 513 passed, 2 skipped; ruff all checks passed; service bench JSON verified summary (stop preemption 8/8, late results dropped 8, post-stop dispatch 0).
- Earlier M4C commit `f132828`: core full pytest 461 passed, 2 skipped; ruff passed; M4D commit `bc18e45`: voice full pytest 443 passed, 2 skipped; pipeline summary verified (intent 144/152, stop 28/28, high-risk 40/40 gated, 0 dispatched).
- Worktrees: device `feat/m2-device`, core `feat/m2-core`, voice `feat/m2-voice`; all merged work is fast-forwarded/synced before follow-ups.
- No APK, raw screenshots/audio/models, personal UID/nickname/serial in tracked files; ignored artifacts only.

## Open risks

- Dynamic stop/inertia, joystick deadzone/speed curve, input-to-visual latency, spit cost/rate, split/merge cooldown/cap: not yet calibrated.
- Real microphone/noise/distance unchanged: synthetic loopback only; mic probe too weak and unverified.
- Screen-state classifier only smoke, no in-game entity/HUD detection or live PTS→WorldSnapshot integration.
- Advanced terms (钩球/勾球, 外包, 弓箭 etc.) remain community hypotheses with conflicting definitions; no tested high-level match macro.
- M5 advanced moves and M6 live 巨星大逃杀 remain gated behind M4/controlled experiments.
