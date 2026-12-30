"""Deterministic local voice runtime: transcript -> intent -> safe action/TTS.

This module wires :class:`~qiuqiu.speech.intents.IntentParser`,
:class:`~qiuqiu.speech.asr_engine.LocalASREngine` (optional, injectable) and
:class:`~qiuqiu.speech.tts_engine.CachedPhraseBank` (or any compatible phrase
bank) behind a narrow :class:`CommandSink`.

Safety contract:

* ``stop`` preempts everything: it clears the pending announcement queue,
  calls ``sink.stop_all()`` and ``tts_bank.stop(player)``, attempts both even
  if one raises, and never announces a confirmation or praise phrase.
* Clarification, ambiguity, research-only and non-executable decisions never
  call ``sink.dispatch`` or ``sink.stop_all``; they only output text and may
  play a short cached confirmation/info phrase.
* Only decisions marked ``executable=True`` (and not ``stop``) are turned into
  a :class:`CommandEnvelope` and forwarded to ``CommandSink.dispatch``.
* TTS announcements are cached-only. A cache miss fails closed without
  synthesis, network or LLM calls.
* Per-phrase cooldown, global minimum interval, queued-duplicate detection and
  a bounded queue prevent announcement spam.
* ``report_situation`` is read-only: an optional ``situation_provider`` is
  consulted for the current ``WorldSnapshot`` and M5B's deterministic
  ``SituationReporter`` renders the reply text with the utterance ``now_ms``.
  Missing/failing/invalid providers and M5B fail-closed snapshots yield safe
  read-only Chinese text only; the command never dispatches, never announces
  the generic non-executable phrase, and never calls an LLM or network.

The runtime is synchronous and owns no game input. Routing, announcement and
stop entry points are serialized by an internal ``RLock`` so a service stop
can safely race an announcement; ASR in ``handle_audio``/``handle_audio_file``
runs outside that lock.
"""

from __future__ import annotations

import threading
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Protocol, runtime_checkable

import numpy as np

from qiuqiu.planning.situation_report import (
    SituationReportConfig,
    SituationReporter,
)
from qiuqiu.skills.spec import TechniqueLibrary
from qiuqiu.speech.asr_engine import ASRResult
from qiuqiu.speech.intents import IntentDecision, IntentParser, IntentStatus
from qiuqiu.speech.tts_engine import PlaybackResult, Player
from qiuqiu.world.models import CommandEnvelope, CommandSource, WorldSnapshot

__all__ = [
    "AnnouncementResult",
    "AnnouncementStatus",
    "CommandSink",
    "PhraseBank",
    "VoiceAction",
    "VoiceAnnouncements",
    "VoiceRuntime",
    "VoiceRuntimeError",
    "VoiceRuntimeResult",
]


class VoiceRuntimeError(RuntimeError):
    """Raised for invalid runtime configuration or missing ASR wiring."""


SITUATION_NO_PROVIDER_TEXT = "未接入视觉快照，无法报点。"
SITUATION_NO_SNAPSHOT_TEXT = "无可用视觉快照，无法报点。"
SITUATION_PROVIDER_ERROR_TEXT = "视觉快照不可用，无法报点。"
SITUATION_INVALID_SNAPSHOT_TEXT = "视觉快照无效，无法报点。"
SITUATION_REPORT_ERROR_TEXT = "无法生成局势播报，请稍后再试。"


@runtime_checkable
class CommandSink(Protocol):
    """Narrow action boundary. Implementations must make ``stop_all`` idempotent."""

    def dispatch(self, envelope: CommandEnvelope) -> None: ...

    def stop_all(self) -> None: ...


@runtime_checkable
class PhraseBank(Protocol):
    """Subset of ``CachedPhraseBank`` used by the voice hot path."""

    def get(self, phrase: str) -> Path | None: ...

    def play_phrase(
        self, phrase: str, player: Player | None = None
    ) -> PlaybackResult: ...

    def stop(self, player: Player | None = None) -> float: ...


@runtime_checkable
class _ASRLike(Protocol):
    def recognize_samples(
        self, samples: np.ndarray | Sequence[float], sample_rate: int = 16000
    ) -> ASRResult: ...

    def recognize_file(self, path: str | Path) -> ASRResult: ...


class VoiceAction(str, Enum):
    STOP = "stop"
    DISPATCH = "dispatch"
    CLARIFICATION = "clarification"
    INFO = "info"
    IGNORED = "ignored"
    ERROR = "error"


class AnnouncementStatus(str, Enum):
    PLAYED = "played"
    QUEUED = "queued"
    CACHE_MISS = "cache_miss"
    COOLDOWN = "cooldown"
    THROTTLED = "throttled"
    DUPLICATE_QUEUED = "duplicate_queued"
    QUEUE_FULL = "queue_full"
    CLOCK_REGRESSION = "clock_regression"
    PLAYBACK_ERROR = "playback_error"
    EMPTY = "empty"
    NO_PHRASE = "no_phrase"


@dataclass(frozen=True)
class VoiceAnnouncements:
    """Cached phrases used for clarification/info/praise announcements.

    Empty strings disable that announcement category. Phrases must exist in
    the injected phrase bank; misses are fail-closed by design.
    """

    clarification: str = "请确认口令"
    not_executable: str = "当前只识别不执行"
    unknown: str | None = None
    praise: tuple[str, ...] = ("干得漂亮", "配合得好", "好球")


@dataclass(frozen=True)
class AnnouncementResult:
    phrase: str
    status: AnnouncementStatus
    cache_hit: bool
    queued: bool
    played: bool
    reason: str
    playback: PlaybackResult | None = None
    error: str | None = None


@dataclass(frozen=True)
class _QueuedAnnouncement:
    phrase: str
    enqueued_ms: int


@dataclass(frozen=True)
class VoiceRuntimeResult:
    """Immutable outcome of one transcript/audio utterance."""

    action: VoiceAction
    transcript: str
    decision: IntentDecision
    text_response: str | None = None
    announcement: AnnouncementResult | None = None
    envelope: CommandEnvelope | None = None
    queue_cleared: int = 0
    sink_stopped: bool = False
    tts_stopped: bool = False
    errors: tuple[str, ...] = ()
    asr: ASRResult | None = None


def _require_int(name: str, value: object, *, minimum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


class VoiceRuntime:
    """Local, deterministic voice command router with cached TTS feedback."""

    def __init__(
        self,
        *,
        tts_bank: PhraseBank,
        sink: CommandSink,
        parser: IntentParser | None = None,
        player: Player | None = None,
        asr: _ASRLike | None = None,
        techniques: TechniqueLibrary | None = None,
        game_version: str | None = None,
        mode: str | None = None,
        announcements: VoiceAnnouncements | None = None,
        cooldown_ms: int = 2000,
        min_interval_ms: int = 250,
        max_queue: int = 8,
        command_deadline_ms: int = 1500,
        source: CommandSource = CommandSource.VOICE,
        situation_provider: Callable[[], WorldSnapshot | None] | None = None,
        situation_config: SituationReportConfig | None = None,
    ) -> None:
        self._tts_bank = tts_bank
        self._sink = sink
        self._parser = parser or IntentParser()
        self._player = player
        self._asr = asr
        self._techniques = techniques
        self._game_version = game_version
        self._mode = mode
        self._announcements = announcements or VoiceAnnouncements()
        self._cooldown_ms = _require_int("cooldown_ms", cooldown_ms, minimum=0)
        self._min_interval_ms = _require_int(
            "min_interval_ms", min_interval_ms, minimum=0
        )
        self._max_queue = _require_int("max_queue", max_queue, minimum=1)
        self._command_deadline_ms = _require_int(
            "command_deadline_ms", command_deadline_ms, minimum=1
        )
        if not isinstance(source, CommandSource):
            raise TypeError("source must be a CommandSource")
        self._source = source
        if situation_provider is not None and not callable(situation_provider):
            raise TypeError("situation_provider must be callable or None")
        self._situation_provider = situation_provider
        self._situation_reporter = SituationReporter(situation_config)

        # Serializes transcript routing, announcement queue mutations and the
        # stop path across threads (e.g. a service stop racing an announcement).
        self._lock = threading.RLock()
        self._queue: deque[_QueuedAnnouncement] = deque()
        self._last_played_ms: dict[str, int] = {}
        self._last_played_any_ms: int | None = None
        self._praise_index = 0
        self._envelope_seq = 0
        self._stop_count = 0
        self._last_stop_ms: int | None = None

    # -- read-only state ---------------------------------------------------

    @property
    def parser(self) -> IntentParser:
        return self._parser

    @property
    def player(self) -> Player | None:
        return self._player

    @property
    def situation_provider(self) -> Callable[[], WorldSnapshot | None] | None:
        return self._situation_provider

    @property
    def situation_config(self) -> SituationReportConfig:
        return self._situation_reporter.config

    @property
    def pending_announcements(self) -> tuple[str, ...]:
        with self._lock:
            return tuple(item.phrase for item in self._queue)

    @property
    def pending_count(self) -> int:
        with self._lock:
            return len(self._queue)

    @property
    def stop_count(self) -> int:
        with self._lock:
            return self._stop_count

    @property
    def last_stop_ms(self) -> int | None:
        with self._lock:
            return self._last_stop_ms

    # -- validation --------------------------------------------------------

    @staticmethod
    def _validate_now_ms(now_ms: int) -> int:
        return _require_int("now_ms", now_ms, minimum=0)

    # -- public entry points ----------------------------------------------

    def handle_transcript(self, text: str, now_ms: int) -> VoiceRuntimeResult:
        """Parse and route one transcript. Never synthesizes or calls an LLM."""
        with self._lock:
            return self._handle_text(text, now_ms, asr_result=None)

    def handle_audio(
        self,
        samples: np.ndarray | Sequence[float],
        sample_rate: int,
        now_ms: int,
    ) -> VoiceRuntimeResult:
        """Recognize audio samples with the injected ASR then route the text."""
        if self._asr is None:
            raise VoiceRuntimeError("no ASR engine configured")
        self._validate_now_ms(now_ms)
        # ASR runs outside the runtime lock so a concurrent stop is not blocked
        # by slow recognition; routing itself is serialized.
        asr_result = self._asr.recognize_samples(samples, sample_rate)
        with self._lock:
            return self._handle_text(asr_result.text, now_ms, asr_result=asr_result)

    def handle_audio_file(self, path: str | Path, now_ms: int) -> VoiceRuntimeResult:
        """Recognize an audio file with the injected ASR then route the text."""
        if self._asr is None:
            raise VoiceRuntimeError("no ASR engine configured")
        self._validate_now_ms(now_ms)
        asr_result = self._asr.recognize_file(path)
        with self._lock:
            return self._handle_text(asr_result.text, now_ms, asr_result=asr_result)

    def _handle_text(
        self,
        text: str,
        now_ms: int,
        *,
        asr_result: ASRResult | None,
    ) -> VoiceRuntimeResult:
        now = self._validate_now_ms(now_ms)
        raw_text = text if isinstance(text, str) else ""
        decision = self._parser.parse(
            raw_text,
            techniques=self._techniques,
            game_version=self._game_version,
            mode=self._mode,
        )

        if decision.is_stop:
            return self._handle_stop(raw_text, decision, now, asr_result)
        if (
            decision.executable
            and decision.status is IntentStatus.MATCHED
            and decision.intent_id is not None
        ):
            return self._handle_dispatch(raw_text, decision, now, asr_result)
        if decision.status is IntentStatus.CLARIFICATION:
            phrase = self._announcements.clarification
            announcement = self._announce(phrase, now, flush=True)
            text_response = (
                decision.response_text
                or decision.confirmation_prompt
                or (phrase or None)
            )
            return VoiceRuntimeResult(
                action=VoiceAction.CLARIFICATION,
                transcript=raw_text,
                decision=decision,
                text_response=text_response,
                announcement=announcement,
                asr=asr_result,
            )
        if decision.status is IntentStatus.MATCHED:
            if decision.intent_id == "report_situation" and not decision.executable:
                return self._handle_situation_report(
                    raw_text, decision, now, asr_result
                )
            # Non-executable matched command: research-only/planned info only.
            phrase = self._announcements.not_executable
            announcement = self._announce(phrase, now, flush=True)
            text_response = decision.response_text or (phrase or None)
            return VoiceRuntimeResult(
                action=VoiceAction.INFO,
                transcript=raw_text,
                decision=decision,
                text_response=text_response,
                announcement=announcement,
                asr=asr_result,
            )

        # IGNORED: unknown, empty or low-confidence input.
        announcement = None
        if self._announcements.unknown:
            announcement = self._announce(self._announcements.unknown, now, flush=True)
        return VoiceRuntimeResult(
            action=VoiceAction.IGNORED,
            transcript=raw_text,
            decision=decision,
            announcement=announcement,
            asr=asr_result,
        )

    # -- situation report (read-only) --------------------------------------

    def _handle_situation_report(
        self,
        raw_text: str,
        decision: IntentDecision,
        now_ms: int,
        asr_result: ASRResult | None,
    ) -> VoiceRuntimeResult:
        """Return M5B text only: no dispatch, no TTS, no generic old phrase."""
        return VoiceRuntimeResult(
            action=VoiceAction.INFO,
            transcript=raw_text,
            decision=decision,
            text_response=self._situation_text(now_ms),
            announcement=None,
            asr=asr_result,
        )

    def _situation_text(self, now_ms: int) -> str:
        provider = self._situation_provider
        if provider is None:
            return SITUATION_NO_PROVIDER_TEXT
        try:
            snapshot = provider()
        except Exception:  # noqa: BLE001 - fail closed, never leak provider errors
            return SITUATION_PROVIDER_ERROR_TEXT
        if snapshot is None:
            return SITUATION_NO_SNAPSHOT_TEXT
        if not isinstance(snapshot, WorldSnapshot):
            return SITUATION_INVALID_SNAPSHOT_TEXT
        try:
            text = self._situation_reporter.report(snapshot, now_ms).text
        except Exception:  # noqa: BLE001 - reporter failure stays read-only
            return SITUATION_REPORT_ERROR_TEXT
        if not isinstance(text, str) or not text.strip():
            return SITUATION_REPORT_ERROR_TEXT
        return text

    # -- stop path ---------------------------------------------------------

    def _handle_stop(
        self,
        raw_text: str,
        decision: IntentDecision,
        now_ms: int,
        asr_result: ASRResult | None,
    ) -> VoiceRuntimeResult:
        cleared = len(self._queue)
        self._queue.clear()
        # A stop resets throttling state so the next deliberate command can be
        # acknowledged; the stop utterance itself never announces anything.
        self._last_played_ms.clear()
        self._last_played_any_ms = None

        errors: list[str] = []
        sink_stopped = False
        tts_stopped = False
        try:
            self._sink.stop_all()
            sink_stopped = True
        except Exception as exc:  # noqa: BLE001 - stop must still stop TTS
            errors.append(f"sink.stop_all: {type(exc).__name__}: {exc}")
        try:
            self._tts_bank.stop(self._player)
            tts_stopped = True
        except Exception as exc:  # noqa: BLE001 - sink was already stopped
            errors.append(f"tts_bank.stop: {type(exc).__name__}: {exc}")

        self._stop_count += 1
        self._last_stop_ms = now_ms
        return VoiceRuntimeResult(
            action=VoiceAction.STOP,
            transcript=raw_text,
            decision=decision,
            queue_cleared=cleared,
            sink_stopped=sink_stopped,
            tts_stopped=tts_stopped,
            errors=tuple(errors),
            asr=asr_result,
        )

    # -- dispatch path -----------------------------------------------------

    def _build_envelope(
        self, decision: IntentDecision, now_ms: int
    ) -> CommandEnvelope:
        if decision.intent_id is None:
            raise VoiceRuntimeError("executable decision has no intent_id")
        self._envelope_seq += 1
        return CommandEnvelope(
            id=f"voice-{now_ms}-{self._envelope_seq}",
            created_at_ms=now_ms,
            raw_text=decision.raw_text,
            normalized_text=decision.normalized_text,
            intent=decision.intent_id,
            target=decision.target or "none",
            confidence=decision.confidence,
            priority=decision.priority,
            deadline_ms=self._command_deadline_ms,
            interruptible=True,
            source=self._source,
            requires_confirmation=decision.requires_confirmation,
            executable=decision.executable,
        )

    def _handle_dispatch(
        self,
        raw_text: str,
        decision: IntentDecision,
        now_ms: int,
        asr_result: ASRResult | None,
    ) -> VoiceRuntimeResult:
        envelope = self._build_envelope(decision, now_ms)
        try:
            self._sink.dispatch(envelope)
        except Exception as exc:  # noqa: BLE001 - release input on dispatch error
            errors = [f"sink.dispatch: {type(exc).__name__}: {exc}"]
            try:
                self._sink.stop_all()
            except Exception as stop_exc:  # noqa: BLE001 - report both failures
                errors.append(
                    f"sink.stop_all: {type(stop_exc).__name__}: {stop_exc}"
                )
            return VoiceRuntimeResult(
                action=VoiceAction.ERROR,
                transcript=raw_text,
                decision=decision,
                envelope=envelope,
                errors=tuple(errors),
                asr=asr_result,
            )
        return VoiceRuntimeResult(
            action=VoiceAction.DISPATCH,
            transcript=raw_text,
            decision=decision,
            envelope=envelope,
            asr=asr_result,
        )

    # -- announcements -----------------------------------------------------

    def announce(
        self, phrase: str, now_ms: int, *, flush: bool = True
    ) -> AnnouncementResult:
        """Announce a pre-generated phrase if allowed by cache/cooldown gates."""
        with self._lock:
            return self._announce(phrase, now_ms, flush=flush)

    def enqueue_announcement(self, phrase: str, now_ms: int) -> AnnouncementResult:
        """Queue a cached phrase without playing it until ``flush_announcements``."""
        with self._lock:
            return self._announce(phrase, now_ms, flush=False)

    def announce_praise(
        self, now_ms: int, phrase: str | None = None
    ) -> AnnouncementResult:
        """Play a cached praise phrase, rotating through the configured list."""
        now = self._validate_now_ms(now_ms)
        with self._lock:
            if phrase is not None:
                return self._announce(phrase, now, flush=True)
            if not self._announcements.praise:
                return AnnouncementResult(
                    phrase="",
                    status=AnnouncementStatus.NO_PHRASE,
                    cache_hit=False,
                    queued=False,
                    played=False,
                    reason="no_praise_phrases",
                )
            chosen = self._announcements.praise[
                self._praise_index % len(self._announcements.praise)
            ]
            self._praise_index += 1
            return self._announce(chosen, now, flush=True)

    def _announce(
        self, phrase: str, now_ms: int, *, flush: bool
    ) -> AnnouncementResult:
        now = self._validate_now_ms(now_ms)
        text = phrase.strip() if isinstance(phrase, str) else ""
        if not text:
            return AnnouncementResult(
                phrase="",
                status=AnnouncementStatus.EMPTY,
                cache_hit=False,
                queued=False,
                played=False,
                reason="empty_phrase",
            )
        if self._tts_bank.get(text) is None:
            # Fail closed: cached playback only, never synthesize or fetch.
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.CACHE_MISS,
                cache_hit=False,
                queued=False,
                played=False,
                reason="not_in_cache",
            )
        last_any = self._last_played_any_ms
        if last_any is not None and now < last_any:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.CLOCK_REGRESSION,
                cache_hit=True,
                queued=False,
                played=False,
                reason="clock_regression",
            )
        last_phrase = self._last_played_ms.get(text)
        if last_phrase is not None and now < last_phrase:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.CLOCK_REGRESSION,
                cache_hit=True,
                queued=False,
                played=False,
                reason="clock_regression",
            )
        if (
            self._min_interval_ms > 0
            and last_any is not None
            and now - last_any < self._min_interval_ms
        ):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.THROTTLED,
                cache_hit=True,
                queued=False,
                played=False,
                reason="min_interval",
            )
        if (
            self._cooldown_ms > 0
            and last_phrase is not None
            and now - last_phrase < self._cooldown_ms
        ):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.COOLDOWN,
                cache_hit=True,
                queued=False,
                played=False,
                reason="phrase_cooldown",
            )
        if any(item.phrase == text for item in self._queue):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.DUPLICATE_QUEUED,
                cache_hit=True,
                queued=False,
                played=False,
                reason="already_queued",
            )
        if len(self._queue) >= self._max_queue:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.QUEUE_FULL,
                cache_hit=True,
                queued=False,
                played=False,
                reason="queue_full",
            )

        self._queue.append(_QueuedAnnouncement(phrase=text, enqueued_ms=now))
        if not flush:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.QUEUED,
                cache_hit=True,
                queued=True,
                played=False,
                reason="queued",
            )
        played = self.flush_announcements(now, max_items=1)
        if played and played[0].phrase == text:
            return played[0]
        if played:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.QUEUED,
                cache_hit=True,
                queued=True,
                played=False,
                reason="queued_behind_older",
            )
        return AnnouncementResult(
            phrase=text,
            status=AnnouncementStatus.QUEUED,
            cache_hit=True,
            queued=True,
            played=False,
            reason="queued_waiting",
        )

    def flush_announcements(
        self, now_ms: int, *, max_items: int | None = None
    ) -> tuple[AnnouncementResult, ...]:
        """Play queued announcements in FIFO order within cooldown/rate limits."""
        with self._lock:
            now = self._validate_now_ms(now_ms)
            if max_items is not None:
                _require_int("max_items", max_items, minimum=0)
            limit = len(self._queue) if max_items is None else max_items
            results: list[AnnouncementResult] = []
            while self._queue and len(results) < limit:
                item = self._queue.popleft()
                results.append(self._play_queued(item, now))
            return tuple(results)

    def _play_queued(
        self, item: _QueuedAnnouncement, now_ms: int
    ) -> AnnouncementResult:
        text = item.phrase
        if self._tts_bank.get(text) is None:
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.CACHE_MISS,
                cache_hit=False,
                queued=False,
                played=False,
                reason="not_in_cache",
            )
        last_any = self._last_played_any_ms
        last_phrase = self._last_played_ms.get(text)
        if (
            now_ms < item.enqueued_ms
            or (last_any is not None and now_ms < last_any)
            or (last_phrase is not None and now_ms < last_phrase)
        ):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.CLOCK_REGRESSION,
                cache_hit=True,
                queued=False,
                played=False,
                reason="clock_regression",
            )
        if (
            self._min_interval_ms > 0
            and last_any is not None
            and now_ms - last_any < self._min_interval_ms
        ):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.THROTTLED,
                cache_hit=True,
                queued=False,
                played=False,
                reason="min_interval",
            )
        if (
            self._cooldown_ms > 0
            and last_phrase is not None
            and now_ms - last_phrase < self._cooldown_ms
        ):
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.COOLDOWN,
                cache_hit=True,
                queued=False,
                played=False,
                reason="phrase_cooldown",
            )
        try:
            playback = self._tts_bank.play_phrase(text, self._player)
        except Exception as exc:  # noqa: BLE001 - fail closed on playback errors
            return AnnouncementResult(
                phrase=text,
                status=AnnouncementStatus.PLAYBACK_ERROR,
                cache_hit=True,
                queued=False,
                played=False,
                reason="playback_error",
                error=str(exc),
            )
        self._last_played_ms[text] = now_ms
        self._last_played_any_ms = now_ms
        return AnnouncementResult(
            phrase=text,
            status=AnnouncementStatus.PLAYED,
            cache_hit=True,
            queued=True,
            played=True,
            reason="played",
            playback=playback,
        )
