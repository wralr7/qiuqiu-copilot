"""Local TTS probes and low-latency cached phrase bank.

Two synthesis paths are measured for the M2C probe:

* Windows SAPI (local, synchronous via Windows PowerShell + System.Speech).
* edge-tts (network synthesis used ONLY to pre-generate offline test/cache
  audio; never called on the runtime hot path).

Runtime playback always reads a local PCM16 WAV from ``CachedPhraseBank``.
No LLM and no network call happens inside ``prepare_playback`` or
``play_phrase``; a cache miss fails closed.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from .audio_io import TARGET_SAMPLE_RATE, AudioData, load_audio, write_wav


class TTSError(RuntimeError):
    """Raised when synthesis, cache preparation or playback setup fails."""


VOICE_SAPI_ZH = "Microsoft Huihui Desktop"
VOICE_EDGE_ZH = "zh-CN-XiaoxiaoNeural"


@dataclass
class TTSResult:
    """Metadata for one synthesized WAV file."""

    path: str
    text: str
    engine: str
    voice: str
    sample_rate: int
    duration_s: float
    size_bytes: int
    latency_ms: float
    raw_path: str | None = None

    def as_dict(self) -> dict:
        return asdict(self)


# ---------------------------------------------------------------------------
# Windows SAPI synthesis
# ---------------------------------------------------------------------------

SAPI_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName System.Speech
$text = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:QQ_TTS_TEXT_B64))
$voice = [Text.Encoding]::UTF8.GetString([Convert]::FromBase64String($env:QQ_TTS_VOICE_B64))
$out = $env:QQ_TTS_OUT
$synth = New-Object System.Speech.Synthesis.SpeechSynthesizer
try {
  if ($voice) { $synth.SelectVoice($voice) }
  $synth.Rate = [int]$env:QQ_TTS_RATE
  $synth.Volume = [int]$env:QQ_TTS_VOLUME
  $fmt = New-Object System.Speech.AudioFormat.SpeechAudioFormatInfo(
    16000,
    [System.Speech.AudioFormat.AudioBitsPerSample]::Sixteen,
    [System.Speech.AudioFormat.AudioChannel]::Mono)
  $synth.SetOutputToWaveFile($out, $fmt)
  $synth.Speak($text)
} finally {
  $synth.Dispose()
}
""".strip()


def _b64(text: str) -> str:
    return base64.b64encode(text.encode("utf-8")).decode("ascii")


def build_sapi_script() -> str:
    """Return the PowerShell script used for local SAPI synthesis."""
    return SAPI_SCRIPT


def _default_command_runner(
    cmd: Sequence[str], env: dict, timeout: float
) -> subprocess.CompletedProcess:
    return subprocess.run(
        list(cmd),
        env=env,
        timeout=timeout,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )


def synthesize_sapi(
    text: str,
    output_wav: str | Path,
    *,
    voice: str = VOICE_SAPI_ZH,
    rate: int = 0,
    volume: int = 100,
    timeout_s: float = 30.0,
    command_runner: Callable[[Sequence[str], dict, float], Any] | None = None,
) -> TTSResult:
    """Synthesize a 16 kHz mono PCM16 WAV with Windows SAPI (Huihui)."""
    text = str(text).strip()
    if not text:
        raise TTSError("cannot synthesize empty text")
    out_path = Path(output_wav)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    runner = command_runner or _default_command_runner
    env = dict(os.environ)
    env.update(
        {
            "QQ_TTS_TEXT_B64": _b64(text),
            "QQ_TTS_VOICE_B64": _b64(voice),
            "QQ_TTS_OUT": str(out_path),
            "QQ_TTS_RATE": str(max(-10, min(10, int(rate)))),
            "QQ_TTS_VOLUME": str(max(0, min(100, int(volume)))),
        }
    )
    powershell = shutil.which("powershell") or "powershell.exe"
    cmd = [
        powershell,
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-Command",
        SAPI_SCRIPT,
    ]
    t0 = time.perf_counter()
    try:
        proc = runner(cmd, env, timeout_s)
    except subprocess.TimeoutExpired as exc:
        raise TTSError(f"SAPI synthesis timed out after {timeout_s}s") from exc
    latency_ms = (time.perf_counter() - t0) * 1000.0
    returncode = getattr(proc, "returncode", 1)
    if returncode != 0:
        stderr = str(getattr(proc, "stderr", "") or "").strip()
        raise TTSError(f"SAPI synthesis failed (rc={returncode}): {stderr[-400:]}")
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise TTSError(f"SAPI produced no WAV file: {out_path}")
    try:
        audio = load_audio(out_path, target_sample_rate=None)
    except Exception as exc:
        raise TTSError(f"SAPI WAV is unreadable: {exc}") from exc
    return TTSResult(
        path=str(out_path),
        text=text,
        engine="sapi",
        voice=voice,
        sample_rate=audio.sample_rate,
        duration_s=round(audio.duration_s, 4),
        size_bytes=out_path.stat().st_size,
        latency_ms=round(latency_ms, 3),
    )


# ---------------------------------------------------------------------------
# edge-tts synthesis (offline cache generation only)
# ---------------------------------------------------------------------------

def _default_edge_synth(text: str, out_path: Path, voice: str, rate: str) -> None:
    try:
        import edge_tts
    except Exception as exc:  # pragma: no cover - depends on environment
        raise TTSError(
            "edge-tts is not installed; run: uv pip install --python "
            ".venv/Scripts/python.exe -r requirements-voice.txt"
        ) from exc

    async def _run() -> None:
        communicate = edge_tts.Communicate(text, voice, rate=rate)
        await communicate.save(str(out_path))

    asyncio.run(_run())


def synthesize_edge_tts(
    text: str,
    output_wav: str | Path,
    *,
    voice: str = VOICE_EDGE_ZH,
    rate: str = "+0%",
    timeout_s: float = 60.0,
    synth_fn: Callable[[str, Path, str, str], None] | None = None,
    converter: Callable[[Path, Path], None] | None = None,
) -> TTSResult:
    """Generate audio with edge-tts and convert it to a local 16 kHz WAV.

    edge-tts requires network access and is intended only for pre-generating
    the offline phrase bank / probe fixtures. ``synth_fn`` and ``converter``
    are injectable for unit tests.
    """
    text = str(text).strip()
    if not text:
        raise TTSError("cannot synthesize empty text")
    out_path = Path(output_wav)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    raw_path = out_path.with_suffix(".mp3")
    generator = synth_fn or _default_edge_synth
    t0 = time.perf_counter()
    try:
        generator(text, raw_path, voice, rate)
    except TTSError:
        raise
    except Exception as exc:
        raise TTSError(f"edge-tts synthesis failed: {exc}") from exc
    if not raw_path.is_file() or raw_path.stat().st_size == 0:
        raise TTSError(f"edge-tts produced no audio: {raw_path}")
    if converter is None:
        try:
            audio = load_audio(raw_path, target_sample_rate=TARGET_SAMPLE_RATE)
            write_wav(out_path, audio.samples, TARGET_SAMPLE_RATE)
        except Exception as exc:
            raise TTSError(f"edge-tts conversion to WAV failed: {exc}") from exc
    else:
        try:
            converter(raw_path, out_path)
        except Exception as exc:
            raise TTSError(f"edge-tts conversion to WAV failed: {exc}") from exc
    latency_ms = (time.perf_counter() - t0) * 1000.0
    if not out_path.is_file() or out_path.stat().st_size == 0:
        raise TTSError(f"edge-tts conversion produced no WAV: {out_path}")
    try:
        audio = load_audio(out_path, target_sample_rate=None)
    except Exception as exc:
        raise TTSError(f"edge-tts WAV is unreadable: {exc}") from exc
    return TTSResult(
        path=str(out_path),
        text=text,
        engine="edge-tts",
        voice=voice,
        sample_rate=audio.sample_rate,
        duration_s=round(audio.duration_s, 4),
        size_bytes=out_path.stat().st_size,
        latency_ms=round(latency_ms, 3),
        raw_path=str(raw_path),
    )


# ---------------------------------------------------------------------------
# Playback backends
# ---------------------------------------------------------------------------

class Player(Protocol):
    name: str

    def play(self, path: Path) -> None: ...

    def stop(self) -> None: ...


class NullPlayer:
    """Records playback calls without touching an audio device."""

    name = "null"

    def __init__(self) -> None:
        self.played: list[Path] = []
        self.stop_calls: int = 0

    def play(self, path: Path) -> None:
        self.played.append(Path(path))

    def stop(self) -> None:
        self.stop_calls += 1


class WinsoundPlayer:
    """Non-blocking Windows WAV playback via ``winsound.PlaySound``."""

    name = "winsound"

    def __init__(self, winsound_module: Any = None) -> None:
        if winsound_module is None:
            import winsound  # Windows-only; imported lazily

            winsound_module = winsound
        self._winsound = winsound_module
        self._lock = threading.Lock()
        self._playing = False
        self._last_path: Path | None = None
        self.play_calls = 0
        self.stop_calls = 0

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self._playing

    @property
    def last_path(self) -> Path | None:
        with self._lock:
            return self._last_path

    def play(self, path: Path) -> None:
        p = Path(path)
        if not p.is_file():
            raise TTSError(f"playback file not found: {p}")
        flags = (
            self._winsound.SND_FILENAME
            | self._winsound.SND_ASYNC
            | self._winsound.SND_NODEFAULT
        )
        with self._lock:
            try:
                self._winsound.PlaySound(str(p), flags)
            except Exception as exc:  # fail closed on device errors
                self._playing = False
                raise TTSError(f"winsound playback failed: {exc}") from exc
            self._playing = True
            self._last_path = p
            self.play_calls += 1

    def stop(self) -> None:
        with self._lock:
            self.stop_calls += 1
            try:
                self._winsound.PlaySound(None, 0)
            except Exception as exc:  # report device stop failure
                raise TTSError(f"winsound stop failed: {exc}") from exc
            finally:
                # Never claim playback when the device stop failed.
                self._playing = False


class OptInPlayer:
    """Explicit opt-in gate around a real audio-output player.

    Hardware playback is refused until ``start()`` is called. ``stop()`` always
    delegates to the inner player (safe before start and idempotent) so a
    human stop can always attempt to silence output. ``shutdown()`` stops
    playback and disarms the gate so later playback attempts fail closed.
    """

    def __init__(self, inner: Player) -> None:
        if inner is None:
            raise TTSError("OptInPlayer requires an inner player")
        self._inner = inner
        self._lock = threading.Lock()
        self._armed = False
        self.start_calls = 0
        self.play_calls = 0
        self.stop_calls = 0
        self.rejected_play_calls = 0
        self.last_play_call_ms: float | None = None
        self.last_stop_call_ms: float | None = None

    @property
    def name(self) -> str:
        inner_name = getattr(self._inner, "name", type(self._inner).__name__)
        return f"optin:{inner_name}"

    @property
    def armed(self) -> bool:
        with self._lock:
            return self._armed

    @property
    def is_playing(self) -> bool:
        return bool(getattr(self._inner, "is_playing", False))

    def start(self) -> None:
        """Explicitly opt in to hardware output (idempotent)."""
        with self._lock:
            self.start_calls += 1
            self._armed = True

    def play(self, path: Path) -> None:
        with self._lock:
            if not self._armed:
                self.rejected_play_calls += 1
                raise TTSError(
                    "player is not started; call start() to opt in to audio output"
                )
            t0 = time.perf_counter()
            try:
                self._inner.play(path)
            finally:
                self.last_play_call_ms = round(
                    (time.perf_counter() - t0) * 1000.0, 4
                )
            self.play_calls += 1

    def stop(self) -> None:
        with self._lock:
            self.stop_calls += 1
            t0 = time.perf_counter()
            try:
                self._inner.stop()
            finally:
                self.last_stop_call_ms = round(
                    (time.perf_counter() - t0) * 1000.0, 4
                )

    def shutdown(self) -> None:
        """Stop any playback and disarm the gate (safe to call repeatedly)."""
        with self._lock:
            self._armed = False
            self._inner.stop()


# ---------------------------------------------------------------------------
# Cached phrase bank
# ---------------------------------------------------------------------------

@dataclass
class CacheBuildReport:
    phrases_total: int
    hits: int
    misses: int
    wall_ms: float
    synth_latency_ms: float
    cache_dir: str

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class PreparedPhrase:
    phrase: str
    path: Path
    audio: AudioData
    sample_rate: int
    duration_s: float
    decoded_hit: bool
    prepare_ms: float


@dataclass
class PlaybackResult:
    phrase: str
    path: str
    decoded_hit: bool
    prepare_ms: float
    play_call_ms: float
    total_ms: float
    duration_s: float
    player: str

    def as_dict(self) -> dict:
        return asdict(self)


class CachedPhraseBank:
    """Pre-generated WAV phrase bank with local-only, fail-closed playback."""

    MANIFEST_NAME = "manifest.json"
    VERSION = 1

    def __init__(
        self,
        cache_dir: str | Path,
        *,
        player: Player | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.manifest_path = self.cache_dir / self.MANIFEST_NAME
        self.player = player
        self._lock = threading.RLock()
        self._stop_calls = 0
        self._entries: dict[str, dict] = {}
        self._decoded: dict[str, AudioData] = {}
        self._load_manifest()

    # -- persistence -------------------------------------------------------

    def _load_manifest(self) -> None:
        with self._lock:
            if not self.manifest_path.is_file():
                self._entries = {}
                return
            try:
                raw = json.loads(self.manifest_path.read_text(encoding="utf-8"))
            except Exception as exc:
                raise TTSError(f"invalid phrase-bank manifest: {exc}") from exc
            if not isinstance(raw, dict) or not isinstance(raw.get("phrases"), dict):
                raise TTSError("invalid phrase-bank manifest structure")
            self._entries = dict(raw["phrases"])

    def _save_manifest(self) -> None:
        with self._lock:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": self.VERSION,
                "updated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                "phrases": self._entries,
            }
            tmp = self.manifest_path.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True),
                encoding="utf-8",
            )
            os.replace(tmp, self.manifest_path)

    @staticmethod
    def filename_for(phrase: str) -> str:
        digest = hashlib.sha256(phrase.encode("utf-8")).hexdigest()[:16]
        return f"ph_{digest}.wav"

    # -- slow path: pre-generation ----------------------------------------

    def prepare(
        self,
        phrases: Iterable[str],
        synthesizer: Callable[[str, Path], TTSResult],
        *,
        overwrite: bool = False,
        progress: Callable[[str, bool], None] | None = None,
    ) -> CacheBuildReport:
        """Generate missing phrase WAVs and persist the manifest.

        ``synthesizer(text, output_path) -> TTSResult`` is the slow path and
        may talk to a local TTS engine or a pre-generation service. It is
        never called by ``prepare_playback``/``play_phrase``.
        """
        ordered: list[str] = []
        seen: set[str] = set()
        for phrase in phrases:
            text = str(phrase).strip()
            if text and text not in seen:
                seen.add(text)
                ordered.append(text)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        hits = 0
        misses = 0
        synth_latency_ms = 0.0
        t0 = time.perf_counter()
        dirty = False
        try:
            for text in ordered:
                existing = self.entry_meta(text)
                existing_path = self.get(text)
                if (
                    not overwrite
                    and isinstance(existing, dict)
                    and existing_path is not None
                ):
                    hits += 1
                    if progress:
                        progress(text, True)
                    continue
                final_path = self.cache_dir / self.filename_for(text)
                tmp_path = final_path.with_name(final_path.name + ".tmp.wav")
                if tmp_path.exists():
                    tmp_path.unlink()
                try:
                    result = synthesizer(text, tmp_path)
                    if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
                        raise TTSError(
                            f"synthesizer produced no file for phrase: {text!r}"
                        )
                    audio = load_audio(tmp_path, target_sample_rate=None)
                    os.replace(tmp_path, final_path)
                except Exception:
                    if tmp_path.exists():
                        try:
                            tmp_path.unlink()
                        except OSError:
                            pass
                    raise
                with self._lock:
                    self._entries[text] = {
                        "file": final_path.name,
                        "engine": getattr(result, "engine", "unknown"),
                        "voice": getattr(result, "voice", ""),
                        "sample_rate": audio.sample_rate,
                        "duration_s": round(audio.duration_s, 4),
                        "size_bytes": final_path.stat().st_size,
                        "sha256": hashlib.sha256(final_path.read_bytes()).hexdigest(),
                    }
                    self._decoded.pop(text, None)
                synth_latency_ms += float(getattr(result, "latency_ms", 0.0) or 0.0)
                misses += 1
                dirty = True
                self._save_manifest()
                if progress:
                    progress(text, False)
        finally:
            if dirty:
                self._save_manifest()
        wall_ms = (time.perf_counter() - t0) * 1000.0
        return CacheBuildReport(
            phrases_total=len(ordered),
            hits=hits,
            misses=misses,
            wall_ms=round(wall_ms, 3),
            synth_latency_ms=round(synth_latency_ms, 3),
            cache_dir=str(self.cache_dir),
        )

    # -- hot path: lookup, decode warm-up, playback ------------------------

    @property
    def phrases(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(self._entries.keys())

    def __contains__(self, phrase: str) -> bool:
        return self.get(phrase) is not None

    def get(self, phrase: str) -> Path | None:
        with self._lock:
            entry = self._entries.get(phrase)
            if not isinstance(entry, dict):
                return None
            name = entry.get("file")
            if not isinstance(name, str) or not name:
                return None
            path = self.cache_dir / name
            return path if path.is_file() else None

    def entry_meta(self, phrase: str) -> dict | None:
        with self._lock:
            entry = self._entries.get(phrase)
            return dict(entry) if isinstance(entry, dict) else None

    @property
    def stop_calls(self) -> int:
        """Number of bank-level stop attempts (including failed ones)."""
        with self._lock:
            return self._stop_calls

    def prepare_playback(self, phrase: str) -> PreparedPhrase:
        """Resolve a cached phrase and decode it into memory (no synthesis)."""
        with self._lock:
            t0 = time.perf_counter()
            path = self.get(phrase)
            if path is None:
                raise TTSError(
                    f"phrase not cached: {phrase!r}; hot path refuses synthesis"
                )
            audio = self._decoded.get(phrase)
            decoded_hit = audio is not None
            if audio is None:
                audio = load_audio(path, target_sample_rate=None)
                self._decoded[phrase] = audio
            prepare_ms = (time.perf_counter() - t0) * 1000.0
            return PreparedPhrase(
                phrase=phrase,
                path=path,
                audio=audio,
                sample_rate=audio.sample_rate,
                duration_s=audio.duration_s,
                decoded_hit=decoded_hit,
                prepare_ms=round(prepare_ms, 4),
            )

    def play_phrase(
        self, phrase: str, player: Player | None = None
    ) -> PlaybackResult:
        """Prepare and start non-blocking playback; never synthesizes."""
        with self._lock:
            t0 = time.perf_counter()
            prepared = self.prepare_playback(phrase)
            t1 = time.perf_counter()
            active = player or self.player
            if active is None:
                raise TTSError("no playback player configured")
            try:
                active.play(prepared.path)
            except Exception as exc:
                if isinstance(exc, TTSError):
                    raise
                raise TTSError(f"playback failed: {exc}") from exc
            t2 = time.perf_counter()
            return PlaybackResult(
                phrase=phrase,
                path=str(prepared.path),
                decoded_hit=prepared.decoded_hit,
                prepare_ms=round((t1 - t0) * 1000.0, 4),
                play_call_ms=round((t2 - t1) * 1000.0, 4),
                total_ms=round((t2 - t0) * 1000.0, 4),
                duration_s=round(prepared.duration_s, 4),
                player=getattr(active, "name", type(active).__name__),
            )

    def stop(self, player: Player | None = None) -> float:
        """Stop current playback immediately (human 停/取消/别动 path)."""
        with self._lock:
            self._stop_calls += 1
            active = player or self.player
            if active is None:
                return 0.0
            t0 = time.perf_counter()
            active.stop()
            return round((time.perf_counter() - t0) * 1000.0, 4)
