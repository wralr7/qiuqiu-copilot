"""Opt-in wiring from a real cached phrase bank + OS player into voice runtime/service.

Construction never touches the sound device on its own: the default player is
``OptInPlayer(WinsoundPlayer())``, which refuses playback until ``start()`` is
called (``WiredVoice.arm_player()``). Tests and benchmarks can inject fake
players/banks instead. A cache miss still fails closed inside
``VoiceRuntime`` / ``CachedPhraseBank`` and never synthesizes or blocks on the
hot path.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from qiuqiu.runtime.voice_loop import CommandSink, VoiceRuntime
from qiuqiu.runtime.voice_pipeline import (
    Recognizer,
    StreamingVAD,
    VoicePipeline,
)
from qiuqiu.runtime.voice_service import AudioChunkSource, VoiceStreamService
from qiuqiu.speech.intents import IntentParser
from qiuqiu.speech.tts_engine import (
    CachedPhraseBank,
    OptInPlayer,
    Player,
    WinsoundPlayer,
)

__all__ = [
    "WiredVoice",
    "wire_cached_voice_runtime",
    "wire_voice_stream_service",
]


@dataclass(frozen=True)
class WiredVoice:
    """Bundle of a wired runtime with its real phrase bank and player."""

    runtime: VoiceRuntime
    bank: CachedPhraseBank
    player: Player

    def arm_player(self) -> None:
        """Explicitly opt in to the underlying hardware player (if gated)."""
        start = getattr(self.player, "start", None)
        if callable(start):
            start()

    def shutdown_player(self) -> None:
        """Stop playback and disarm the hardware gate (safe to call twice)."""
        shutdown = getattr(self.player, "shutdown", None)
        if callable(shutdown):
            shutdown()
        else:
            self.player.stop()


def wire_cached_voice_runtime(
    *,
    cache_dir: str | Path,
    sink: CommandSink,
    parser: IntentParser | None = None,
    player: Player | None = None,
    **runtime_kwargs: Any,
) -> WiredVoice:
    """Build a ``VoiceRuntime`` backed by a real ``CachedPhraseBank``.

    ``player=None`` creates an unarmed ``OptInPlayer(WinsoundPlayer())``: call
    ``arm_player()`` (or ``player.start()``) before any audible announcement.
    A caller-supplied player is used as-is, which is how tests inject fakes
    and benchmarks pass an already-armed real player.
    """
    active_player: Player = (
        player if player is not None else OptInPlayer(WinsoundPlayer())
    )
    bank = CachedPhraseBank(cache_dir, player=active_player)
    runtime = VoiceRuntime(
        tts_bank=bank,
        sink=sink,
        parser=parser,
        player=active_player,
        **runtime_kwargs,
    )
    return WiredVoice(runtime=runtime, bank=bank, player=active_player)


def wire_voice_stream_service(
    *,
    wired: WiredVoice,
    vad: StreamingVAD,
    asr: Recognizer,
    source: AudioChunkSource,
    pipeline_kwargs: dict[str, Any] | None = None,
    service_kwargs: dict[str, Any] | None = None,
) -> VoiceStreamService:
    """Wire a :class:`WiredVoice` runtime into pipeline + stream service."""
    pipeline = VoicePipeline(
        vad=vad,
        asr=asr,
        runtime=wired.runtime,
        **(pipeline_kwargs or {}),
    )
    return VoiceStreamService(
        pipeline=pipeline,
        source=source,
        **(service_kwargs or {}),
    )
