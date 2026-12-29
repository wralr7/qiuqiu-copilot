from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from qiuqiu.skills.safety import AbortReason, SafetyConfig, StopLatch
from qiuqiu.skills.spec import TechniquePhase, TechniqueSpec
from qiuqiu.skills.state_machine import (
    MacroPlan,
    MacroState,
    MacroStateMachine,
    PhaseOutcome,
)
from qiuqiu.world.geometry import NormalizedPoint, Vec2
from qiuqiu.world.models import GameProfileRef, GameUiState, WorldSnapshot

CONFIG = SafetyConfig(max_snapshot_age_ms=250, min_confidence=0.8, timeout_ms=500)


class FakeClock:
    def __init__(self, now_ms: int = 1000) -> None:
        self.now_ms = now_ms

    def __call__(self) -> int:
        return self.now_ms

    def advance(self, delta_ms: int) -> None:
        self.now_ms += delta_ms


class FakeBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.stop_all_calls = 0
        self.raise_on_stop = False

    def move_vector(self, vector: Vec2) -> None:
        self.calls.append(("move_vector", (vector.x, vector.y)))

    def split(self) -> None:
        self.calls.append(("split",))

    def spit_pulse(self) -> None:
        self.calls.append(("spit_pulse",))

    def spit_hold(self, duration_ms: int) -> None:
        self.calls.append(("spit_hold", duration_ms))

    def tap(self, point: NormalizedPoint) -> None:
        self.calls.append(("tap", (point.x, point.y)))

    def stop_all(self) -> None:
        self.stop_all_calls += 1
        if self.raise_on_stop:
            raise RuntimeError("fixture stop_all failure")
        self.calls.append(("stop_all",))


def fixture_spec(**overrides: object) -> TechniqueSpec:
    data: dict[str, object] = {
        "id": "fixture_technique",
        "name": "fixture technique",
        "aliases": ["夹具"],
        "evidence_level": "tested",
        "verified_for_version": ["19.6.0"],
        "modes": ["fixture_mode"],
        "preconditions": ["fixture precondition"],
        "phases": [TechniquePhase(step="fixture step", detail="fixture detail")],
        "timings": {"stage_ms": 100},
        "success": ["fixture success"],
        "failures": ["fixture failure"],
        "sources": ["TEST-FIXTURE"],
        "open_questions": [],
    }
    data.update(overrides)
    return TechniqueSpec(**data)  # type: ignore[arg-type]


def fixture_profile(**overrides: object) -> GameProfileRef:
    data: dict[str, object] = {
        "profile_id": "fixture_profile",
        "game_version": "19.6.0",
        "mode": "fixture_mode",
        "validated": True,
    }
    data.update(overrides)
    return GameProfileRef(**data)  # type: ignore[arg-type]


def fixture_snapshot(now_ms: int = 1000, **overrides: object) -> WorldSnapshot:
    data: dict[str, object] = {
        "timestamp_ms": now_ms,
        "ui_state": GameUiState.ALIVE,
        "mode": "fixture_mode",
        "game_profile": fixture_profile(),
        "confidence": 0.95,
    }
    data.update(overrides)
    return WorldSnapshot(**data)  # type: ignore[arg-type]


class HookLog:
    """Deterministic test-double hooks. Nothing here encodes a real game technique."""

    def __init__(self, backend: FakeBackend) -> None:
        self.backend = backend
        self.counts = {"align": 0, "execute": 0, "verify": 0}
        self.order: list[str] = []

    def align(self, ctx: Any) -> PhaseOutcome | None:
        self.counts["align"] += 1
        self.order.append("align")
        ctx.backend.move_vector(Vec2(x=0.5, y=0.0))
        return None

    def execute(self, ctx: Any) -> PhaseOutcome | None:
        self.counts["execute"] += 1
        self.order.append("execute")
        ctx.backend.split()
        ctx.backend.spit_pulse()
        return PhaseOutcome(ok=True)

    def verify(self, ctx: Any) -> PhaseOutcome | None:
        self.counts["verify"] += 1
        self.order.append("verify")
        ctx.backend.tap(NormalizedPoint(x=0.5, y=0.5))
        return PhaseOutcome(ok=True)


class FailingExecuteHooks(HookLog):
    def execute(self, ctx: Any) -> PhaseOutcome | None:
        self.counts["execute"] += 1
        self.order.append("execute")
        ctx.backend.split()
        raise RuntimeError("fixture boom")


class PhaseFailHooks(HookLog):
    def __init__(self, backend: FakeBackend, fail_phase: str) -> None:
        super().__init__(backend)
        self.fail_phase = fail_phase

    def _maybe_fail(self, phase: str, result: PhaseOutcome | None) -> PhaseOutcome | None:
        if self.fail_phase == phase:
            return PhaseOutcome(ok=False, detail=f"{phase} failed")
        return result

    def align(self, ctx: Any) -> PhaseOutcome | None:
        return self._maybe_fail("align", super().align(ctx))

    def execute(self, ctx: Any) -> PhaseOutcome | None:
        return self._maybe_fail("execute", super().execute(ctx))

    def verify(self, ctx: Any) -> PhaseOutcome | None:
        return self._maybe_fail("verify", super().verify(ctx))


class ReentrantStopHooks(HookLog):
    def __init__(self, backend: FakeBackend, holder: dict[str, MacroStateMachine]) -> None:
        super().__init__(backend)
        self.holder = holder

    def execute(self, ctx: Any) -> PhaseOutcome | None:
        self.counts["execute"] += 1
        self.order.append("execute")
        ctx.backend.split()
        self.holder["machine"].stop(AbortReason.CANCELLED)
        return None


@dataclass
class Harness:
    machine: MacroStateMachine
    clock: FakeClock
    backend: FakeBackend
    hooks: HookLog
    snapshot_box: dict[str, WorldSnapshot | None]


def make_harness(
    *,
    spec: TechniqueSpec | None = None,
    config: SafetyConfig | None = None,
    snapshot: WorldSnapshot | None = None,
    snapshot_provider: Callable[[], WorldSnapshot | None] | None = None,
    now_ms: int = 1000,
    hooks_factory: Callable[[FakeBackend], HookLog] | None = None,
) -> Harness:
    clock = FakeClock(now_ms)
    backend = FakeBackend()
    hooks = hooks_factory(backend) if hooks_factory is not None else HookLog(backend)
    initial = snapshot if snapshot is not None else fixture_snapshot(now_ms)
    box: dict[str, WorldSnapshot | None] = {"value": initial}
    provider = snapshot_provider if snapshot_provider is not None else (lambda: box["value"])
    plan = MacroPlan(align=hooks.align, execute=hooks.execute, verify=hooks.verify)
    machine = MacroStateMachine(
        spec=spec or fixture_spec(),
        plan=plan,
        backend=backend,
        snapshot_provider=provider,
        clock=clock,
        config=config or CONFIG,
    )
    return Harness(machine, clock, backend, hooks, box)


def test_happy_path_order_completion_and_no_repeat() -> None:
    h = make_harness()
    assert h.machine.state is MacroState.IDLE
    assert h.machine.run() is MacroState.DONE
    assert h.machine.history == (
        MacroState.IDLE,
        MacroState.PRECHECK,
        MacroState.ALIGN,
        MacroState.EXECUTE,
        MacroState.VERIFY,
        MacroState.DONE,
    )
    assert h.hooks.order == ["align", "execute", "verify"]
    assert h.hooks.counts == {"align": 1, "execute": 1, "verify": 1}
    assert h.backend.calls == [
        ("move_vector", (0.5, 0.0)),
        ("split",),
        ("spit_pulse",),
        ("tap", (0.5, 0.5)),
        ("stop_all",),
    ]
    assert h.backend.stop_all_calls == 1
    assert h.machine.abort_reason is None

    calls_before = list(h.backend.calls)
    history_before = h.machine.history
    assert h.machine.run() is MacroState.DONE
    assert h.machine.step() is MacroState.DONE
    assert h.hooks.order == ["align", "execute", "verify"]
    assert h.backend.calls == calls_before
    assert h.machine.history == history_before
    assert h.machine.stop() is False
    assert h.backend.stop_all_calls == 1


@pytest.mark.parametrize(
    "overrides",
    [
        {"verified_for_version": []},
        {"verified_for_version": ["19.0.0"]},
        {"modes": ["other_mode"]},
        {"evidence_level": "community"},
    ],
)
def test_unverified_technique_aborts_at_precheck(overrides: dict[str, object]) -> None:
    h = make_harness(spec=fixture_spec(**overrides))
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.TECHNIQUE_NOT_EXECUTABLE
    assert h.machine.history == (
        MacroState.IDLE,
        MacroState.PRECHECK,
        MacroState.ABORT,
    )
    assert h.hooks.order == []
    assert h.backend.calls == [("stop_all",)]
    assert h.backend.stop_all_calls == 1


def test_stale_snapshot_rejected_at_precheck_and_boundary_allowed() -> None:
    stale = make_harness(snapshot=fixture_snapshot(now_ms=1000), now_ms=1260)
    assert stale.machine.run() is MacroState.ABORT
    assert stale.machine.abort_reason is AbortReason.STALE_SNAPSHOT
    assert stale.hooks.order == []
    assert stale.backend.stop_all_calls == 1

    boundary = make_harness(snapshot=fixture_snapshot(now_ms=1000), now_ms=1250)
    assert boundary.machine.run() is MacroState.DONE


def test_future_and_marked_stale_snapshots_rejected() -> None:
    future = make_harness(snapshot=fixture_snapshot(now_ms=1001), now_ms=1000)
    assert future.machine.run() is MacroState.ABORT
    assert future.machine.abort_reason is AbortReason.STALE_SNAPSHOT
    assert future.backend.stop_all_calls == 1

    marked = make_harness(snapshot=fixture_snapshot(now_ms=1000, stale=True), now_ms=1000)
    assert marked.machine.run() is MacroState.ABORT
    assert marked.machine.abort_reason is AbortReason.STALE_SNAPSHOT
    assert marked.backend.stop_all_calls == 1


def test_low_confidence_rejected() -> None:
    h = make_harness(snapshot=fixture_snapshot(now_ms=1000, confidence=0.5))
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.LOW_CONFIDENCE
    assert h.hooks.order == []
    assert h.backend.stop_all_calls == 1


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"ui_state": GameUiState.UNKNOWN}, AbortReason.INVALID_UI_STATE),
        ({"ui_state": GameUiState.DEAD}, AbortReason.INVALID_UI_STATE),
        ({"ui_state": GameUiState.SPECTATOR}, AbortReason.INVALID_UI_STATE),
        ({"ui_state": GameUiState.MENU}, AbortReason.INVALID_UI_STATE),
        ({"ui_state": GameUiState.LOBBY}, AbortReason.INVALID_UI_STATE),
        ({"game_profile": None}, AbortReason.PROFILE_MISSING),
        ({"game_profile": fixture_profile(validated=False)}, AbortReason.PROFILE_UNVERIFIED),
    ],
)
def test_ui_state_and_profile_gates(overrides: dict[str, object], reason: AbortReason) -> None:
    h = make_harness(snapshot=fixture_snapshot(now_ms=1000, **overrides))
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is reason
    assert h.hooks.order == []
    assert h.backend.stop_all_calls == 1


def test_missing_snapshot_aborts_and_releases() -> None:
    h = make_harness(snapshot_provider=lambda: None)
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.SNAPSHOT_MISSING
    assert h.hooks.order == []
    assert h.backend.stop_all_calls == 1


def test_stop_before_start_is_idempotent_and_blocks_inputs() -> None:
    h = make_harness()
    assert h.machine.stop() is True
    assert h.machine.state is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.CANCELLED
    assert h.backend.stop_all_calls == 1
    assert h.backend.calls == [("stop_all",)]

    assert h.machine.stop() is False
    assert h.machine.stop(AbortReason.TIMEOUT) is False
    assert h.machine.abort_reason is AbortReason.CANCELLED
    assert h.machine.run() is MacroState.ABORT
    assert h.hooks.order == []
    assert h.backend.calls == [("stop_all",)]
    assert h.backend.stop_all_calls == 1


def test_stop_mid_macro_preempts_and_is_idempotent() -> None:
    h = make_harness()
    assert h.machine.step() is MacroState.PRECHECK
    assert h.machine.step() is MacroState.ALIGN
    assert h.hooks.order == ["align"]
    calls_before = list(h.backend.calls)

    assert h.machine.stop() is True
    assert h.machine.state is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.CANCELLED
    assert h.machine.stop() is False
    assert h.backend.stop_all_calls == 1
    assert h.machine.run() is MacroState.ABORT
    assert h.hooks.order == ["align"]
    assert h.hooks.counts == {"align": 1, "execute": 0, "verify": 0}
    assert h.backend.calls == calls_before + [("stop_all",)]


def test_reentrant_stop_inside_hook_prevents_next_phase() -> None:
    holder: dict[str, MacroStateMachine] = {}

    def build(backend: FakeBackend) -> HookLog:
        return ReentrantStopHooks(backend, holder)

    h = make_harness(hooks_factory=build)
    holder["machine"] = h.machine
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.CANCELLED
    assert h.hooks.order == ["align", "execute"]
    assert h.hooks.counts == {"align": 1, "execute": 1, "verify": 0}
    assert h.backend.stop_all_calls == 1
    assert h.backend.calls == [
        ("move_vector", (0.5, 0.0)),
        ("split",),
        ("stop_all",),
    ]


def test_timeout_aborts_mid_macro_and_releases_once() -> None:
    clock = FakeClock(1000)
    backend = FakeBackend()
    hooks = HookLog(backend)
    machine = MacroStateMachine(
        spec=fixture_spec(),
        plan=MacroPlan(align=hooks.align, execute=hooks.execute, verify=hooks.verify),
        backend=backend,
        snapshot_provider=lambda: fixture_snapshot(now_ms=clock.now_ms),
        clock=clock,
        config=CONFIG,
    )
    assert machine.step() is MacroState.PRECHECK
    assert machine.step() is MacroState.ALIGN
    clock.advance(500)
    assert machine.step() is MacroState.EXECUTE
    assert hooks.counts["execute"] == 1

    clock.advance(1)
    assert machine.step() is MacroState.ABORT
    assert machine.abort_reason is AbortReason.TIMEOUT
    assert "elapsed_ms=501" in machine.abort_detail
    assert hooks.counts["verify"] == 0
    assert backend.stop_all_calls == 1


def test_snapshot_becoming_stale_mid_macro_aborts() -> None:
    h = make_harness(snapshot=fixture_snapshot(now_ms=1000))
    assert h.machine.step() is MacroState.PRECHECK
    assert h.machine.step() is MacroState.ALIGN
    h.clock.advance(251)
    assert h.machine.step() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.STALE_SNAPSHOT
    assert h.hooks.order == ["align"]
    assert h.backend.stop_all_calls == 1


def test_low_confidence_mid_macro_aborts() -> None:
    h = make_harness(snapshot=fixture_snapshot(now_ms=1000))
    assert h.machine.step() is MacroState.PRECHECK
    assert h.machine.step() is MacroState.ALIGN
    h.snapshot_box["value"] = fixture_snapshot(now_ms=1000, confidence=0.1)
    assert h.machine.step() is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.LOW_CONFIDENCE
    assert h.hooks.order == ["align"]
    assert h.backend.stop_all_calls == 1


def test_hook_exception_releases_once_and_never_retries() -> None:
    h = make_harness(hooks_factory=FailingExecuteHooks)
    with pytest.raises(RuntimeError, match="fixture boom"):
        h.machine.run()
    assert h.machine.state is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.EXCEPTION
    assert "RuntimeError: fixture boom" in h.machine.abort_detail
    assert h.hooks.counts == {"align": 1, "execute": 1, "verify": 0}
    assert h.backend.stop_all_calls == 1
    calls_before = list(h.backend.calls)
    history_before = h.machine.history

    assert h.machine.run() is MacroState.ABORT
    assert h.machine.step() is MacroState.ABORT
    assert h.hooks.counts == {"align": 1, "execute": 1, "verify": 0}
    assert h.backend.calls == calls_before
    assert h.machine.history == history_before
    assert h.backend.stop_all_calls == 1


@pytest.mark.parametrize(
    ("fail_phase", "reason", "expected_order"),
    [
        ("align", AbortReason.ALIGNMENT_FAILED, []),
        ("execute", AbortReason.EXECUTION_FAILED, ["align"]),
        ("verify", AbortReason.VERIFICATION_FAILED, ["align", "execute"]),
    ],
)
def test_failed_phase_outcome_aborts_without_retry(
    fail_phase: str, reason: AbortReason, expected_order: list[str]
) -> None:
    def build(backend: FakeBackend) -> HookLog:
        return PhaseFailHooks(backend, fail_phase)

    h = make_harness(hooks_factory=build)
    assert h.machine.run() is MacroState.ABORT
    assert h.machine.abort_reason is reason
    assert f"{fail_phase} failed" in h.machine.abort_detail
    assert h.hooks.order == expected_order + [fail_phase]
    assert h.backend.stop_all_calls == 1
    counts_before = dict(h.hooks.counts)
    calls_before = list(h.backend.calls)

    assert h.machine.run() is MacroState.ABORT
    assert h.hooks.counts == counts_before
    assert h.backend.calls == calls_before
    assert h.backend.stop_all_calls == 1


def test_step_budget_exhaustion_aborts_safely() -> None:
    h = make_harness()
    assert h.machine.run(max_steps=1) is MacroState.ABORT
    assert h.machine.abort_reason is AbortReason.STEP_BUDGET_EXCEEDED
    assert h.machine.state is MacroState.ABORT
    assert h.hooks.order == []
    assert h.backend.stop_all_calls == 1


def test_stop_latch_is_idempotent_and_retries_only_failed_release() -> None:
    backend = FakeBackend()
    latch = StopLatch(backend)
    assert latch.trigger() is True
    assert latch.trigger() is False
    assert latch.trigger() is False
    assert backend.stop_all_calls == 1
    assert latch.latched and latch.released

    failing_backend = FakeBackend()
    failing_backend.raise_on_stop = True
    failing_latch = StopLatch(failing_backend)
    with pytest.raises(RuntimeError, match="stop_all failure"):
        failing_latch.trigger()
    assert failing_latch.latched and not failing_latch.released
    assert failing_latch.last_error is not None
    failing_backend.raise_on_stop = False
    assert failing_latch.trigger() is True
    assert failing_backend.stop_all_calls == 2
    assert failing_latch.released
    assert failing_latch.trigger() is False
    assert failing_backend.stop_all_calls == 2
