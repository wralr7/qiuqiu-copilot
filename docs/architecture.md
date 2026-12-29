# Architecture

## Product topology

```text
human player + human-controlled game client
                    │  voice commands / callouts
                    ▼
        QiuQiu Copilot (this project)
  ┌──────────────────────────────────────────────┐
  │ microphone → VAD → local ASR → intent parser │
  │                                              │
  │ game frames → perception → WorldSnapshot     │
  │                │                             │
  │                ▼                             │
  │      command arbiter + skill state machine   │
  │                │                             │
  │                ▼                             │
  │       input backend (scrcpy/ADB first)       │
  │                │                             │
  │ event triggers → callout/praise policy → TTS │
  └──────────────────────────────────────────────┘
                    │
                    ▼
AI-controlled game client / account (same team)
```

Human and AI are separate actors on separate clients. The first voice setup is local bench mode: the human is near the PC microphone and hears TTS from its output. Remote in-game voice needs virtual audio routing or a separate voice channel later.

## Hot path / slow path

- **Hot path (local, deterministic):** capture, detection/tracking, world snapshot, command arbitration, skill macros, input release, cached TTS playback.
- **Slow path (offline or asynchronous):** LLM research/coding, replay review, parameter proposals, phrase-bank generation, documentation. A slow-path response can never directly press an input.

## Planned modules

```text
src/qiuqiu/
  device/     device link, frames, normalized coordinates, multi-touch input, watchdog
  vision/     game state, own/teammate/enemy/spike/UI detection, tracking, calibration
  world/      WorldSnapshot, entity identity and confidence/age, geometry, mode state
  skills/     TechniqueSpec, preconditions, phases, verification, abort paths
  speech/     VAD, ASR, pinyin/alias normalization, intents, TTS cache, callout policy
  runtime/    scheduler, arbiter, logging, replay, safe mode, CLI
configs/      device and button calibration, versioned profiles
knowledge/    mechanisms, techniques, commands, account profiles
tests/        unit, simulation, golden trajectories, sanitized screen fixtures
tools/        calibration, capture sanitization, dataset/replay/latency diagnostics
```

## Core contracts

### WorldSnapshot

- timestamp and age
- game/view state (menu, lobby, alive, dead, spectator, unknown)
- own cells, teammate cells, enemy cells, spikes, edible targets
- per-entity confidence, owner identity when reliable, UID only from a verified provider
- mode and active `GameProfile`
- stale flag; consumers must reject stale snapshots

### CommandEnvelope

```text
id, created_at, raw_text, normalized_text, intent, target,
confidence, priority, deadline_ms, interruptible, source
```

`stop/cancel` has the highest priority and cannot be blocked by a running macro.

### TechniqueSpec

```text
id, aliases, modes, roles, evidence, verified_versions,
preconditions, phases, timings, success_predicate, abort_conditions
```

States: `IDLE → PRECHECK → ALIGN → EXECUTE → VERIFY → DONE | ABORT`.

### InputBackend

`move_vector`, `split`, `spit_pulse`, `spit_hold`, `tap`, `stop_all`.

Every backend must release all synthetic pointers and zero movement on stop/error/exit.

## State providers

1. **VisualStateProvider (baseline):** screen capture + detector/tracker. Works without root. Performance is measured on a held-out recorded set and live observation mode.
2. **InternalStateProvider (optional):** re-verified memory/root/LSPosed/Frida data for UID grouping, exact cell state and mass changes. Gated by a `GameProfile` with game version and validation checks; unavailable state falls back to vision or safe stop.

Historical addresses and formulas from the reuse sessions are starting points, never trusted constants.

## Account profile and roles

`AccountProfile` carries at least:

```text
name, entity_uid (if known), season_no, inner_spit (verified/unknown),
preferred_role, verified_for_version
```

`RolePolicy` supports `support`, `commander`, and `solo_assist`. Roles are behavioral contracts, not assumed official game classes. Role switching requires an explicit command or agreed mode and is logged.

## Failure handling

- Unknown menu/mode, popup, disconnect, dead/spectator, or low-confidence world → `SAFE_STOP`.
- Target invisible/dead/too far, or own mass not changing as expected → abort macro and speak a short explanation.
- Stale frame, device disconnect, model crash → release all pointers, zero motion, log last good snapshot.
- Voice ambiguity → ask a short clarification; never choose randomly.
- Repeated TTS/callout → cooldown and deduplication; human cancel clears queue.
- Resolution/UI/game update → calibration/profile hash mismatch fails closed.

