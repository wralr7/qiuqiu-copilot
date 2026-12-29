"""ADB discovery and narrow, command-array based device operations."""

from __future__ import annotations

import re
import struct
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from .contracts import (
    AdbCommandError,
    AdbDevice,
    AdbTimeoutError,
    DeviceNotFoundError,
    DeviceUnauthorizedError,
    ForegroundState,
    MultipleDevicesError,
    PackageInfo,
)

_DEVICE_STATES = {
    "device",
    "offline",
    "unauthorized",
    "recovery",
    "sideload",
    "bootloader",
}


@dataclass(frozen=True)
class CommandResult:
    args: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: bytes

    @property
    def stdout_text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace")

    @property
    def stderr_text(self) -> str:
        return self.stderr.decode("utf-8", errors="replace")


class CommandRunner(Protocol):
    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
        input_bytes: bytes | None = None,
    ) -> CommandResult: ...

    def spawn(
        self,
        args: Sequence[str],
        *,
        stdout: int,
        stderr: int,
    ) -> subprocess.Popen[bytes]: ...


class SubprocessRunner:
    """Real subprocess runner; kept injectable so ADB parsing is unit-tested."""

    def run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
        input_bytes: bytes | None = None,
    ) -> CommandResult:
        try:
            completed = subprocess.run(
                list(args),
                input=input_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise AdbTimeoutError(
                f"ADB command timed out after {timeout}s: {args[0]}"
            ) from exc
        except OSError as exc:
            raise AdbCommandError(f"could not start ADB: {exc}") from exc
        return CommandResult(
            args=tuple(str(arg) for arg in args),
            returncode=completed.returncode,
            stdout=completed.stdout or b"",
            stderr=completed.stderr or b"",
        )

    def spawn(
        self,
        args: Sequence[str],
        *,
        stdout: int,
        stderr: int,
    ) -> subprocess.Popen[bytes]:
        try:
            return subprocess.Popen(
                list(args),
                stdout=stdout,
                stderr=stderr,
            )
        except OSError as exc:
            raise AdbCommandError(f"could not start ADB shell: {exc}") from exc


def parse_devices(output: str) -> list[AdbDevice]:
    """Parse `adb devices -l`, preserving offline/unauthorized entries."""

    devices: list[AdbDevice] = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("*") or line.lower().startswith("list of devices"):
            continue
        parts = line.split()
        if len(parts) < 2:
            continue
        serial, state = parts[0], parts[1]
        attrs: dict[str, str] = {}
        if state == "no" and len(parts) >= 3 and parts[2] == "permissions":
            state = "no permissions"
            rest = parts[3:]
        elif state in _DEVICE_STATES:
            rest = parts[2:]
        else:
            # Unknown product output: keep it visible instead of silently dropping it.
            rest = parts[2:]
        for token in rest:
            if ":" in token:
                key, value = token.split(":", 1)
                attrs[key] = value
        devices.append(
            AdbDevice(
                serial=serial,
                state=state,
                product=attrs.get("product"),
                model=attrs.get("model"),
                device=attrs.get("device"),
                transport_id=attrs.get("transport_id"),
            )
        )
    return devices


def _component_from_window_line(line: str) -> tuple[str | None, str | None]:
    if "{" not in line or "}" not in line:
        return None, None
    body = line.split("{", 1)[1].rsplit("}", 1)[0]
    for token in body.split():
        if "/" in token and not token.startswith("-"):
            package, activity = token.split("/", 1)
            if package and activity:
                return package, activity
    return None, None


def parse_foreground_output(output: str) -> ForegroundState:
    """Parse mCurrentFocus/mFocusedApp without relying on UI automator."""

    current_package = current_activity = None
    focused_package = focused_activity = None
    raw_focus = raw_focused_app = ""
    for line in output.splitlines():
        if "mCurrentFocus=" in line:
            raw_focus = line.strip()
            current_package, current_activity = _component_from_window_line(line)
        elif "mFocusedApp=" in line:
            raw_focused_app = line.strip()
            focused_package, focused_activity = _component_from_window_line(line)
    return ForegroundState(
        current_package=current_package,
        current_activity=current_activity,
        focused_package=focused_package,
        focused_activity=focused_activity,
        raw_focus=raw_focus,
        raw_focused_app=raw_focused_app,
    )


def png_dimensions(data: bytes) -> tuple[int, int]:
    """Read width/height from a PNG IHDR chunk after validating the signature."""

    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n" or data[12:16] != b"IHDR":
        raise AdbCommandError("screencap did not return a valid PNG")
    width, height = struct.unpack(">II", data[16:24])
    if width <= 0 or height <= 0:
        raise AdbCommandError(f"invalid PNG dimensions {width}x{height}")
    return int(width), int(height)


class AdbClient:
    """Small ADB wrapper with explicit serial selection and bounded commands."""

    def __init__(
        self,
        adb_path: str | Path = "adb",
        *,
        serial: str | None = None,
        runner: CommandRunner | None = None,
        timeout_s: float = 15.0,
    ) -> None:
        self.adb_path = str(adb_path)
        self.serial = serial
        self.runner: CommandRunner = runner or SubprocessRunner()
        self.timeout_s = timeout_s

    def _base(self) -> list[str]:
        args = [self.adb_path]
        if self.serial:
            args.extend(["-s", self.serial])
        return args

    def _run(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
        check: bool = True,
    ) -> CommandResult:
        result = self.runner.run(args, timeout=timeout or self.timeout_s)
        if check and result.returncode != 0:
            detail = (result.stderr_text or result.stdout_text).strip()
            raise AdbCommandError(
                f"ADB command failed (rc={result.returncode}): {detail[:500]}"
            )
        return result

    def devices(self) -> list[AdbDevice]:
        result = self._run([self.adb_path, "devices", "-l"])
        return parse_devices(result.stdout_text)

    def select_device(self, preferred: str | None = None) -> AdbDevice:
        devices = self.devices()
        if preferred:
            matches = [device for device in devices if device.serial == preferred]
            if not matches:
                raise DeviceNotFoundError("requested ADB serial is not connected")
            selected = matches[0]
            if selected.state != "device":
                if selected.state in {"unauthorized", "no permissions"}:
                    raise DeviceUnauthorizedError(
                        f"requested ADB device is {selected.state}"
                    )
                raise AdbCommandError(f"requested ADB device is {selected.state}")
            self.serial = selected.serial
            return selected

        online = [device for device in devices if device.state == "device"]
        if len(online) == 1:
            self.serial = online[0].serial
            return online[0]
        if len(online) > 1:
            raise MultipleDevicesError(
                f"{len(online)} online ADB devices found; pass --serial"
            )
        blocked = [
            device
            for device in devices
            if device.state in {"unauthorized", "no permissions"}
        ]
        if blocked:
            raise DeviceUnauthorizedError("ADB device is unauthorized")
        raise DeviceNotFoundError("no online ADB device found")

    def run_raw(
        self,
        args: Sequence[str],
        *,
        timeout: float | None = None,
        check: bool = True,
    ) -> CommandResult:
        """Run an ADB subcommand with the selected serial (e.g. exec-out/push)."""

        return self._run([*self._base(), *args], timeout=timeout, check=check)

    def shell_text(
        self,
        command: str,
        *,
        timeout: float | None = None,
        check: bool = True,
    ) -> str:
        result = self._run(
            [*self._base(), "shell", command],
            timeout=timeout,
            check=check,
        )
        return result.stdout_text.rstrip("\r\n")

    def shell_bytes(
        self,
        command: str,
        *,
        timeout: float | None = None,
        check: bool = True,
    ) -> bytes:
        result = self._run(
            [*self._base(), "shell", command],
            timeout=timeout,
            check=check,
        )
        return result.stdout

    def getprop(self, name: str) -> str:
        return self.shell_text(f"getprop {name}").strip()

    def wm_size(self) -> tuple[int, int]:
        output = self.shell_text("wm size")
        matches = re.findall(r"(Physical|Override) size:\s*(\d+)x(\d+)", output)
        if not matches:
            raise AdbCommandError(f"could not parse wm size: {output!r}")
        chosen = next(
            ((int(w), int(h)) for kind, w, h in matches if kind == "Override"),
            None,
        )
        if chosen is None:
            _, width, height = matches[0]
            chosen = (int(width), int(height))
        return chosen

    def package_info(self, package: str) -> PackageInfo:
        output = self.shell_text(f"dumpsys package {package}")
        version_name_match = re.search(r"versionName=([^\s]+)", output)
        version_code_match = re.search(r"versionCode=(\d+)", output)
        return PackageInfo(
            package=package,
            version_name=version_name_match.group(1)
            if version_name_match
            else None,
            version_code=version_code_match.group(1) if version_code_match else None,
        )

    def foreground_state(self) -> ForegroundState:
        return parse_foreground_output(self.shell_text("dumpsys window"))

    def get_setting(self, namespace: str, key: str) -> str:
        if namespace not in {"system", "secure", "global"}:
            raise ValueError(f"unsupported settings namespace: {namespace}")
        return self.shell_text(f"settings get {namespace} {key}").strip()

    def set_setting(self, namespace: str, key: str, value: str) -> None:
        if namespace not in {"system", "secure", "global"}:
            raise ValueError(f"unsupported settings namespace: {namespace}")
        self.shell_text(f"settings put {namespace} {key} {value}")

    def delete_setting(self, namespace: str, key: str) -> None:
        if namespace not in {"system", "secure", "global"}:
            raise ValueError(f"unsupported settings namespace: {namespace}")
        self.shell_text(f"settings delete {namespace} {key}")

    def screencap_png(self, path: str | Path | None = None) -> tuple[int, int]:
        """Capture binary-safe PNG via exec-out; optionally save locally."""

        result = self._run(
            [*self._base(), "exec-out", "screencap", "-p"],
            timeout=10.0,
        )
        width, height = png_dimensions(result.stdout)
        if path is not None:
            target = Path(path)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(result.stdout)
        return width, height

    def push(self, local_path: str | Path, remote_path: str) -> None:
        self._run([*self._base(), "push", str(local_path), remote_path])

    def reverse(self, remote: str, local_port: int) -> None:
        self._run([*self._base(), "reverse", remote, f"tcp:{local_port}"])

    def remove_reverse(self, remote: str) -> None:
        self._run([*self._base(), "reverse", "--remove", remote], check=False)

    def remove_remote_file(self, remote_path: str) -> None:
        self.shell_text(f"rm -f {remote_path}", check=False)

    def start_shell_process(
        self,
        remote_command: str,
        *,
        stdout: int,
        stderr: int,
    ) -> subprocess.Popen[bytes]:
        return self.runner.spawn(
            [*self._base(), "shell", remote_command],
            stdout=stdout,
            stderr=stderr,
        )

    def find_processes(self, marker: str) -> list[tuple[int, str]]:
        """Return (pid, args) for processes whose full command contains marker."""

        output = self.shell_text("ps -A -o PID,ARGS", check=False)
        matches: list[tuple[int, str]] = []
        for line in output.splitlines():
            line = line.strip()
            if not line or not marker or marker not in line:
                continue
            parts = line.split(None, 1)
            if len(parts) != 2 or not parts[0].isdigit():
                continue
            pid, args = int(parts[0]), parts[1]
            if "ps -A -o PID,ARGS" in args or args.startswith("sh -c"):
                continue
            matches.append((pid, args))
        return matches

    def kill_pids(self, pids: Sequence[int]) -> None:
        if not pids:
            return
        joined = " ".join(str(pid) for pid in pids)
        self.shell_text(f"kill {joined}", check=False)
