"""Shared synthesis streaming: one inference lock + the segment frame
sequence every utterance uses, whether it came from a `speak` command or
from a voice turn (R-4/R-5 frame shapes, R-12 reuse).

Kept in its own module so both server.py (async path) and voice.py (worker
threads) can use it without an import cycle.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

from .engine import Engine
from .visemes import (close_when_silent, oculus_visemes_from_timings,
                      visemes_from_timings)

log = logging.getLogger("backend.stream")

# One synthesis at a time (single shared model). A threading.Lock, not an
# asyncio one: the voice pipeline synthesizes in a worker thread while the
# async `speak` path holds it from an executor thread.
INFERENCE_LOCK = threading.Lock()


def segment_header(utterance_id: str, index: int, segment) -> dict:
    def spans(from_timings):
        return close_when_silent(from_timings(segment.timings),
                                 segment.audio, segment.sample_rate)

    return {
        "type": "segment",
        "id": utterance_id,
        "segment": index,
        "sample_rate": segment.sample_rate,
        "duration": round(segment.duration, 6),
        "visemes": spans(visemes_from_timings),
        "oculus": spans(oculus_visemes_from_timings),
    }


def voices_message(names) -> dict:
    """Reply to a 'voices' request (voice picker catalog, R-16)."""
    return {"type": "voices", "list": sorted(names)}


def mic_list_message(devices) -> dict:
    """Reply to a 'mics' request: the input devices the voice pipeline can
    use (R-12 settings). `devices` are src.mic.InputDevice."""
    return {"type": "mics", "list": [
        {"index": d.index, "name": d.name, "default": bool(d.is_default)}
        for d in devices]}


def camera_list_message(cameras) -> dict:
    """Reply to a 'cameras' request (R-28): `cameras` as capture.list_cameras
    returns them."""
    return {"type": "cameras", "list": [
        {"index": index, "name": name} for index, name in cameras]}


def next_or_none(iterator):
    """next() without StopIteration: works across executor boundaries."""
    try:
        return next(iterator)
    except StopIteration:
        return None


def stream_utterance(send_json: Callable[[dict], None],
                     send_bytes: Callable[[bytes], None],
                     engine: Engine, utterance_id: str, text: str | list,
                     voice: str, speed: float = 1.0, lang: Optional[str] = None,
                     cancelled: Optional[Callable[[], bool]] = None,
                     start_index: int = 0,
                     on_audio: Optional[Callable[[int, float], None]] = None,
                     face=None,
                     ) -> tuple[int, float]:
    """Synthesize `text` and emit, per batch: segment header frame then the
    PCM16 binary frame, in order. Blocks; call from a worker thread.

    `text` may be the parts of a sentence with their languages (R-33).

    Segment numbering continues from `start_index` so several texts can
    stream under one utterance id (voice turns synthesize fragment by
    fragment) and the client can still line them up in play order.

    `cancelled` is checked before each fragment is emitted so an aborted
    voice turn stops streaming promptly. `on_audio(index, seconds)` fires
    right after each segment's PCM was handed to the transport (used by
    the per-turn latency trace). `face` (face.Face or None) hears every
    segment after it was sent and streams the face movement by itself (R-7);
    the caller ends the utterance with face.finish. `lang=None` lets the engine derive the
    phonemizer language from the voice id (B-12).
    Returns (segments, audio_seconds);
    segments is 0 when cancelled before anything was emitted.
    """
    gen = engine.stream(text, voice, speed, lang)
    index = start_index
    emitted = 0
    audio_seconds = 0.0
    while True:
        segment = next_or_none(gen)
        if segment is None:
            break
        if cancelled is not None and cancelled():
            log.info("utterance %s cancelled after %d segments",
                     utterance_id, emitted)
            break
        header = segment_header(utterance_id, index, segment)
        audio_seconds += segment.duration
        send_json(header)
        send_bytes(segment.pcm16())
        if on_audio is not None:
            on_audio(index, segment.duration)
        if face is not None:
            face.feed(send_json, utterance_id, segment.audio,
                      segment.sample_rate, index == 0, cancelled)
        index += 1
        emitted += 1
    return emitted, audio_seconds
