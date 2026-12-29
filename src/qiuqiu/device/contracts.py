"""Shared contracts for device discovery, capture and guarded touch input."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import IntEnum

GAME_PACKAGE = "com.ztgame.bob"
DEFAULT_PROBE_PACKAGES = ("com.android.settings",)


class DeviceError(RuntimeError):
    """Base class for device-layer failures."""


class AdbCommandError(DeviceError):
    """An ADB command failed or returned an unexpected response."""


class AdbTimeoutError(DeviceError):
    """An ADB command exceeded its bounded timeout."""


class DeviceNotFoundError(DeviceError):
    """No online ADB device is available."""


class MultipleDevicesError(DeviceError):
    """More than one online device exists and no serial was selected."""


class DeviceUnauthorizedError(DeviceError):
    """The selected device is present but not authorized for ADB."""


class UnsafeForegroundError(DeviceError):
    """A guarded action was refused because the foreground app is not allowed."""


class ScrcpyError(DeviceError):
    """Base class for scrcpy session and protocol failures."""


class ScrcpyProtocolError(ScrcpyError):
    """A scrcpy wire message or stream header was invalid."""


class ScrcpyTimeoutError(ScrcpyError):
    """scrcpy did not connect or produce data within the deadline."""


class CleanupError(DeviceError):
    """One or more active pointers could not be released."""


class TouchAction(IntEnum):
    """Android MotionEvent actions used by the scrcpy touch protocol."""

    DOWN = 0
    UP = 1
    MOVE = 2
    CANCEL = 3


@dataclass(frozen=True)
class AdbDevice:
    serial: str
    state: str
    product: str | None = None
    model: str | None = None
    device: str | None = None
    transport_id: str | None = None


@dataclass(frozen=True)
class ForegroundState:
    """Foreground package/activity parsed from `dumpsys window`."""

    current_package: str | None
    current_activity: str | None
    focused_package: str | None
    focused_activity: str | None
    raw_focus: str = ""
    raw_focused_app: str = ""

    def packages(self) -> frozenset[str]:
        return frozenset(
            pkg
            for pkg in (self.current_package, self.focused_package)
            if pkg
        )

    def ensure_safe_for_probe(self, allowed_packages: Iterable[str]) -> None:
        """Allow injection only in explicitly allowed non-game foreground apps."""

        allowed = set(allowed_packages)
        if GAME_PACKAGE in allowed:
            raise UnsafeForegroundError(
                f"{GAME_PACKAGE} is never an allowed touch-probe target"
            )
        if GAME_PACKAGE in self.packages() or GAME_PACKAGE in (
            self.raw_focus + "\n" + self.raw_focused_app
        ).lower():
            raise UnsafeForegroundError("game package is in the foreground")
        if self.current_package not in allowed:
            raise UnsafeForegroundError(
                f"current foreground package {self.current_package!r} is not in {sorted(allowed)}"
            )
        if self.focused_package and self.focused_package not in allowed:
            raise UnsafeForegroundError(
                f"focused app package {self.focused_package!r} is not in {sorted(allowed)}"
            )

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class PackageInfo:
    package: str
    version_name: str | None
    version_code: str | None


@dataclass(frozen=True)
class FrameStats:
    width: int
    height: int
    codec: str
    frames: int
    config_packets: int
    key_frames: int
    window_s: float
    fps: float
    fps_pts: float | None
    max_wall_gap_s: float
    max_pts_gap_s: float
    passed: bool
    reasons: tuple[str, ...]

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["reasons"] = list(self.reasons)
        return data


@dataclass(frozen=True)
class TouchProbeSummary:
    width: int
    height: int
    events_sent: int
    send_latency_median_ms: float
    send_latency_p95_ms: float
    send_latency_max_ms: float
    sequence_ms: float
    active_pointers_after: tuple[int, ...]
    foreground_after: ForegroundState
    screenshots: dict[str, str]

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["active_pointers_after"] = list(self.active_pointers_after)
        data["foreground_after"] = self.foreground_after.to_dict()
        return data


def percentile(values: list[float], pct: float) -> float:
    """Return a linearly interpolated percentile for a non-empty sample."""

    if not values:
        raise ValueError("percentile requires at least one value")
    ordered = sorted(values)
    if len(ordered) == 1:
        return float(ordered[0])
    rank = (len(ordered) - 1) * pct / 100.0
    low = int(rank)
    high = min(low + 1, len(ordered) - 1)
    weight = rank - low
    return float(ordered[low] * (1.0 - weight) + ordered[high] * weight)
