from __future__ import annotations

import struct

import pytest

from qiuqiu.device import (
    AdbCommandError,
    AdbDevice,
    DeviceNotFoundError,
    DeviceUnauthorizedError,
    ForegroundState,
    MultipleDevicesError,
    UnsafeForegroundError,
)
from qiuqiu.device.adb import (
    AdbClient,
    CommandResult,
    parse_devices,
    parse_foreground_output,
    png_dimensions,
)


class FakeRunner:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def run(self, args, *, timeout=None, input_bytes=None):
        self.calls.append(tuple(args))
        if not self.responses:
            raise AssertionError(f"unexpected command: {args}")
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def spawn(self, args, *, stdout, stderr):
        raise AssertionError("spawn not expected")


def result(args, stdout=b"", stderr=b"", returncode=0):
    return CommandResult(
        args=tuple(args),
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


def test_parse_devices_l_preserves_states_and_attributes():
    output = """List of devices attached
ABC123 device product:corot model:Phone_X device:corot transport_id:1
OFFLINE offline transport_id:2
UNAUTH unauthorized usb:1-1 transport_id:3
???? no permissions (user in plugdev group); see [http://developer.android.com/tools/device.html]
"""
    devices = parse_devices(output)
    assert [device.state for device in devices] == [
        "device",
        "offline",
        "unauthorized",
        "no permissions",
    ]
    assert devices[0] == AdbDevice(
        serial="ABC123",
        state="device",
        product="corot",
        model="Phone_X",
        device="corot",
        transport_id="1",
    )


def test_select_device_requires_explicit_serial_when_ambiguous():
    runner = FakeRunner(
        [
            result(
                ["adb", "devices", "-l"],
                stdout=b"List of devices attached\nA device\nB device\n",
            )
        ]
    )
    client = AdbClient("adb", runner=runner)
    with pytest.raises(MultipleDevicesError):
        client.select_device()
    assert client.serial is None


def test_select_device_uses_single_online_and_sets_serial():
    runner = FakeRunner(
        [
            result(
                ["adb", "devices", "-l"],
                stdout=b"List of devices attached\nA device\nB offline\n",
            )
        ]
    )
    client = AdbClient("adb", runner=runner)
    assert client.select_device().serial == "A"
    assert client.serial == "A"


def test_select_device_reports_unauthorized_and_missing():
    runner = FakeRunner(
        [
            result(
                ["adb", "devices", "-l"],
                stdout=b"List of devices attached\nA unauthorized\n",
            )
        ]
    )
    with pytest.raises(DeviceUnauthorizedError):
        AdbClient("adb", runner=runner).select_device()

    runner = FakeRunner(
        [result(["adb", "devices", "-l"], stdout=b"List of devices attached\n")]
    )
    with pytest.raises(DeviceNotFoundError):
        AdbClient("adb", runner=runner).select_device()


def test_parse_foreground_and_guard_rejects_game_and_unknown():
    output = """  mCurrentFocus=Window{abc u0 com.ztgame.bob/com.unity3d.player.UnityPlayerActivity}
  mFocusedApp=ActivityRecord{def u0 com.ztgame.bob/.policy.PolicyActivity t1}
"""
    state = parse_foreground_output(output)
    assert state.current_package == "com.ztgame.bob"
    assert state.current_activity == "com.unity3d.player.UnityPlayerActivity"
    assert state.focused_package == "com.ztgame.bob"
    with pytest.raises(UnsafeForegroundError):
        state.ensure_safe_for_probe(["com.android.settings"])


def test_parse_foreground_allows_settings_and_rejects_overlay():
    settings = parse_foreground_output(
        """  mCurrentFocus=Window{6a4650 u0 com.android.settings/com.android.settings.MiuiSettings}
  mFocusedApp=ActivityRecord{26b50b u0 com.android.settings/.MiuiSettings t663}
"""
    )
    settings.ensure_safe_for_probe(["com.android.settings"])
    overlay = parse_foreground_output(
        "mCurrentFocus=Window{d967bff u0 NotificationShade}\n"
    )
    with pytest.raises(UnsafeForegroundError):
        overlay.ensure_safe_for_probe(["com.android.settings"])
    with pytest.raises(UnsafeForegroundError):
        settings.ensure_safe_for_probe(["com.ztgame.bob"])


def test_wm_size_prefers_override():
    runner = FakeRunner(
        [
            result(
                ["adb", "-s", "A", "shell", "wm size"],
                stdout=b"Physical size: 1220x2712\nOverride size: 1080x2400\n",
            )
        ]
    )
    client = AdbClient("adb", serial="A", runner=runner)
    assert client.wm_size() == (1080, 2400)
    assert runner.calls[0] == ("adb", "-s", "A", "shell", "wm size")


def test_png_dimensions_and_screencap_reject_corrupt_data():
    header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(
        ">II", 1220, 2712
    )
    assert png_dimensions(header + b"\0" * 8) == (1220, 2712)
    with pytest.raises(AdbCommandError):
        png_dimensions(b"not a png")

    runner = FakeRunner(
        [
            result(
                ["adb", "-s", "A", "exec-out", "screencap", "-p"],
                stdout=b"corrupt",
            )
        ]
    )
    client = AdbClient("adb", serial="A", runner=runner)
    with pytest.raises(AdbCommandError):
        client.screencap_png()


def test_shell_failure_includes_command_error():
    runner = FakeRunner(
        [
            result(
                ["adb", "-s", "A", "shell", "false"],
                stderr=b"boom",
                returncode=1,
            )
        ]
    )
    client = AdbClient("adb", serial="A", runner=runner)
    with pytest.raises(AdbCommandError, match="boom"):
        client.shell_text("false")


def test_foreground_state_helpers_are_immutable():
    state = ForegroundState("com.android.settings", "x", "com.android.settings", "x")
    assert state.packages() == {"com.android.settings"}
