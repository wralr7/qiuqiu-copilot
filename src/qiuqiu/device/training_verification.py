"""Bounded screenshot polling/verification state machine for M4H.

The macro's ``verify_hook`` must never equate elapsed time or a sent touch with
success. This state machine polls visual frames for a bounded interval:

* rounds 1/2 require a persisted golden success toast, then a persisted return
  of the normal instructional/next-round UI before returning True;
* round 3 requires a persisted completion page (golden completion title +
  central green badge + bottom green return button);
* invalid frames, capture errors, ambiguous outcomes and timeouts return
  ``confirmed=False`` so the macro aborts and releases every pointer.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass

import numpy as np

from .training_visual import (
    TrainingVisualOutcome,
    TrainingVisualResult,
    classify_training_frame,
)

__all__ = [
    "FrameHook",
    "RoundVerification",
    "TrainingRoundVerifier",
]

FrameHook = Callable[[int, float, TrainingVisualResult, np.ndarray], None]


@dataclass(frozen=True)
class RoundVerification:
    round_number: int
    confirmed: bool
    reason: str
    frames: int
    elapsed_s: float
    accepted_outcome: TrainingVisualOutcome | None
    observed_outcomes: tuple[str, ...]
    last_result: TrainingVisualResult | None
    success_seen_at_s: float | None
    completion_seen_at_s: float | None
    ready_seen_since_s: float | None


class TrainingRoundVerifier:
    """Poll screenshots from an injected capture callable within hard bounds."""

    def __init__(
        self,
        capture_frame: Callable[[], np.ndarray],
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        poll_interval_s: float = 0.12,
        timeout_s: float = 7.0,
        ready_persist_s: float = 0.6,
        success_persist_count: int = 2,
        completion_persist_count: int = 2,
        on_frame: FrameHook | None = None,
    ) -> None:
        if not callable(capture_frame):
            raise TypeError("capture_frame must be callable")
        if not callable(clock) or not callable(sleep):
            raise TypeError("clock and sleep must be callable")
        if poll_interval_s <= 0 or timeout_s <= 0:
            raise ValueError("poll_interval_s and timeout_s must be positive")
        if ready_persist_s < 0:
            raise ValueError("ready_persist_s must be non-negative")
        if success_persist_count < 1 or completion_persist_count < 1:
            raise ValueError("persistence counts must be positive")
        self._capture_frame = capture_frame
        self._clock = clock
        self._sleep = sleep
        self._poll_interval_s = float(poll_interval_s)
        self._timeout_s = float(timeout_s)
        self._ready_persist_s = float(ready_persist_s)
        self._success_persist_count = int(success_persist_count)
        self._completion_persist_count = int(completion_persist_count)
        self._on_frame = on_frame

    def verify_round(self, round_number: int) -> RoundVerification:
        if round_number < 1:
            raise ValueError("round_number must be positive")
        started = self._clock()
        deadline = started + self._timeout_s
        frames = 0
        observed: list[str] = []
        last_result: TrainingVisualResult | None = None
        success_streak = 0
        completion_streak = 0
        success_seen = False
        success_seen_at: float | None = None
        completion_seen_at: float | None = None
        ready_since: float | None = None

        while True:
            try:
                frame = self._capture_frame()
            except Exception as exc:  # noqa: BLE001 - fail closed on capture error
                return RoundVerification(
                    round_number=round_number,
                    confirmed=False,
                    reason=f"frame capture failed: {type(exc).__name__}: {exc}",
                    frames=frames,
                    elapsed_s=max(0.0, self._clock() - started),
                    accepted_outcome=None,
                    observed_outcomes=tuple(observed),
                    last_result=last_result,
                    success_seen_at_s=success_seen_at,
                    completion_seen_at_s=completion_seen_at,
                    ready_seen_since_s=ready_since,
                )
            result = classify_training_frame(frame)
            last_result = result
            frames += 1
            now = self._clock()
            elapsed = max(0.0, now - started)
            observed.append(result.outcome.value)
            if self._on_frame is not None:
                self._on_frame(frames, elapsed, result, frame)

            if result.outcome is TrainingVisualOutcome.INVALID:
                return RoundVerification(
                    round_number=round_number,
                    confirmed=False,
                    reason=f"invalid frame: {'; '.join(result.reasons)}",
                    frames=frames,
                    elapsed_s=elapsed,
                    accepted_outcome=None,
                    observed_outcomes=tuple(observed),
                    last_result=last_result,
                    success_seen_at_s=success_seen_at,
                    completion_seen_at_s=completion_seen_at,
                    ready_seen_since_s=ready_since,
                )

            if round_number >= 3:
                if result.outcome is TrainingVisualOutcome.COMPLETION:
                    completion_streak += 1
                    if completion_seen_at is None:
                        completion_seen_at = elapsed
                    if completion_streak >= self._completion_persist_count:
                        return RoundVerification(
                            round_number=round_number,
                            confirmed=True,
                            reason="completion page persisted across consecutive polls",
                            frames=frames,
                            elapsed_s=elapsed,
                            accepted_outcome=TrainingVisualOutcome.COMPLETION,
                            observed_outcomes=tuple(observed),
                            last_result=last_result,
                            success_seen_at_s=success_seen_at,
                            completion_seen_at_s=completion_seen_at,
                            ready_seen_since_s=ready_since,
                        )
                else:
                    completion_streak = 0
            else:
                if result.outcome is TrainingVisualOutcome.SUCCESS_TOAST:
                    success_streak += 1
                    if success_seen_at is None:
                        success_seen_at = elapsed
                    if success_streak >= self._success_persist_count:
                        success_seen = True
                    ready_since = None
                else:
                    success_streak = 0
                    if success_seen:
                        if result.outcome is TrainingVisualOutcome.TRAINING_READY:
                            if ready_since is None:
                                ready_since = elapsed
                            if now - (started + ready_since) >= self._ready_persist_s:
                                return RoundVerification(
                                    round_number=round_number,
                                    confirmed=True,
                                    reason=(
                                        "success toast persisted; next-round "
                                        "instructional UI persisted before proceeding"
                                    ),
                                    frames=frames,
                                    elapsed_s=elapsed,
                                    accepted_outcome=TrainingVisualOutcome.SUCCESS_TOAST,
                                    observed_outcomes=tuple(observed),
                                    last_result=last_result,
                                    success_seen_at_s=success_seen_at,
                                    completion_seen_at_s=completion_seen_at,
                                    ready_seen_since_s=ready_since,
                                )
                        else:
                            ready_since = None

            if now >= deadline:
                break
            remaining = deadline - now
            if remaining > 0:
                self._sleep(min(self._poll_interval_s, remaining))

        last_outcome = last_result.outcome.value if last_result else "none"
        if round_number >= 3:
            reason = (
                "completion page was not confirmed before timeout; "
                f"last_outcome={last_outcome}"
            )
        elif success_seen:
            reason = (
                "success toast observed but next-round instructional UI did not "
                f"persist before timeout; last_outcome={last_outcome}"
            )
        else:
            reason = (
                "success toast was not confirmed before timeout; "
                f"last_outcome={last_outcome}"
            )
        return RoundVerification(
            round_number=round_number,
            confirmed=False,
            reason=reason,
            frames=frames,
            elapsed_s=max(0.0, self._clock() - started),
            accepted_outcome=None,
            observed_outcomes=tuple(observed),
            last_result=last_result,
            success_seen_at_s=success_seen_at,
            completion_seen_at_s=completion_seen_at,
            ready_seen_since_s=ready_since,
        )
