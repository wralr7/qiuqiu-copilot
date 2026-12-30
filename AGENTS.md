# QiuQiu Copilot Agent Rules

## Mission and gate order

Build an AI teammate that plays its own 《球球大作战》 account alongside a real player. Follow the user's mandatory order:

1. **Research first** (M1): sources, mechanics, terminology, roles, mode rules and validation plans.
2. **Training-camp basics** (M3): movement, stop, split, spit, center spit, four-part/ eight-part center merge, triangle side merge, rotation merge.
3. **Team basics and advanced techniques** (M4-M5): feed/merge commands, support/commander roles, then four-quarter hook, outer wrap, bow-and-arrow and other researched moves.
4. **Live 巨行星逃杀/真实对局** (M6): observe → advise → assist → full cooperation. On 2026-12-30 the user explicitly authorized entering real matches on the test alt account and allowed rank progression through real play; still keep stop-all/release safety and never blind-fire unverified split/spit/feed actions.
   - User also directed testing on the **physical phone** (test alt logged in) for ordinary 巨逃 **经典模式** (百人 has time limits and is not the current target), and explicitly authorized reversibly turning off interfering modules/apps on that phone. Keep personal username/UID/device serial out of tracked files.
   - User supplied a test account whose training-camp functions are all unlocked (credentials only in private conversation; never write credentials into repository, logs, reports, or screenshots); rank-grind via real matches is not required for training-camp unlocks.
   - For every failed input/operation, record and analyze quantitative causes: joystick angle/drag distance/joystick size or radius, plus relevant game settings (joystick region/size/sensitivity/response speed/anti-mistouch, split trigger/damping, merge animation, frame rate, virtual cursor, custom keys). Record actual settings, change one variable at a time for controlled retests, and restore any changed settings afterward; never report only a bare failure.
   - **Training-camp mastery before live play (user direction 2026-12-30):** pause real-match input; first tune settings and learn correct fixed-joystick base movement, spit, split, stop and all training-camp tutorials on the unlocked test account. Only after training-camp passes proceed to two-AI teaming (provided account + phone account) and self-created team rooms for AI-AI cooperation.
   - **Direct internal control preferred (user direction 2026-12-30):** stop treating vision/touch as the primary controller. Prefer game-internal joystick/state fields or direct function hooks/calls; vision/screenshots are only validation and safety gates. Use GitHub/local open-source research as reference only; do not copy unlicensed code/binaries into this repository.
   - **Retry inside the tutorial (user direction 2026-12-30):** when a training-camp attempt fails, automatically tap `再玩一次`/restart the current tutorial and keep retrying; do not quit the game or leave the tutorial after one failure.

Never start game control training while the current task card is still a research task. Research may propose experiments; it must not silently turn them into live actions.

## Required reading each turn

Read only what the current task needs:

- `STATE.md`
- the active card in `docs/tasks/`
- the relevant `knowledge/*.yaml` cards and at most the referenced research sections

Do not re-read the full conversation or all research documents unless a conflict requires it.

## Evidence and terminology

- Every mechanic or technique claim carries `evidence_level` (`official`, `community`, `historical`, `tested`, `hypothesis`) and `verified_for_version`.
- UID and season are separate: `entity_uid` identifies a player and groups their split cells; `season_no`/hidden season/`inner_spit` describe account season behavior. Never infer season or spit type from the numeric UID.
- Keep conflicting community claims as conflicts. Only one source plus one controlled experiment, or two independent sources, can promote a card to verified.
- Record concrete steps, preconditions, phases, timings and failure shapes. If a source lacks a detail, write `unknown` and a test method; do not invent it.
- Mode names are ambiguous: distinguish 巨行星模式, 团战巨行星 and 巨星/巨行星大逃杀. Use the label and rules observed in the installed 19.6.0 client.

## Reuse policy

- Read `docs/research/reuse-register.md` before duplicating prior work. Reuse original algorithms, tests, formulas and proven interaction lessons from the user's `锁球功能开发` and `pojia` sessions.
- Do not copy patched third-party binaries, `libmodmenu`, TianShu/aaa archives, remote-variable dumps, bypass patches or unlicensed code into this repository.
- Research clones under ignored `ops/local/research/` are read-only reference material; their exact patterns/offsets may be cited after independent verification, but no third-party source or binary is committed without a clear compatible license.
- Historical offsets and tests were measured on older builds (for example 19.3.3). Treat every internal address, profile constant and coordinate as version-bound until verified on 19.6.0 in the current environment.
- Record any copied or adapted source file in `docs/provenance.md`.

## Runtime invariants

- Real-time control and voice hot paths never call an LLM. The LLM may help research, write code, generate offline phrase banks and review captures.
- AI controls its own account/client. Do not design a feature that assumes one game character is independently controlled by both a human and the AI.
- Every actuator has bounded output, preconditions and `stop_all`; stale frames, unknown UI, target loss, low confidence, device errors, cancellation and exceptions must release all touches and zero the input.
- Human `停 / 取消 / 别动` has highest priority and must interrupt both actions and TTS.
- Prefer external scrcpy/ADB screen + input as the universal baseline. Internal state providers (root/LSPosed/Frida) are optional accelerators behind a versioned `GameProfile` and must fail closed.
- Never blind-fire split/spit/feed. Confirm the target, relative geometry and visible/telemetry state change.

## Git and milestone delivery

- The user explicitly authorized Git commits and GitHub publication for this project. Work on `main`; do not force-push or rewrite published history.
- Commit only a coherent, passing milestone or a clearly labelled checkpoint. Before each commit run the checks listed in the active task card.
- Never commit APKs, model weights, raw captures, audio, logs, `.env`, credentials, personal UIDs/nicknames, or `ops/local/`.
- Update `STATE.md` before stopping: milestone, summary, test results, blockers, next step, local commit SHA.
- GitHub push/tag is done by the monitor session after review unless the monitor explicitly delegates a push.

## Session handoff and token discipline

- Local session metadata lives in `ops/local/monitor.json` (ignored by Git). The monitor session ID is `lead_session_id`; this project session ID is `project_session_id`.
- When the current task is complete, blocked, or a material risk is found, update `STATE.md`, commit locally, then send one concise message (≤8 lines) to `lead_session_id` using `session_send_message`. Then end the turn; do not loop or auto-continue.
- Do not message the monitor for every small edit. Do not message yourself. Do not expect an immediate reply; the monitor reads files and tests before steering.
- Use one milestone at a time. Prefer targeted searches, test output, and short summaries. Do not spawn subagents by default. Do not burn tokens re-summarizing unchanged documents.

## Parallel worker protocol

The lead session may assign several workstreams at once. Parallel workers must follow these rules:

- Work only in the git worktree and branch named in your task card; never edit `D:\QiuQiuCopilot` main working tree from another worktree.
- Own only the paths listed in your card. Do not edit shared files (`AGENTS.md`, `README.md`, `STATE.md`, `pyproject.toml`, shared package `__init__.py`) unless the card explicitly grants it. Write a concise `docs/workstreams/<workstream>.md` instead.
- Write your local status/report to `ops/local/worker-report.md` (gitignored) and keep it current. Commit only your scoped changes on your branch; do not merge, rebase, push, or modify `main`.
- Send the lead one concise message when done or blocked. Do not message other workers. The lead reviews, integrates and resolves shared-file changes.
- A workstream touching the physical phone must declare exclusive ownership; workers not assigned device access must not run ADB commands against the phone or change game state.

## Environment notes

- Workspace: `D:\QiuQiuCopilot`.
- Python 3.12 is the intended runtime for later implementation (the system Python 3.14 may lack ML/audio wheels); M1 research only needs standard tooling and optionally PyYAML.
- Current installed game on the USB device: `com.ztgame.bob` 19.6.0, arm64, 1220×2712. Root/module availability must be rechecked before using internal-state code.
- Open-source repo target: `wralr7/qiuqiu-copilot` (MIT).
