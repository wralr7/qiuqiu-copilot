# Project State

- **Phase:** M1 signed off (`v0.1.0-research`); M2 first wave merged (device probe, offline core, voice probe). M2D clean-baseline E0 and M2E voice normalization are the next active follow-ups.
- **Game version:** 19.6.0 on connected Android phone; all research claims still need current-client verification.
- **Branch:** `main`
- **Last update:** 2026-12-30
- **M1 research commit:** `1165047d1dfe824ba8d92ed301c160beb1d9dd1c`
- **Last local commit:** see `git log -1` after the M2 orchestration commit.

## Current milestone

M2 — Platform and offline skeleton. First wave results:

- M2B offline core merged (`377266a`): Pydantic world/geometry, deterministic `IntentParser`, fail-closed `TechniqueSpec`, latched-stop macro state machine. 161 tests passed.
- M2C voice probe merged (`1c33b60` / merge `1466b30`): SenseVoiceSmall int8 CPU decode p50 ~56 ms; raw synthetic command exact match 65.8% SAPI / 81.2% edge; cached TTS prepare ~0.02 ms hot. 31 tests passed.
- M2A device probe merged (`0433ae7` / merge `ef7cac5`): official scrcpy 3.3.4 video + multi-touch backend; dynamic settings page 29.50 FPS / 296 frames in 10.035 s; two-finger hold/release verified; cleanup no residual pointers. 30 tests passed.
- **E0 gate blocked:** the connected phone loads third-party `洛刃` overlay and LSPosed modules (`洛刃`, `LockBall`, `Deer God`, `HookVip`, `核心破解`). It is not a clean 19.6.0 baseline. No official mode labels or operation settings were signed off; no match or in-game input was sent.

Next active cards:

- `docs/tasks/M2D-clean-baseline.md` (new clean emulator baseline for E0; no phone module changes)
- `docs/tasks/M2E-voice-normalization.md` (pypinyin + real ASR confusion regression)

M3 training is not authorized until clean E0 facts and device/core/voice gates pass.

## Done

- M0: workspace, DSH preset/skill, open-source skeleton and session handoff protocol.
- M1 research (31 registered sources: 4 official, 24 community/Wiki, 3 historical/user):
  - `docs/research/mechanisms.md`: UID vs season/registration cohort vs devour priority vs inner/outer spit; core split/spit/merge/limit rules; behavioral roles and command semantics.
  - `docs/research/modes.md`: 巨行星模式, 团战巨行星, 巨星大逃杀 and unresolved “巨行星逃杀” naming; current-known rules and client verification checklist.
  - `docs/research/techniques-basics.md`: move, stop, split, spit, center spit, straight-four/four-way/eight-part center merge, triangle side merge, rotation merge.
  - `docs/research/techniques-advanced.md`: evidence-gap decomposition for four-quarter hook, outer wrap, bow-and-arrow; overviews for side expansion, mother/flower mother, launch variants, immortal guide, shooting, fixed-point spit, snake hand, ball lock.
  - `docs/research/validation-plan.md`: E0 client inventory, E1 UID/season isolation, E2 inner/outer spit, E3 core mechanics, E4 basics, E5 staged recording, E6 command drills, E7 game-escape observation log.
  - `docs/research/source-register.md`: updated with all source IDs, access limits and unresolved-source list.
  - `knowledge/*.yaml`: 18 mechanism rules, 4 mode candidates, 26 technique cards, 23 command intents, updated account-profile example.
- M2 orchestration: shared Python project scaffold, parallel protocol and workstream cards.
- M2 first wave merged: device probe, offline core, local voice probe; M2D/M2E follow-up cards created.

## Key findings and evidence boundaries

- Official 2025-12-20 announcement explains “高赛季/赛季号” as consensual shorthand for devour priority: since 2018, earlier-registered accounts win simultaneous consumption of spores, spikes and split cells. It does **not** use the terms inner/outer spit or define an effective-season formula.
- `entity_uid` is an identity/grouping field only; it must not be used to infer season, registration time, priority or inner/outer spit.
- “内吐/外吐” remains a community/hypothesis model tied to contested multi-cell geometry and priority; it is not yet proven as an independent account attribute. Input-level cross spit/center spit is a separate layer.
- Normal 16-cell limit has mode-specific exceptions: Wiki lists survival-item race, trick peak and 侠影成双; 侠影成双 can reach 32 across shadow+normal cells; official 疯狂巨行星 announcement says up to 128 cells and one-click 32-split.
- At least in team mode, teammates cannot eat each other's last ball (Wiki). Therefore “顶给我/全喂我” cannot promise 100% transfer until the target mode and last-ball rule are tested.
- Merge cooldown is mass-dependent, but exact seconds/curve remain `unknown`; community claims conflict (e.g. 12–15s anecdote vs old source-analysis hints).
- Four-quarter hook/勾球, outer wrap and bow-and-arrow do **not** have complete verified step sources; their cards remain `hypothesis`/`community` with `verified_for_version: []` and E5 validation requirements.
- Mode naming is unresolved: official 2025-06 announcement uses both “巨星大逃杀” and “巨行星逃杀” in the same page; 19.6.0 client label still needs E0 read-only check.

## Tests

- M1 knowledge YAML: 5 files parse; 26 technique cards have unique IDs/sources and empty `verified_for_version`; 31 source IDs resolve.
- M2B: pytest 161 passed; ruff passed (lead re-ran in core worktree).
- M2C: pytest tests/speech 31 passed (lead re-ran in voice worktree); result JSON has no local paths/device identifiers.
- M2A: pytest tests/device 30 passed (lead re-ran in device worktree); scrcpy 3.3.4 checksum verified; no tracked personal serial/UID matches.
- Runtime restrictions: no game match, no in-game control input, no injection/root use, no raw captures/APK/models committed.

## Blockers and open research questions

- **M2D:** E0 clean baseline blocked on contaminated phone; clean emulator/APK route assigned. Official mode labels and rules remain unsigned.
- **M2E:** raw ASR exact match is insufficient; normalization/regression assigned.
- Still unknown: inner/outer spit attribution and mode scope; exact merge cooldown curve; current-mode 16-cell exceptions; full step/timing sources for hook/outer wrap/bow-and-arrow; exact boundary of “全喂我” under last-ball protection.
- Official announced dynamic team priority in 夺宝大逃杀 is a planned/mode-specific mechanism, not yet verified for 19.6.0 or other modes.

## Next step

Worker sessions M2A (device) and M2C (voice) continue as M2D and M2E in their existing worktrees after lead fast-forwards them to main. Lead reviews each branch, runs checks, merges, updates `STATE.md`, tags/pushes. M3 training is not authorized until clean E0 facts and device/core/voice gates pass.
