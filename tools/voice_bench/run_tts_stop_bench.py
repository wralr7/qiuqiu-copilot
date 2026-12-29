"""M4G TTS cache/player stop benchmark (fake + opt-in real speaker).

Two parts, never mixed:

* **fake_player** (always runs): real ``CachedPhraseBank`` built from local
  SAPI-synthesized WAVs in a temporary directory (or synthetic tones when SAPI
  is unavailable), driven through the real ``VoiceRuntime`` with an in-memory
  recording player. Measures stop-path orchestration, queue clearing, cache
  miss and error handling without touching any audio device.
* **real_player** (only with ``--real-audio``): ``OptInPlayer(WinsoundPlayer())``
  explicitly armed, plays synthesized short/long phrases on the Windows default
  output and times the ``PlaySound`` stop API call while a long phrase is
  playing. Only API-call wall times are measured; physical speaker silence and
  human hearing are NOT measured. The player is always stopped/disarmed in a
  ``finally`` block. If SAPI or the speaker is unavailable, the failure is
  recorded and no hardware numbers are invented.

No WAV, audio, manifest or log is written into the repository: all synthesis
output lives in a ``tempfile.TemporaryDirectory`` and is deleted on exit.
"""

from __future__ import annotations

import argparse
import importlib
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

import numpy as np

try:
    from .common import (
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )
except ImportError:
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    from common import (
        RESULTS_DIR,
        environment_summary,
        latency_stats,
        now_iso,
        write_json,
    )

from qiuqiu.runtime.voice_loop import AnnouncementStatus
from qiuqiu.runtime.voice_wiring import wire_cached_voice_runtime
from qiuqiu.speech.audio_io import write_wav
from qiuqiu.speech.tts_engine import (
    VOICE_SAPI_ZH,
    CachedPhraseBank,
    OptInPlayer,
    TTSError,
    TTSResult,
    WinsoundPlayer,
    synthesize_sapi,
)

OUTPUT_JSON = RESULTS_DIR / "tts_stop_bench.json"
SR = 16000
LONG_PHRASE = "这是一段用于测量停止延迟的较长语音提示，请忽略具体内容。"
PHRASES = ["干得漂亮", "请确认口令", "当前只识别不执行", LONG_PHRASE]
WIN_PATH_RE = re.compile(r"[A-Za-z]:\\[^\r\n\"']*")


def _clean_error(value: object) -> str:
    text = str(value)
    home = str(Path.home())
    if home:
        text = text.replace(home, "<home>")
    text = WIN_PATH_RE.sub("<path>", text)
    return text[:300]


def _ms_between(start: float, end: float) -> float:
    return round((end - start) * 1000.0, 4)


class _BenchSink:
    def __init__(self) -> None:
        self.dispatched: list = []
        self.stop_calls = 0

    def dispatch(self, envelope) -> None:
        self.dispatched.append(envelope)

    def stop_all(self) -> None:
        self.stop_calls += 1


class _InspectPlayer:
    """In-memory fake player for the non-hardware part of the benchmark."""

    name = "inspect_fake"

    def __init__(self, *, fail_play: bool = False, fail_stop: bool = False) -> None:
        self._lock = threading.Lock()
        self.fail_play = fail_play
        self.fail_stop = fail_stop
        self.played: list[Path] = []
        self.play_attempts = 0
        self.play_calls = 0
        self.stop_calls = 0
        self.playing = False

    @property
    def is_playing(self) -> bool:
        with self._lock:
            return self.playing

    def play(self, path: Path) -> None:
        with self._lock:
            self.play_attempts += 1
            if self.fail_play:
                raise RuntimeError("fake player play failure")
            self.played.append(Path(path))
            self.play_calls += 1
            self.playing = True

    def stop(self) -> None:
        with self._lock:
            self.stop_calls += 1
            if self.fail_stop:
                raise RuntimeError("fake player stop failure")
            self.playing = False


def _make_sapi_synth(volume: int, timings: dict[str, float]):
    def synth(text: str, out_path: Path) -> TTSResult:
        result = synthesize_sapi(
            text, out_path, voice=VOICE_SAPI_ZH, volume=volume
        )
        timings[text] = float(result.latency_ms)
        return result

    return synth


def _make_tone_synth(timings: dict[str, float]):
    def synth(text: str, out_path: Path) -> TTSResult:
        t0 = time.perf_counter()
        seconds = min(3.0, max(0.4, 0.3 + 0.06 * len(text)))
        t = np.arange(int(SR * seconds), dtype=np.float32) / float(SR)
        write_wav(out_path, 0.2 * np.sin(2 * np.pi * 440.0 * t), SR)
        timings[text] = _ms_between(t0, time.perf_counter())
        return TTSResult(
            path=str(out_path),
            text=text,
            engine="synthetic_tone",
            voice="none",
            sample_rate=SR,
            duration_s=round(seconds, 3),
            size_bytes=out_path.stat().st_size,
            latency_ms=timings[text],
        )

    return synth


def _probe_environment() -> dict:
    info: dict = {
        "winsound_available": False,
        "sounddevice_available": False,
        "output_device_count": None,
        "default_output_name": None,
    }
    try:
        importlib.import_module("winsound")
        info["winsound_available"] = True
    except Exception as exc:  # noqa: BLE001 - probe only
        info["winsound_error"] = _clean_error(exc)
    try:
        sd = importlib.import_module("sounddevice")
        info["sounddevice_available"] = True
        devices = sd.query_devices()
        outputs = [
            d for d in devices if int(d.get("max_output_channels", 0) or 0) > 0
        ]
        info["output_device_count"] = len(outputs)
        default = sd.default.device
        try:
            out_index = default[1]
        except Exception:  # noqa: BLE001 - some sounddevice builds differ
            out_index = None
        if isinstance(out_index, int) and out_index >= 0:
            info["default_output_index"] = out_index
            device = sd.query_devices(out_index)
            if isinstance(device, dict):
                name = str(device.get("name", ""))
                info["default_output_name"] = name[:80] or None
    except Exception as exc:  # noqa: BLE001 - probe only
        info["sounddevice_error"] = _clean_error(exc)
    return info


def _fake_scenarios(cache_dir: Path) -> dict:
    player = _InspectPlayer()
    sink = _BenchSink()
    wired = wire_cached_voice_runtime(
        cache_dir=cache_dir,
        sink=sink,
        player=player,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    runtime = wired.runtime
    result: dict = {}

    # 1) playing phrase -> stop
    announce = runtime.announce("干得漂亮", 0)
    playing_before = player.is_playing
    plays_before = player.play_calls
    t0 = time.perf_counter()
    stop = runtime.handle_transcript("停", 100)
    stop_ms = _ms_between(t0, time.perf_counter())
    plays_after_stop = player.play_calls
    flush_after = runtime.flush_announcements(10_000)
    result["single_play_then_stop"] = {
        "announcement_status": announce.status.value,
        "played": announce.played,
        "player_playing_before_stop": playing_before,
        "stop_action": stop.action.value,
        "sink_stopped": stop.sink_stopped,
        "tts_stopped": stop.tts_stopped,
        "errors": [_clean_error(e) for e in stop.errors],
        "player_stop_calls": player.stop_calls,
        "player_playing_after_stop": player.is_playing,
        "play_calls_at_stop": plays_before,
        "play_calls_after_stop": plays_after_stop,
        "flush_after_stop_count": len(flush_after),
        "play_calls_after_flush": player.play_calls,
        "runtime_stop_path_ms": stop_ms,
        "pending_after_stop": runtime.pending_count,
    }

    # 2) two queued announcements -> stop clears both, neither plays
    first = runtime.enqueue_announcement("请确认口令", 1000)
    second = runtime.enqueue_announcement("当前只识别不执行", 1020)
    queued_before = runtime.pending_count
    plays_before = player.play_calls
    t0 = time.perf_counter()
    stop2 = runtime.handle_transcript("停", 1100)
    stop2_ms = _ms_between(t0, time.perf_counter())
    flush2 = runtime.flush_announcements(20_000)
    result["queued_two_then_stop"] = {
        "enqueue_statuses": [first.status.value, second.status.value],
        "queued_before_stop": queued_before,
        "queue_cleared": stop2.queue_cleared,
        "pending_after_stop": runtime.pending_count,
        "tts_stopped": stop2.tts_stopped,
        "sink_stopped": stop2.sink_stopped,
        "player_stop_calls": player.stop_calls,
        "play_calls_before_stop": plays_before,
        "play_calls_after_stop": player.play_calls,
        "play_calls_delta": player.play_calls - plays_before,
        "flush_after_stop_count": len(flush2),
        "play_calls_after_flush": player.play_calls,
        "runtime_stop_path_ms": stop2_ms,
    }

    # 3) cache miss stays fail-closed
    plays_before = player.play_calls
    miss = runtime.announce("未缓存的提示音__m4g__", 21_000)
    direct_error = None
    try:
        wired.bank.play_phrase("未缓存的提示音__m4g__")
    except TTSError as exc:
        direct_error = _clean_error(exc)
    result["cache_miss"] = {
        "announcement_status": miss.status.value,
        "cache_hit": miss.cache_hit,
        "played": miss.played,
        "queued": miss.queued,
        "player_play_calls_delta": player.play_calls - plays_before,
        "bank_direct_error": direct_error,
        "fail_closed": (
            miss.status is AnnouncementStatus.CACHE_MISS
            and player.play_calls == plays_before
            and direct_error is not None
        ),
    }

    # 4) player play error is recorded and fail-closed
    bad_play = _InspectPlayer(fail_play=True)
    wired_bad = wire_cached_voice_runtime(
        cache_dir=cache_dir,
        sink=_BenchSink(),
        player=bad_play,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    err_ann = wired_bad.runtime.announce("干得漂亮", 0)
    err_stop = wired_bad.runtime.handle_transcript("停", 100)
    result["playback_error"] = {
        "announcement_status": err_ann.status.value,
        "played": err_ann.played,
        "error": _clean_error(err_ann.error) if err_ann.error else None,
        "player_play_calls": bad_play.play_calls,
        "player_play_attempts": bad_play.play_attempts,
        "stop_after_error_ok": bool(
            err_stop.tts_stopped
            and err_stop.sink_stopped
            and bad_play.stop_calls == 1
        ),
    }

    # 5) player stop error is recorded while sink stop and queue clear happen
    bad_stop = _InspectPlayer(fail_stop=True)
    wired_bad_stop = wire_cached_voice_runtime(
        cache_dir=cache_dir,
        sink=_BenchSink(),
        player=bad_stop,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    wired_bad_stop.runtime.announce("干得漂亮", 0)
    error_stop = wired_bad_stop.runtime.handle_transcript("停", 100)
    result["stop_error"] = {
        "action": error_stop.action.value,
        "sink_stopped": error_stop.sink_stopped,
        "tts_stopped": error_stop.tts_stopped,
        "errors": [_clean_error(e) for e in error_stop.errors],
        "pending_after_stop": wired_bad_stop.runtime.pending_count,
        "fail_closed": bool(
            (not error_stop.tts_stopped)
            and error_stop.sink_stopped
            and error_stop.errors
        ),
    }

    # 6) repeated stop is idempotent
    plays_before = player.play_calls
    s1 = runtime.handle_transcript("停", 30_000)
    s2 = runtime.handle_transcript("停", 30_100)
    result["repeated_stop"] = {
        "actions": [s1.action.value, s2.action.value],
        "tts_stopped": [s1.tts_stopped, s2.tts_stopped],
        "sink_stopped": [s1.sink_stopped, s2.sink_stopped],
        "stop_calls_after": player.stop_calls,
        "play_calls_after": player.play_calls,
        "play_calls_delta": player.play_calls - plays_before,
    }
    return result


def _real_scenarios(cache_dir: Path, *, trials: int, delay_s: float) -> dict:
    inner = WinsoundPlayer()
    gate = OptInPlayer(inner)
    wired = wire_cached_voice_runtime(
        cache_dir=cache_dir,
        sink=_BenchSink(),
        player=gate,
        cooldown_ms=0,
        min_interval_ms=0,
    )
    runtime = wired.runtime
    bank = wired.bank
    result: dict = {
        "used": False,
        "player": "OptInPlayer(WinsoundPlayer)",
        "error": None,
    }
    clock = [0]

    def tick(step: int = 100) -> int:
        clock[0] += step
        return clock[0]

    try:
        blocked = runtime.announce("干得漂亮", tick())
        result["unarmed_fail_closed"] = {
            "status": blocked.status.value,
            "played": blocked.played,
            "inner_play_calls": inner.play_calls,
            "rejected_by_gate": gate.rejected_play_calls,
            "ok": bool(
                blocked.status is AnnouncementStatus.PLAYBACK_ERROR
                and inner.play_calls == 0
            ),
        }

        wired.arm_player()
        bank.prepare_playback("干得漂亮")
        bank.prepare_playback(LONG_PHRASE)

        short_play = bank.play_phrase("干得漂亮")
        playing_after_play = gate.is_playing
        time.sleep(0.1)
        bank_stop_ms = bank.stop(gate)
        result["short_phrase_play"] = {
            "phrase": "干得漂亮",
            "prepare_ms": short_play.prepare_ms,
            "play_call_ms": short_play.play_call_ms,
            "player_playing_after_play": playing_after_play,
            "bank_stop_ms": bank_stop_ms,
            "winsound_stop_api_ms": gate.last_stop_call_ms,
            "player_playing_after_stop": gate.is_playing,
        }

        rows: list[dict] = []
        for index in range(trials):
            play = bank.play_phrase(LONG_PHRASE)
            time.sleep(delay_s)
            playing_before = gate.is_playing
            plays_before = inner.play_calls
            t0 = time.perf_counter()
            stop = runtime.handle_transcript("停", tick())
            runtime_stop_ms = _ms_between(t0, time.perf_counter())
            rows.append(
                {
                    "trial": index + 1,
                    "play_call_ms": play.play_call_ms,
                    "player_playing_before_stop": playing_before,
                    "runtime_stop_path_ms": runtime_stop_ms,
                    "winsound_stop_api_ms": gate.last_stop_call_ms,
                    "tts_stopped": stop.tts_stopped,
                    "sink_stopped": stop.sink_stopped,
                    "queue_cleared": stop.queue_cleared,
                    "player_playing_after_stop": gate.is_playing,
                    "play_calls_during_stop": inner.play_calls - plays_before,
                    "pending_after_stop": runtime.pending_count,
                }
            )
            if gate.is_playing:
                gate.stop()

        ok_rows = [
            row
            for row in rows
            if row["tts_stopped"] and not row["player_playing_after_stop"]
        ]
        result["trials"] = rows
        result["stop_while_playing"] = {
            "trials": len(rows),
            "trials_stopped": len(ok_rows),
            "winsound_stop_api_ms": latency_stats(
                [
                    float(row["winsound_stop_api_ms"])
                    for row in ok_rows
                    if row["winsound_stop_api_ms"] is not None
                ]
            ),
            "runtime_stop_path_ms": latency_stats(
                [float(row["runtime_stop_path_ms"]) for row in ok_rows]
            ),
            "play_call_ms": latency_stats(
                [float(row["play_call_ms"]) for row in ok_rows]
            ),
            "all_playing_false_after_stop": all(
                not row["player_playing_after_stop"] for row in rows
            ),
            "play_calls_during_stop_total": sum(
                int(row["play_calls_during_stop"]) for row in rows
            ),
            "queue_residue_after_stop": sum(
                int(row["pending_after_stop"]) for row in rows
            ),
        }

        first = runtime.enqueue_announcement("请确认口令", tick())
        second = runtime.enqueue_announcement("当前只识别不执行", tick(10))
        flushed = runtime.flush_announcements(tick(), max_items=1)
        time.sleep(delay_s)
        plays_before = inner.play_calls
        playing_before = gate.is_playing
        stop_q = runtime.handle_transcript("停", tick())
        flush_after = runtime.flush_announcements(tick(1000))
        result["queued_two_then_stop"] = {
            "enqueue_statuses": [first.status.value, second.status.value],
            "flushed_first_status": flushed[0].status.value if flushed else None,
            "playing_before_stop": playing_before,
            "queue_cleared": stop_q.queue_cleared,
            "pending_after_stop": runtime.pending_count,
            "tts_stopped": stop_q.tts_stopped,
            "player_playing_after_stop": gate.is_playing,
            "flush_after_stop_count": len(flush_after),
            "play_calls_after_stop": inner.play_calls - plays_before,
        }
    except Exception as exc:  # noqa: BLE001 - record honest device failure
        result["error"] = _clean_error(exc)
        result["used"] = False
    finally:
        try:
            wired.shutdown_player()
        except Exception as exc:  # noqa: BLE001 - keep cleanup honest
            result["shutdown_error"] = _clean_error(exc)
        result["shutdown"] = {
            "armed_after": gate.armed,
            "playing_after": gate.is_playing,
            "inner_stop_calls": inner.stop_calls,
        }
        result["silence_restored"] = bool(
            gate.is_playing is False and gate.armed is False
        )
        if result.get("error") is None:
            result["used"] = True

    if result["used"]:
        before_plays = inner.play_calls
        try:
            bank.play_phrase("干得漂亮")
            blocked_after = False
        except TTSError:
            blocked_after = True
        result["post_shutdown_play_blocked"] = bool(
            blocked_after and inner.play_calls == before_plays
        )
    return result


def run(
    *,
    real_audio: bool = False,
    trials: int = 5,
    volume: int = 60,
    delay_s: float = 0.15,
    output: Path = OUTPUT_JSON,
) -> dict:
    trials = max(trials, 1)
    probe = _probe_environment()
    with tempfile.TemporaryDirectory(prefix="m4g_tts_") as tmp:
        temp_root = Path(tmp)
        cache_dir = temp_root / "bank"
        sapi_timings: dict[str, float] = {}
        sapi_error: str | None = None
        engine = "sapi"
        try:
            bank = CachedPhraseBank(cache_dir)
            build = bank.prepare(PHRASES, _make_sapi_synth(volume, sapi_timings))
            probe["sapi_available"] = True
        except Exception as exc:  # noqa: BLE001 - fallback to synthetic tones
            sapi_error = _clean_error(exc)
            engine = "synthetic_tone"
            cache_dir = temp_root / "bank_tone"
            sapi_timings = {}
            bank = CachedPhraseBank(cache_dir)
            build = bank.prepare(PHRASES, _make_tone_synth(sapi_timings))
            probe["sapi_available"] = False
        probe["sapi_error"] = sapi_error

        cold: list[float] = []
        warm: list[float] = []
        for phrase in PHRASES:
            cold.append(bank.prepare_playback(phrase).prepare_ms)
            warm.append(bank.prepare_playback(phrase).prepare_ms)
        t0 = time.perf_counter()
        CachedPhraseBank(cache_dir)
        reload_ms = _ms_between(t0, time.perf_counter())

        tts_cache = {
            "engine": engine,
            "phrases": list(PHRASES),
            "build": {
                "hits": build.hits,
                "misses": build.misses,
                "wall_ms": round(build.wall_ms, 3),
                "synth_latency_ms": round(build.synth_latency_ms, 3),
            },
            "synthesis_ms": latency_stats(list(sapi_timings.values())),
            "manifest_reload_ms": reload_ms,
            "prepare_cold_ms": latency_stats(cold),
            "prepare_warm_ms": latency_stats(warm),
        }

        fake_result = _fake_scenarios(cache_dir)

        probe["real_audio_requested"] = bool(real_audio)
        probe["real_audio_attempted"] = False
        if real_audio and probe.get("winsound_available"):
            probe["real_audio_attempted"] = True
            real_result = _real_scenarios(
                cache_dir, trials=trials, delay_s=delay_s
            )
        elif real_audio:
            real_result = {
                "used": False,
                "error": "winsound unavailable; real playback skipped",
            }
        else:
            real_result = {
                "used": False,
                "error": (
                    "real audio not requested; pass --real-audio to opt in "
                    "(no hardware touched)"
                ),
            }
        probe["real_audio_used"] = bool(real_result.get("used"))
        probe["real_audio_error"] = real_result.get("error")

        data = {
            "bench": "m4g_tts_playback_stop",
            "milestone": "M4G",
            "generated_at": now_iso(),
            "environment": environment_summary(),
            "real_microphone_verified": False,
            "human_hearing_verified": False,
            "notice": (
                "Synthetic SAPI/tone phrases; fake-player section uses an "
                "in-memory player, real-player section is opt-in and reports "
                "only PlaySound API call wall times (not physical silence or "
                "human hearing). Real microphone remains unverified."
            ),
            "config": {
                "phrases": list(PHRASES),
                "volume": volume,
                "real_audio_requested": bool(real_audio),
                "real_audio_trials": trials,
                "stop_while_playing_delay_ms": round(delay_s * 1000.0, 1),
            },
            "probe": probe,
            "tts_cache": tts_cache,
            "fake_player": fake_result,
            "real_player": real_result,
        }
        write_json(output, data)
    return data


def _print_summary(data: dict) -> None:
    probe = data["probe"]
    cache = data["tts_cache"]
    print(
        "Probe: winsound="
        f"{probe.get('winsound_available')} sounddevice="
        f"{probe.get('sounddevice_available')} outputs="
        f"{probe.get('output_device_count')} sapi={probe.get('sapi_available')} "
        f"real_used={probe.get('real_audio_used')}"
    )
    print(
        f"TTS cache ({cache['engine']}): synth p50="
        f"{cache['synthesis_ms'].get('p50_ms')}ms wall="
        f"{cache['build']['wall_ms']}ms prepare_cold_p50="
        f"{cache['prepare_cold_ms'].get('p50_ms')}ms "
        f"prepare_warm_p50={cache['prepare_warm_ms'].get('p50_ms')}ms"
    )
    fake = data["fake_player"]
    print(
        "Fake player: single_stop_ok="
        f"{fake['single_play_then_stop']['tts_stopped']} "
        f"playing_after={fake['single_play_then_stop']['player_playing_after_stop']} "
        f"queued_cleared={fake['queued_two_then_stop']['queue_cleared']} "
        f"plays_after_stop_delta={fake['queued_two_then_stop']['play_calls_delta']} "
        f"cache_miss_fail_closed={fake['cache_miss']['fail_closed']} "
        f"stop_error_fail_closed={fake['stop_error']['fail_closed']}"
    )
    real = data["real_player"]
    if real.get("used"):
        stats = real["stop_while_playing"]
        print(
            "Real player (opt-in): "
            f"trials={stats['trials_stopped']}/{stats['trials']} "
            f"winsound_stop_api_ms p50={stats['winsound_stop_api_ms'].get('p50_ms')} "
            f"p95={stats['winsound_stop_api_ms'].get('p95_ms')} "
            f"runtime_stop_path_ms p50={stats['runtime_stop_path_ms'].get('p50_ms')} "
            f"p95={stats['runtime_stop_path_ms'].get('p95_ms')} "
            f"playing_false_after={stats['all_playing_false_after_stop']} "
            f"queue_residue={stats['queue_residue_after_stop']} "
            f"silence_restored={real.get('silence_restored')}"
        )
    else:
        print(f"Real player not used: {real.get('error')}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--real-audio",
        action="store_true",
        help="opt in to audible Windows PlaySound playback/stop measurement",
    )
    parser.add_argument("--trials", type=int, default=5)
    parser.add_argument("--volume", type=int, default=60)
    parser.add_argument("--delay-ms", type=float, default=150.0)
    parser.add_argument("--output", type=Path, default=OUTPUT_JSON)
    args = parser.parse_args(argv)
    data = run(
        real_audio=args.real_audio,
        trials=args.trials,
        volume=args.volume,
        delay_s=max(0.0, args.delay_ms / 1000.0),
        output=args.output,
    )
    _print_summary(data)
    print(f"wrote {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
