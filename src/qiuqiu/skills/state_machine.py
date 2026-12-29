"""Generic, fail-closed macro state machine.

States: ``IDLE -> PRECHECK -> ALIGN -> EXECUTE -> VERIFY -> DONE | ABORT``.

The machine owns no game-specific steps. Callers supply phase hooks through
``MacroPlan``; every hook runs only after freshness, confidence, UI state,
profile and technique-verification gates pass. Any cancel, timeout, stale
snapshot, low confidence, failed gate, failure outcome or exception aborts the
macro, calls ``InputBackend.stop_all()`` (idempotently) and never retries a
dangerous action.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum

from qiuqiu.skills.safety import (
    AbortReason,
    InputBackend,
    SafetyConfig,
    StopLatch,
    check_snapshot,
)
from qiuqiu.skills.spec import TechniqueSpec
from qiuqiu.world.models import WorldSnapshot

__all__ = [
    "TERMINAL_STATES",
    "MacroContext",
    "MacroPlan",
    "MacroState",
    "MacroStateMachine",
    "PhaseHook",
    "PhaseOutcome",
]


class MacroState(str, Enum):
    IDLE = "IDLE"
    PRECHECK = "PRECHECK"
    ALIGN = "ALIGN"
    EXECUTE = "EXECUTE"
    VERIFY = "VERIFY"
    DONE = "DONE"
    ABORT = "ABORT"


TERMINAL_STATES: frozenset[MacroState] = frozenset({MacroState.DONE, MacroState.ABORT})


@dataclass(frozen=True)
class PhaseOutcome:
    ok: bool = True
    detail: str = ""


@dataclass(frozen=True)
class MacroContext:
    spec: TechniqueSpec
    backend: InputBackend
    snapshot: WorldSnapshot
    now_ms: int
    state: MacroState
    started_at_ms: int
    deadline_at_ms: int


PhaseHook = Callable[[MacroContext], PhaseOutcome | None]


@dataclass(frozen=True)
class MacroPlan:
    align: PhaseHook
    execute: PhaseHook
    verify: PhaseHook


class MacroStateMachine:
    """Injected clock/snapshot/backend macro runner for one technique spec."""

    def __init__(
        self,
        *,
        spec: TechniqueSpec,
        plan: MacroPlan,
        backend: InputBackend,
        snapshot_provider: Callable[[], WorldSnapshot | None],
        clock: Callable[[], int],
        config: SafetyConfig,
    ) -> None:
        self._spec = spec
        self._plan = plan
        self._backend = backend
        self._snapshot_provider = snapshot_provider
        self._clock = clock
        self._config = config

        self._state = MacroState.IDLE
        self._history: list[MacroState] = [MacroState.IDLE]
        self._abort_reason: AbortReason | None = None
        self._abort_detail = ""
        self._stop_error: BaseException | None = None
        self._started_at_ms: int | None = None
        self._snapshot: WorldSnapshot | None = None
        self._latch = StopLatch(backend)

    @property
    def spec(self) -> TechniqueSpec:
        return self._spec

    @property
    def config(self) -> SafetyConfig:
        return self._config

    @property
    def state(self) -> MacroState:
        return self._state

    @property
    def history(self) -> tuple[MacroState, ...]:
        return tuple(self._history)

    @property
    def abort_reason(self) -> AbortReason | None:
        return self._abort_reason

    @property
    def abort_detail(self) -> str:
        return self._abort_detail

    @property
    def stop_error(self) -> BaseException | None:
        return self._stop_error

    @property
    def stop_calls(self) -> int:
        return self._latch.stop_calls

    @property
    def started_at_ms(self) -> int | None:
        return self._started_at_ms

    @property
    def deadline_at_ms(self) -> int | None:
        if self._started_at_ms is None:
            return None
        return self._started_at_ms + self._config.timeout_ms

    @property
    def snapshot(self) -> WorldSnapshot | None:
        return self._snapshot

    def _transition(self, state: MacroState) -> None:
        self._state = state
        self._history.append(state)

    def _read_clock(self) -> int:
        now = self._clock()
        if isinstance(now, bool) or not isinstance(now, int):
            raise TypeError("clock must return integer milliseconds")
        return now

    def _abort(self, reason: AbortReason, detail: str = "") -> MacroState:
        if self._state not in TERMINAL_STATES:
            self._abort_reason = reason
            self._abort_detail = detail
            self._transition(MacroState.ABORT)
        try:
            self._latch.trigger()
        except BaseException as exc:
            self._stop_error = exc
            raise
        return self._state

    def stop(self, reason: AbortReason = AbortReason.CANCELLED, detail: str = "") -> bool:
        """Abort immediately and release all inputs. Repeated calls are no-ops."""
        was_active = self._state not in TERMINAL_STATES
        if was_active:
            self._abort_reason = reason
            self._abort_detail = detail
            self._transition(MacroState.ABORT)
        try:
            self._latch.trigger()
        except BaseException as exc:
            self._stop_error = exc
            raise
        return was_active

    def _evaluate_preconditions(self, now_ms: int) -> AbortReason | None:
        snapshot = self._snapshot_provider()
        if snapshot is not None and not isinstance(snapshot, WorldSnapshot):
            raise TypeError("snapshot_provider must return WorldSnapshot or None")
        self._snapshot = snapshot
        reason = check_snapshot(snapshot, now_ms, self._config)
        if reason is not None:
            return reason
        assert snapshot is not None
        profile = snapshot.game_profile
        assert profile is not None
        if not self._spec.is_executable_for(profile.game_version, profile.mode):
            return AbortReason.TECHNIQUE_NOT_EXECUTABLE
        return None

    def _run_hook(
        self,
        *,
        now_ms: int,
        next_state: MacroState,
        hook: PhaseHook,
        failure_reason: AbortReason,
    ) -> MacroState:
        if self._snapshot is None or self._started_at_ms is None:
            return self._abort(AbortReason.EXCEPTION, "internal state missing before hook")
        context = MacroContext(
            spec=self._spec,
            backend=self._backend,
            snapshot=self._snapshot,
            now_ms=now_ms,
            state=self._state,
            started_at_ms=self._started_at_ms,
            deadline_at_ms=self._started_at_ms + self._config.timeout_ms,
        )
        outcome = hook(context)
        if self._state in TERMINAL_STATES:
            return self._state
        if outcome is not None:
            if not isinstance(outcome, PhaseOutcome):
                raise TypeError("phase hook must return PhaseOutcome or None")
            if not outcome.ok:
                return self._abort(failure_reason, outcome.detail)
        self._transition(next_state)
        return self._state

    def _step_impl(self) -> MacroState:
        now = self._read_clock()

        if self._state is MacroState.IDLE:
            self._started_at_ms = now
            self._transition(MacroState.PRECHECK)
            reason = self._evaluate_preconditions(now)
            if reason is not None:
                return self._abort(reason)
            return self._state

        if self._started_at_ms is None:
            raise RuntimeError("macro has no start timestamp")

        elapsed = now - self._started_at_ms
        if elapsed < 0:
            raise ValueError("clock moved backwards during macro")
        if elapsed > self._config.timeout_ms:
            return self._abort(AbortReason.TIMEOUT, f"elapsed_ms={elapsed}")

        reason = self._evaluate_preconditions(now)
        if reason is not None:
            return self._abort(reason)

        if self._state is MacroState.PRECHECK:
            return self._run_hook(
                now_ms=now,
                next_state=MacroState.ALIGN,
                hook=self._plan.align,
                failure_reason=AbortReason.ALIGNMENT_FAILED,
            )
        if self._state is MacroState.ALIGN:
            return self._run_hook(
                now_ms=now,
                next_state=MacroState.EXECUTE,
                hook=self._plan.execute,
                failure_reason=AbortReason.EXECUTION_FAILED,
            )
        if self._state is MacroState.EXECUTE:
            return self._run_hook(
                now_ms=now,
                next_state=MacroState.VERIFY,
                hook=self._plan.verify,
                failure_reason=AbortReason.VERIFICATION_FAILED,
            )
        if self._state is MacroState.VERIFY:
            self._latch.trigger()
            self._transition(MacroState.DONE)
            return self._state
        raise RuntimeError(f"unexpected macro state: {self._state}")

    def step(self) -> MacroState:
        """Advance at most one phase. Terminal states are immutable no-ops."""
        if self._state in TERMINAL_STATES:
            return self._state
        try:
            return self._step_impl()
        except BaseException as exc:
            if self._state not in TERMINAL_STATES:
                self._abort_reason = AbortReason.EXCEPTION
                self._abort_detail = f"{type(exc).__name__}: {exc}"
                self._transition(MacroState.ABORT)
            try:
                self._latch.trigger()
            except BaseException as stop_exc:  # noqa: BLE001 - release must survive any failure
                self._stop_error = stop_exc
            raise

    def run(self, max_steps: int = 8) -> MacroState:
        """Advance until DONE/ABORT or the step budget is exhausted."""
        if max_steps < 1:
            raise ValueError("max_steps must be >= 1")
        steps = 0
        while self._state not in TERMINAL_STATES and steps < max_steps:
            self.step()
            steps += 1
        if self._state not in TERMINAL_STATES:
            self._abort(AbortReason.STEP_BUDGET_EXCEEDED, f"steps={max_steps}")
        return self._state
