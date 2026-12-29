# Provenance

This file records code, formulas, tests and designs adapted from earlier user-authorized work. Update it in the same commit whenever a new source is reused.

| Date | New location | Source | What was reused | License/status |
|---|---|---|---|---|
| 2026-12-30 | docs/research/reuse-register.md and knowledge templates | session `f85aa594-8c87-4c2b-8106-8a294e794f45`, workspace `D:\dvelop\锁球功能开发` | Design findings, formulas, state-machine requirements and known limitations recorded as research input | User's prior work; no third-party binary copied |
| 2026-12-30 | docs/research/reuse-register.md | session `dc70bb96-3ba5-4029-bd39-fd8c704d7e63`, workspace `D:\dvelop\pojia` | Interaction lessons and configuration field semantics only | Patched third-party code not copied |
| 2026-12-30 | src/qiuqiu/device/scrcpy*.py | Official Genymobile scrcpy v3.3.4 protocol sources (ControlMessageReader/Controller/Streamer) | Wire-format reference only; clean Python implementation written for this project | scrcpy is Apache-2.0; no upstream source copied |
| 2026-12-30 | tools/voice_bench, src/qiuqiu/speech/asr_engine.py | sherpa-onnx SenseVoiceSmall int8 model (downloaded only to ignored artifacts) | Local inference probe | Model not redistributed; model/FunASR license review required before packaging |

## Rules

- Copy only code with clear provenance and permission. Keep required notices.
- Do not import third-party injector libraries, authorization bypasses, remote-variable dumps or patched APKs.
- Scrub personal UIDs, nicknames, device serials, account names, tokens and raw captures before committing fixtures or documentation.
