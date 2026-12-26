"""Per-turn latency trace.

One TurnTrace per voice/typed turn collects wall-clock marks for every
stage between the end of the user's speech and audible playback (the
Godot client reports its two marks back over the websocket as a
`voice_timing` frame). First write wins for every mark. All timestamps
are `time.time()` on both sides (same machine), so Godot's
`Time.get_unix_time_from_system()` values are directly comparable.
"""
from __future__ import annotations

import logging
import threading
import time

log = logging.getLogger("backend.timing")

ORDER = ("speech_end", "vad_detected", "stt_done", "llm_sent",
         "llm_headers", "llm_first_token", "sentence1_queued",
         "tts_start", "tts_audio_sent", "godot_pcm_rx", "godot_play",
         "audible_est")


class TurnTrace:
    def __init__(self, source: str) -> None:
        self.source = source          # "voice" | "typed"
        self.turn = 0
        self.m: dict[str, float] = {}  # name -> wall seconds
        self._lock = threading.Lock()
        self._reported = False

    def mark(self, name: str, t: float | None = None) -> None:
        with self._lock:
            self.m.setdefault(name, time.time() if t is None else t)

    def report(self, note: str = "") -> None:
        with self._lock:
            if self._reported or not self.m:
                return
            self._reported = True
            base = self.m.get("speech_end", min(self.m.values()))
            parts, prev = [], base
            for name in ORDER:
                if name in self.m:
                    cum = (self.m[name] - base) * 1000.0
                    delta = (self.m[name] - prev) * 1000.0
                    parts.append(f"{name}=+{cum:.0f}ms(Δ{delta:.0f})")
                    prev = self.m[name]
            end = self.m.get("audible_est", self.m.get("godot_play"))
            tail = (f"END-TO-END speech_end->audible = {(end - base) * 1000:.0f} ms"
                    if end else f"INCOMPLETE ({note or 'no playback report'})")
            log.info("TIMING turn=%d src=%s | %s | %s",
                     self.turn, self.source, " | ".join(parts), tail)
