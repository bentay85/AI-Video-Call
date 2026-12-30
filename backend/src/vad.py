"""Silero VAD without torch (R-12).

The pip `silero-vad` package hard-requires torch, so the Setup page fetches the
official `silero_vad.onnx` (requirements.json) and we drive it through the
ONNX Runtime we already ship for Kokoro, on the graphics card like Kokoro.

The model and the code ported below: Copyright (c) 2020-present Silero Team,
MIT License, https://github.com/snakers4/silero-vad/blob/v6.3/LICENSE

Contains:
  * OnnxVad        - numpy port of silero_vad.utils_vad.OnnxWrapper
  * VADIterator    - streaming start/end events, ported from utils_vad
  * UtteranceTracker - mic-chunk gating state machine (preroll, barge-in,
                       silence filters) mirroring the reference app's
                       voice_loop._vad_loop
"""
from __future__ import annotations

import collections
import copy
import logging
import threading
import time
from pathlib import Path
from typing import Callable, Optional

import numpy as np
import onnxruntime as ort

from .engine import open_session
from .paths import DEFAULT_VAD_MODEL

logger = logging.getLogger(__name__)

MIC_SR = 16000
MIC_BLOCK = 512  # samples per VAD window (32 ms at 16 kHz)

# Reference-app tuning constants.
PREROLL_CHUNKS = 8          # ~0.26 s of audio kept before a speech start
MAX_UTTERANCE_S = 15.0      # hard cap on one utterance
SILENCE_PEAK = 0.01         # peak below this = device misconfig, not speech
MIN_SILENCE_MS = 200        # so much silence ends a turn (R-31)
MIN_UTTERANCE_S = 0.3       # shorter captures are ignored
# Speech must last this many windows without a gap (0.19 s) before it counts.
# Measured: a key press fires the VAD for a window or two, the shortest words
# ("no", "hi", "stop") last at least 11.
MIN_SPEECH_WINDOWS = 6
WINDOW_MS = 1000 * MIC_BLOCK / MIC_SR   # 32


class OnnxVad:
    """ONNX-Runtime wrapper for the streaming silero VAD model (numpy port
    of silero_vad.utils_vad.OnnxWrapper; same context/state
    handling). Runs on the GPU, or on the CPU when that fails or
    ONNX_PROVIDER asks for it."""

    def __init__(self, path: Path | str = DEFAULT_VAD_MODEL):
        opts = ort.SessionOptions()
        opts.inter_op_num_threads = 1
        opts.intra_op_num_threads = 1
        opts.log_severity_level = 3   # no warning about one copied node
        self.session, self.device, self.fell_back = open_session(
            Path(path), "Silero", "speech is still noticed in time", opts)
        self.sample_rates = [16000] if "16k" in str(path) else [8000, 16000]
        self.reset_states()
        # The first run on the GPU takes 0.2 s, longer than several windows
        t0 = time.perf_counter()
        self(np.zeros(MIC_BLOCK, np.float32))
        self.reset_states()
        logger.info("Silero ready on the %s, warm-up %.0f ms", self.device,
                    1000 * (time.perf_counter() - t0))

    def fork(self) -> "OnnxVad":
        """For another conversation: the same loaded model, an audio state of
        its own."""
        other = copy.copy(self)
        other.reset_states()
        return other

    def reset_states(self, batch_size: int = 1) -> None:
        self._state = np.zeros((2, batch_size, 128), dtype=np.float32)
        self._context = np.zeros((0,), dtype=np.float32)
        self._last_sr = 0
        self._last_batch_size = 0

    def __call__(self, chunk: np.ndarray, sr: int = MIC_SR) -> float:
        """One 512-sample (16 kHz) float32 mono window -> speech probability."""
        x = np.asarray(chunk, dtype=np.float32)
        if x.ndim == 1:
            x = x[None, :]
        if sr != 16000 and sr % 16000 == 0:
            x = x[:, :: sr // 16000]
            sr = 16000
        if sr not in self.sample_rates:
            raise ValueError(f"supported sampling rates: {self.sample_rates}")
        num_samples = 512 if sr == 16000 else 256
        if x.shape[-1] != num_samples:
            raise ValueError(
                f"window must be {num_samples} samples, got {x.shape[-1]}")
        batch_size = x.shape[0]
        context_size = 64 if sr == 16000 else 32
        if not self._last_batch_size or self._last_sr != sr \
                or self._last_batch_size != batch_size:
            self.reset_states(batch_size)
        if self._context.size == 0:
            self._context = np.zeros((batch_size, context_size),
                                     dtype=np.float32)
        x = np.concatenate([self._context, x], axis=1)
        out, state = self.session.run(
            None, {"input": x, "state": self._state,
                   "sr": np.array(sr, dtype="int64")})
        self._state = state
        self._context = x[:, -context_size:]
        self._last_sr = sr
        self._last_batch_size = batch_size
        return float(out[0][0])


class VADIterator:
    """Streaming speech start/end events over equal-size windows (ported
    from silero_vad.utils_vad.VADIterator, torch-free)."""

    def __init__(self, model: OnnxVad, threshold: float = 0.5,
                 sampling_rate: int = MIC_SR,
                 min_silence_duration_ms: int = MIN_SILENCE_MS,
                 speech_pad_ms: int = 100,
                 neg_threshold: Optional[float] = None):
        self.model = model
        self.sampling_rate = sampling_rate
        self.configure(threshold, min_silence_duration_ms, speech_pad_ms,
                       neg_threshold)
        self.reset_states()

    def configure(self, threshold: float = 0.5,
                  min_silence_duration_ms: int = MIN_SILENCE_MS,
                  speech_pad_ms: int = 100,
                  neg_threshold: Optional[float] = None) -> None:
        """Set the tuning values; safe while streaming (the audio state is
        untouched, the next window uses the new values)."""
        self.threshold = threshold
        self.neg_threshold = (max(threshold - 0.15, 0.01)
                              if neg_threshold is None else neg_threshold)
        self.min_silence_samples = (
            self.sampling_rate * min_silence_duration_ms / 1000)
        self.speech_pad_samples = self.sampling_rate * speech_pad_ms / 1000

    def reset_states(self) -> None:
        self.model.reset_states()
        self.triggered = False
        self.temp_end = 0
        self.current_sample = 0
        self.last_speech_end = 0
        self.prob = 0.0   # of the latest window

    def __call__(self, chunk: np.ndarray) -> Optional[dict]:
        window = len(chunk)
        self.current_sample += window
        prob = self.prob = self.model(chunk, self.sampling_rate)

        if prob >= self.threshold and self.temp_end:
            self.temp_end = 0
        if prob >= self.threshold and not self.triggered:
            self.triggered = True
            start = max(self.last_speech_end,
                        self.current_sample - self.speech_pad_samples - window)
            return {"start": int(start)}
        if prob < self.neg_threshold and self.triggered:
            if not self.temp_end:
                self.temp_end = self.current_sample
            if self.current_sample - self.temp_end < self.min_silence_samples:
                return None
            end = self.temp_end + self.speech_pad_samples - window
            self.temp_end = 0
            self.triggered = False
            self.last_speech_end = end
            return {"end": int(end)}
        return None


# Speech while the avatar speaks must be this loud, measured against the user's
# last turns, or it is the avatar's own voice that the echo canceller left.
BARGE_IN_LEVEL = 0.2


class UtteranceTracker:
    """Gates raw mic chunks into complete utterances.

    Mirrors the reference app's VAD loop: preroll is kept so speech onset is
    not clipped, a quiet-channel peak check rejects misconfigured devices,
    a sound too short to be a word (a key press) changes nothing, speech that
    starts while the assistant is thinking/speaking triggers a barge-in
    callback, and a max-length timer force-closes long rambles.

    Thread contract: call feed() from exactly one thread (the mic/VAD
    thread); read()/write() `state` freely - transitions only ever happen
    inside feed().
    """

    def __init__(self, vad: VADIterator,
                 on_utterance: Callable[[np.ndarray], None],
                 on_barge_in: Callable[[], None],
                 on_level: Callable[[float], None],
                 on_state: Callable[[str], None],
                 initial_state: str = "idle",
                 preroll_chunks: int = PREROLL_CHUNKS,
                 min_utterance_s: float = MIN_UTTERANCE_S,
                 min_speech_windows: int = MIN_SPEECH_WINDOWS,
                 max_utterance_s: float = MAX_UTTERANCE_S,
                 learning: Callable[[], bool] = lambda: False,
                 audible: Callable[[], bool] = lambda: False):
        self.vad = vad
        self._learning = learning    # the echo canceller, the room
        # The first sentences of a reply play while the rest is still made,
        # in the state "thinking"
        self._audible = audible
        self._on_utterance = on_utterance
        self._on_barge_in = on_barge_in
        self._on_level = on_level
        self._on_state = on_state
        self._min_utterance_s = min_utterance_s
        self.state = initial_state
        self._preroll: collections.deque[np.ndarray] = collections.deque(
            maxlen=preroll_chunks)
        self._utterance: list[np.ndarray] = []
        self._in_speech = False      # the VAD fired; maybe only a noise
        self._confirmed = False      # it lasted long enough to be speech
        self.configure(min_speech_windows, max_utterance_s)
        self._run = 0                # speech windows without a gap
        self._run_level = 0.0        # the loudest of them
        self._over_avatar = False    # it began while the avatar spoke
        self._level = 0.0            # the loudest window of the utterance
        self._levels: collections.deque[float] = collections.deque(maxlen=5)
        self._quiet = 0
        self._noises = 0
        # Wall time the VADIterator fired its last "end" event (0.0 when no
        # utterance has closed yet). The real end of speech is ~min_silence
        # earlier: VADIterator only emits "end" after the probability stayed
        # below neg_threshold for min_silence_duration_ms.
        self.end_detected_at = 0.0

    def configure(self, min_speech_windows: int = MIN_SPEECH_WINDOWS,
                  max_utterance_s: float = MAX_UTTERANCE_S) -> None:
        """Set the tuning values; safe while listening."""
        self._min_run = max(1, min_speech_windows)
        self._max_s = max_utterance_s

    def set_state(self, state: str) -> None:
        """External transition (pipeline events: thinking/speaking/idle)."""
        self._set_state(state)

    @property
    def in_speech(self) -> bool:
        """The user is speaking right now."""
        return self._in_speech and self._confirmed

    @property
    def pausing(self) -> bool:
        """The user is silent within an utterance, which may be its end."""
        return self._in_speech and bool(self.vad.temp_end)

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self._on_state(state)

    def feed(self, chunk: np.ndarray) -> None:
        """Process one MIC_BLOCK-sample float32 mono chunk (mic thread)."""
        level = float(np.sqrt(np.mean(chunk ** 2)))
        self._on_level(min(1.0, level * 8.0))

        if not self._in_speech:
            self._preroll.append(chunk)

        event = self.vad(chunk)
        if event and "start" in event:
            preroll_peak = max((float(np.max(np.abs(c)))
                                for c in self._preroll), default=0.0)
            if preroll_peak < SILENCE_PEAK:
                # A speech "start" on a silent channel means the selected
                # microphone is not actually capturing - reject, and keep
                # rejecting instead of re-triggering every window.
                self.vad.reset_states()
                self._preroll.clear()
                return
            self._in_speech = True
            self._confirmed = False
            self._run, self._level = 0, level
            self._over_avatar = self._avatar_talks()
            self._utterance = list(self._preroll)
            self._confirm(level)
        elif self._in_speech and event and "end" in event:
            if not self._confirmed:
                self._drop_noise()
                return
            self.end_detected_at = time.time()  # Silero 'end' event fired now
            self._finalize()
        elif self._in_speech:
            self._utterance.append(chunk)
            self._level = max(self._level, level)
            if not self._confirmed:
                self._confirm(level)

        if self._in_speech and (
                len(self._utterance) * MIC_BLOCK / MIC_SR > self._max_s):
            logger.info(f"Utterance hit the {self._max_s:.0f}s cap; "
                        "closing it")
            self.end_detected_at = time.time()
            self._finalize()

    def _confirm(self, level: float) -> None:
        """Count the latest window; enough in a row make it speech."""
        if self.vad.prob >= self.vad.threshold:
            self._run_level = max(level, self._run_level if self._run else 0.0)
            self._run += 1
        elif self.vad.prob < self.vad.neg_threshold:
            self._run = 0
            # still only noise: keep no more of it than before any start
            del self._utterance[:-self._preroll.maxlen]
        if self._run < self._min_run or self._is_echo():
            return
        self._confirmed = True
        if self.state in ("thinking", "speaking"):
            self._on_barge_in()
        self._set_state("listening")

    def _avatar_talks(self) -> bool:
        return self.state == "speaking" or self._audible()

    def _is_echo(self) -> bool:
        """Too quiet for the user, while the avatar speaks (R-34)."""
        if not self._over_avatar and not self._avatar_talks():
            return False
        if self._levels:
            usual = float(np.median(self._levels))
            echo = self._run_level < BARGE_IN_LEVEL * usual
        else:
            usual, echo = 0.0, self._learning()
        if echo and self._run == self._min_run:
            self._quiet += 1
            if self._quiet == 1 or self._quiet % 20 == 0:
                logger.info("speech at level %.4f does not interrupt the "
                            "avatar, the user's is %.4f (%d so far)",
                            self._run_level, usual, self._quiet)
        return echo

    def _drop_noise(self) -> None:
        self._in_speech = False
        self._utterance = []
        self._preroll.clear()
        self.vad.reset_states()
        self._noises += 1
        if self._noises == 1 or self._noises % 50 == 0:
            logger.info("%d sound(s) too short to be speech ignored so far",
                        self._noises)

    def _finalize(self) -> None:
        self._in_speech = False
        audio = np.concatenate(self._utterance).astype(np.float32) \
            if self._utterance else np.zeros(0, dtype=np.float32)
        self._utterance = []
        self._preroll.clear()
        self.vad.reset_states()
        if audio.size == 0:
            return
        duration = audio.size / MIC_SR
        peak = float(np.max(np.abs(audio)))
        if duration < self._min_utterance_s or peak < SILENCE_PEAK:
            logger.warning(
                f"Ignoring silent utterance ({duration:.1f}s, peak {peak:.3f}); "
                "check the selected microphone and its level")
            self._set_state("listening")
            return
        logger.info(f"Utterance captured: {duration:.1f}s, peak {peak:.2f}")
        self._levels.append(self._level)
        self._on_utterance(audio)
        self._set_state("thinking")
