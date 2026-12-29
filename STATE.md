# Project State

- **Phase:** M0–M2 complete, tag `v0.2.0-m2`; M3 parallel workstreams active (training-camp calibration, voice runtime/VAD, video decode + vision skeleton).
- **Version model (lead decision):** base APK **19.6.0 (1960)**, signed by `O=ztgame`; clean online runtime auto-hotfixes to **19.7.3(83001217)**. Treat `runtime_version: 19.7.3(83001217)` as the current live target for M3+ calibration; always record base APK version separately.
- **Mode decision:** user's “巨行星逃杀” matches current client's official **巨星大逃杀** (2-player, start 1000 points; “巨行星大逃杀” is an inconsistent recommendation-card label leading to the same lobby). `巨行星` / `巨行星模式` is a separate big-ball free mode; `团战巨行星` appears only in the virtual-cursor settings list and is not currently playable in the 15-mode list. “巨行星逃杀” is not a client label.
- **Branch:** `main`
- **Last update:** 2026-12-30
- **M1 research commit:** `1165047d1dfe824ba8d92ed301c160beb1d9dd1c`
- **Last local commit:** see `git log -1` (M2 closeout / M3 assignment commit).

## Completed milestones

### M0 — setup
- Workspace `D:\QiuQiuCopilot`, MIT public repo `https://github.com/wralr7/qiuqiu-copilot`.
- DSH preset `qiuqiu-dev` + project Skill + cross-session messaging + event-driven/watchdog monitoring.

### M1 — research (`v0.1.0-research`)
- 31 registered sources; 5 research docs; 5 knowledge YAMLs; 18 mechanism rules, 4 mode candidates, 26 technique cards, 23 command intents.
- No technique is marked `verified_for_version`; UID/season/priority/inner-outer-spit/roles/modes are separated and evidence-graded.
- Four-quarter hook, outer wrap and bow-and-arrow remain hypotheses with staged validation plans E5.

### M2 — platform/offline skeleton (`v0.2.0-m2`)
- **Offline core (`377266a`):** Pydantic world/geometry, deterministic `IntentParser`, fail-closed `TechniqueSpec`, latched-stop macro state machine. 161 core tests.
- **Voice probe + normalization (`1c33b60`, `2a6e6a6`):** SenseVoiceSmall int8 CPU decode p50 ~56 ms; raw synthetic command exact match 65.8% SAPI / 81.2% edge; pypinyin normalization raised intent hit 38/54 → 53/54 (70.4% → 98.1%), only `别浪→别了` remains ignored; stop 9/9; feed/merge 14/14 still require confirmation and are non-executable; non-stop phonetic matches never executable; 55 normalization tests.
- **Device probe (`0433ae7`):** official scrcpy 3.3.4 checksum verified; dynamic settings page 29.50 FPS / 296 frames in 10.035 s; two-finger hold/move/release verified (`P:2/2→0/2`); cleanup no residual pointers.
- **E0 blocked on phone (`0433ae7`):** phone has third-party `洛刃` overlay and LSPosed modules (`洛刃`, `LockBall`, `Deer God`, `HookVip`, `核心破解`); phone is not a clean baseline and its game modules were not touched.
- **Clean E0 (`e26e19a`):** fresh LDPlayer 9.1.40 instance `QiuQiuCleanE0` (Android 9, 1080×1920, root disabled, no injection packages). Verified APK pulled read-only from phone: `com.ztgame.bob` 19.6.0 (1960), 172,633,180 bytes, SHA-256 `3afa3418…14d3`, signature `O=ztgame`, cert SHA-256 `2f900882…4e20`. Runtime forced hotfix to 19.7.3(83001217).
- **Clean E0 facts:** 15 playable modes; no `巨行星逃杀` label; `巨星大逃杀` official label, 2-player, start 1000 points, 百人竞技 18:00–01:00 daily / 12:00–01:00 weekends-holidays, emulator players enter emulator pool; `巨行星` list label/title `巨行星模式`, start 600000t; official default controls and game settings recorded in `docs/research/e0-client-19.6-clean.md`; unknown rules remain unknown.
- **Lead validation:** all 277 tests pass on main; ruff all checks passed after device cleanup.

## Active M3 cards

- `docs/tasks/M3A-training-camp-calibration.md` — device worker, clean emulator only: calibrate training-camp joystick/tap-stop/split/spit with scrcpy, no matchmaking.
- `docs/tasks/M3B-voice-runtime.md` — voice worker, PC only: wire IntentParser/ASR/cached TTS/stop cancellation into runtime; VAD/noise bench, no game input.
- `docs/tasks/M3C-video-vision.md` — core worker, offline: H.264 decode to frames, screen-state/provider scaffold, baseline using ignored clean E0 screenshots; no device access.

## Open risks / unknowns

- Real microphone/noise/distance and VAD have not been measured; all ASR metrics are synthetic loopback.
- Clean runtime is hotfixed 19.7.3, not pure 19.6.0; pure 19.6.0 runtime not preserved.
- `团战巨行星` entry/rules; full `巨星大逃杀` in-match parameters (shrink timings, revives, last-ball rule, cooldowns, cell cap); macro cooldown curve; full step evidence for four-quarter hook / outer wrap / bow-arrow.
- No game control macro may execute until its technique card is `tested` and version/mode verified.
- Emulator E0 screenshots/APK are in ignored artifacts only; never commit APK, raw captures, personal UID/nicknames.

## Next step

Complete M3A/B/C in parallel worktrees; lead reviews each branch, runs full lint/tests, integrates to main, updates versioned profiles and advances to training-camp basic skill implementation. M6 live 巨星大逃杀 remains blocked on M3–M5 gates.
