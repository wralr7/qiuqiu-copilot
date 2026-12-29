# Project State

- **Phase:** M0–M2 complete (`v0.2.0-m2`); M3 mostly merged; active follow-ups: M3G training-camp center/cross-spit calibration, M4A offline training macro, M4B streaming voice pipeline.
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

## Active cards

- `docs/tasks/M3G-center-cross-spit.md` — device worker, clean emulator only: train-camp 中吐集球 / 交叉吐集球.
- `docs/tasks/M4A-training-macro.md` — core worker, offline: encode verified spore-split recipe as cancel-safe fake-backend macro.
- `docs/tasks/M4B-streaming-voice.md` — voice worker, PC only: streaming audio→VAD→ASR→VoiceRuntime with stop preemption.

## Lead-verified checks

- On `706b5bb`/pre-M3F merge: full core pytest 358 passed, 1 skipped; both knowledge validators OK; ruff all checks passed.
- Worktrees: device `feat/m2-device`, core `feat/m2-core`, voice `feat/m2-voice`; all merged work is fast-forwarded/synced before follow-ups.
- No APK, raw screenshots/audio/models, personal UID/nickname/serial in tracked files; ignored artifacts only.

## Open risks

- Dynamic stop/inertia, joystick deadzone/speed curve, input-to-visual latency, spit cost/rate, split/merge cooldown/cap: not yet calibrated.
- Real microphone/noise/distance unchanged: synthetic loopback only; mic probe too weak and unverified.
- Screen-state classifier only smoke, no in-game entity/HUD detection or live PTS→WorldSnapshot integration.
- Advanced terms (钩球/勾球, 外包, 弓箭 etc.) remain community hypotheses with conflicting definitions; no tested high-level match macro.
- M5 advanced moves and M6 live 巨星大逃杀 remain gated behind M4/controlled experiments.
