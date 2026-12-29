from __future__ import annotations

import threading
import time

import pytest

from qiuqiu.device.cached_guard import CachedTrainingSceneGuard
from qiuqiu.device.calibration import TrainingGateError
from qiuqiu.device.contracts import GAME_PACKAGE, ForegroundState
from qiuqiu.device.training_backend import ScrcpyTrainingBackend


def _foreground(package: str = GAME_PACKAGE) -> ForegroundState:
    return ForegroundState(
        current_package=package,
        current_activity="com.unity3d.player.UnityPlayerActivity",
        focused_package=package,
        focused_activity="com.unity3d.player.UnityPlayerActivity",
    )


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


class FakeInnerGuard:
    def __init__(self) -> None:
        self.calls = 0
        self.error: BaseException | None = None
        self.called = threading.Event()

    def verify(self) -> ForegroundState:
        self.calls += 1
        self.called.set()
        if self.error is not None:
            raise self.error
        return _foreground()


class FakeController:
    def __init__(self) -> None:
        self.screen_width = 1920
        self.screen_height = 1080
        self.calls: list[tuple[str, int]] = []
        self.active: set[int] = set()

    def down(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("down", pointer_id))
        self.active.add(pointer_id)

    def move(self, pointer_id: int, x: int, y: int) -> None:
        self.calls.append(("move", pointer_id))

    def up(self, pointer_id: int) -> None:
        self.calls.append(("up", pointer_id))
        self.active.discard(pointer_id)


def test_verify_before_start_fails_closed() -> None:
    guard = CachedTrainingSceneGuard(FakeInnerGuard())
    with pytest.raises(TrainingGateError, match="not started"):
        guard.verify()


def test_start_checks_synchronously_and_hot_path_uses_cache() -> None:
    inner = FakeInnerGuard()
    guard = CachedTrainingSceneGuard(
        inner,
        max_age_s=1.0,
        refresh_interval_s=60.0,
    )
    try:
        state = guard.start()
        assert state.current_package == GAME_PACKAGE
        assert inner.calls == 1
        for _ in range(20):
            guard.verify()
        assert inner.calls == 1
        stats = guard.stats()
        assert stats["refresh_count"] == 1
        assert stats["verify_calls"] == 20
        assert stats["refresh_failures"] == 0
    finally:
        guard.stop()


def test_background_failure_is_latched_and_blocks_touches() -> None:
    inner = FakeInnerGuard()
    guard = CachedTrainingSceneGuard(
        inner,
        max_age_s=1.0,
        refresh_interval_s=0.005,
    )
    controller = FakeController()
    try:
        guard.start()
        backend = ScrcpyTrainingBackend(controller, guard=guard.verify)
        inner.calls = 0
        inner.called.clear()
        inner.error = TrainingGateError("current foreground changed")
        assert inner.called.wait(timeout=1.0)
        deadline = time.monotonic() + 1.0
        while time.monotonic() < deadline:
            stats = guard.stats()
            if stats["refresh_failures"] >= 1:
                break
            time.sleep(0.01)
        assert guard.stats()["refresh_failures"] >= 1
        with pytest.raises(TrainingGateError, match="latched"):
            backend.down(1, 100, 100)
        assert controller.calls == []
        assert backend.active_pointer_ids == ()
        with pytest.raises(TrainingGateError, match="latched"):
            guard.verify()
    finally:
        guard.stop()


def test_stale_cache_blocks_and_backend_releases_active_pointer() -> None:
    clock = FakeClock()
    inner = FakeInnerGuard()
    guard = CachedTrainingSceneGuard(
        inner,
        max_age_s=0.5,
        refresh_interval_s=60.0,
        clock=clock,
    )
    controller = FakeController()
    try:
        guard.start()
        backend = ScrcpyTrainingBackend(controller, guard=guard.verify)
        backend.down(1, 960, 777)
        assert backend.active_pointer_ids == (1,)
        assert controller.active == {1}
        clock.now = 0.6
        with pytest.raises(TrainingGateError, match="stale"):
            backend.up(1)
        assert controller.calls == [("down", 1), ("up", 1)]
        assert controller.active == set()
        assert backend.active_pointer_ids == ()
        assert guard.stats()["max_observed_age_s"] >= 0.6
    finally:
        guard.stop()


def test_stop_invalidates_cache_and_initial_failure_prevents_start() -> None:
    inner = FakeInnerGuard()
    guard = CachedTrainingSceneGuard(
        inner,
        max_age_s=1.0,
        refresh_interval_s=60.0,
    )
    guard.start()
    guard.stop()
    with pytest.raises(TrainingGateError, match="stopped"):
        guard.verify()

    failing = FakeInnerGuard()
    failing.error = TrainingGateError("not in game")
    failed_guard = CachedTrainingSceneGuard(failing)
    with pytest.raises(TrainingGateError, match="not in game"):
        failed_guard.start()
    assert failed_guard.stats()["refresh_failures"] == 1
    assert failed_guard.stats()["thread_alive"] is False
    with pytest.raises(TrainingGateError, match="latched"):
        failed_guard.verify()
    failed_guard.stop()
