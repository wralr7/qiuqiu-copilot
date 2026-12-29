# Project State

- **Phase:** M1 research signed off and tagged `v0.1.0-research`; M2 parallel workstreams assigned (device/E0, offline core, voice POC).
- **Game version:** 19.6.0 on connected Android phone; all research claims still need current-client verification.
- **Branch:** `main`
- **Last update:** 2026-12-30
- **M1 research commit:** `1165047d1dfe824ba8d92ed301c160beb1d9dd1c`
- **Last local commit:** see `git log -1` after the M2 orchestration commit.

## Current milestone

M2 — Platform and offline skeleton, split into three parallel worktrees/sessions:

- `docs/tasks/M2A-device-link.md` (device/E0 and scrcpy probe; exclusive phone access)
- `docs/tasks/M2B-offline-core.md` (pure Python contracts, parser, safety state machine)
- `docs/tasks/M2C-voice-poc.md` (PC-only local ASR/TTS benchmark; no phone)

M1 is closed. No live training or game control is authorized by these cards.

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

- PyYAML 6.0.5 in ignored `.venv`: all 5 `knowledge/*.yaml` files parse successfully.
- Schema check: 26 technique cards have all required fields, unique IDs, valid evidence levels, valid source references and empty `verified_for_version`.
- Cross-check: all 31 registered source IDs resolve; all local Markdown links in research docs resolve; 18 mechanism rules, 4 mode candidates, 23 command intents.
- `git diff --check`: passed (only Git LF→CRLF warning).
- Runtime restrictions: no game launch, no training, no injection, no device input, no historical-session-directory modification; no APK, model, raw capture, log, credential or `ops/local/` staged.

## Blockers and open research questions

- No blocker for M1 sign-off.
- Before live work or M3 training: E0 must identify 19.6.0 menu labels/rules and resolve “巨星大逃杀” vs “巨行星逃杀”.
- Still unknown: inner/outer spit attribution and mode scope; exact merge cooldown curve; current-mode 16-cell exceptions; full step/timing sources for hook/outer wrap/bow-and-arrow; exact boundary of “全喂我” under last-ball protection.
- Official announced dynamic team priority in 夺宝大逃杀 is a planned/mode-specific mechanism, not yet verified for 19.6.0 or other modes.

## Next step

Workers execute M2A/M2B/M2C in their own worktrees; lead reviews each branch, runs checks, merges non-overlapping paths, updates main `STATE.md`, and pushes. M3 training is not authorized until E0 facts and device/core/voice gates pass.
