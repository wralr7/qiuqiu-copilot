"""Bounded asynchronous cache around ``TrainingSceneGuard``.

The M4C backend calls its guard before every touch. Running ``dumpsys window``
synchronously on every touch would inject ADB latency into the 80 ms touch
cadence of the M4A tutorial recipe. This wrapper performs the first check
synchronously, refreshes in a daemon thread on a fixed interval, and lets the
touch hot path only validate a cached, age-bounded foreground observation.

Fail-closed invariants:

* Every observation is produced by the injected real ``TrainingSceneGuard``
  (same package/training-confirmation checks as the baseline).
* The first observation is synchronous; a failure prevents startup.
* A background failure is latched and invalidates the cache permanently.
* A cache older than ``max_age_s`` is rejected; a stalled/dead refresh thread
  therefore cannot authorize touches.
* ``stop()`` invalidates the cache; calls after stop are rejected.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Protocol, Self

from .calibration import TrainingGateError
from .contracts import ForegroundState

__all__ = ["CachedTrainingSceneGuard", "ForegroundVerifier"]


class ForegroundVerifier(Protocol):
    def verify(self) -> ForegroundState: ...


def _duration_summary(values: list[float]) -> dict[str, float | int]:
    if not values:
        return {"count": 0, "min": 0.0, "mean": 0.0, "p95": 0.0, "max": 0.0}
    ordered = sorted(values)
    p95_index = min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))
    return {
        "count": len(ordered),
        "min": round(ordered[0], 4),
        "mean": round(sum(ordered) / len(ordered), 4),
        "p95": round(ordered[p95_index], 4),
        "max": round(ordered[-1], 4),
    }


class CachedTrainingSceneGuard:
    """Thread-backed, age-bounded foreground guard for the touch hot path."""

    def __init__(
        self,
        inner: ForegroundVerifier,
        *,
        max_age_s: float = 0.75,
        refresh_interval_s: float = 0.05,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if not callable(getattr(inner, "verify", None)):
            raise TypeError("inner guard must implement verify()")
        if not callable(clock):
            raise TypeError("clock must be callable")
        if not (max_age_s > 0 and refresh_interval_s > 0):
            raise ValueError("max_age_s and refresh_interval_s must be positive")
        self._inner = inner
        self._max_age_s = float(max_age_s)
        self._refresh_interval_s = float(refresh_interval_s)
        self._clock = clock
        self._lock = threading.RLock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._started = False
        self._stopped = False
        self._last_state: ForegroundState | None = None
        self._last_valid_at: float | None = None
        self._last_error: BaseException | None = None
        self._refresh_count = 0
        self._refresh_failures = 0
        self._verify_calls = 0
        self._max_observed_age_s = 0.0
        self._refresh_durations_s: list[float] = []

    @property
    def max_age_s(self) -> float:
        return self._max_age_s

    @property
    def refresh_interval_s(self) -> float:
        return self._refresh_interval_s

    def _record_failure(self, exc: BaseException) -> None:
        with self._lock:
            self._last_error = exc
            self._last_state = None
            self._last_valid_at = None
            self._refresh_failures += 1
            self._stop_event.set()

    def _refresh_once(self) -> None:
        started = self._clock()
        try:
            state = self._inner.verify()
        except BaseException as exc:
            self._record_failure(exc)
            raise
        finished = self._clock()
        elapsed = max(0.0, finished - started)
        with self._lock:
            if self._stopped:
                return
            self._last_state = state
            self._last_valid_at = finished
            self._refresh_count += 1
            self._refresh_durations_s.append(elapsed)

    def _run(self) -> None:
        while not self._stop_event.wait(self._refresh_interval_s):
            try:
                self._refresh_once()
            except BaseException:  # noqa: BLE001 - failure already latched
                return

    def start(self) -> ForegroundState:
        with self._lock:
            if self._started or self._stopped:
                raise TrainingGateError("cached training guard already started or stopped")
            if self._last_error is not None:
                raise TrainingGateError(
                    "cached training guard has a latched startup failure"
                ) from self._last_error
        self._refresh_once()
        with self._lock:
            self._started = True
            self._thread = threading.Thread(
                target=self._run,
                name="cached-training-guard",
                daemon=True,
            )
            self._thread.start()
            assert self._last_state is not None
            return self._last_state

    def verify(self) -> ForegroundState:
        """Validate the cached observation; never runs ADB on the hot path."""

        with self._lock:
            self._verify_calls += 1
            if self._stopped:
                raise TrainingGateError("cached training guard is stopped")
            if self._last_error is not None:
                raise TrainingGateError(
                    "cached training guard latched a background verification failure"
                ) from self._last_error
            if not self._started or self._last_state is None or self._last_valid_at is None:
                raise TrainingGateError("cached training guard is not started")
            age = self._clock() - self._last_valid_at
            self._max_observed_age_s = max(self._max_observed_age_s, age)
            if age > self._max_age_s:
                raise TrainingGateError(
                    f"cached training guard is stale: age={age:.3f}s > "
                    f"max_age={self._max_age_s:.3f}s"
                )
            return self._last_state

    def stop(self) -> None:
        with self._lock:
            self._stop_event.set()
            self._stopped = True
            self._last_state = None
            self._last_valid_at = None
            thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=2.0)

    def stats(self) -> dict[str, object]:
        with self._lock:
            thread_alive = bool(self._thread and self._thread.is_alive())
            error = (
                f"{type(self._last_error).__name__}: {self._last_error}"
                if self._last_error is not None
                else None
            )
            return {
                "started": self._started,
                "stopped": self._stopped,
                "refresh_count": self._refresh_count,
                "refresh_failures": self._refresh_failures,
                "verify_calls": self._verify_calls,
                "max_observed_age_s": round(self._max_observed_age_s, 4),
                "max_age_s": self._max_age_s,
                "refresh_interval_s": self._refresh_interval_s,
                "refresh_duration_s": _duration_summary(
                    list(self._refresh_durations_s)
                ),
                "last_error": error,
                "thread_alive": thread_alive,
            }

    def __enter__(self) -> Self:
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()
