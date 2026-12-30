"""Echo cancellation (R-34): takes what the speakers play out of what the
microphone hears, so that the avatar does not interrupt itself.

What the speakers play is recorded from Windows itself (WASAPI loopback), so
it does not matter which program plays it, and WebRTC's echo canceller (AEC3)
finds its delay and the room's echo by itself. Measured with a simulated room
at three volumes: 16 to 29 dB less echo, no more false interruptions, and a
user who talks over the avatar is still understood.
"""
from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import wintypes
from typing import Callable, Optional

import numpy as np

from .vad import MIC_SR

logger = logging.getLogger("backend.echo")

KEPT_S = 2.0
# The recording of the speakers comes in blocks of 10 ms that can be late, so
# the canceller gets the one of this long ago. The echo is always later: it
# still has to go through the sound card, the air and the microphone.
LAG_S = 0.025
JUMP_S = 0.06          # clocks further apart than this are set, not adjusted
SLACK = MIC_SR // 200  # 5 ms: the canceller learns best from a steady delay
LEARNING_S = 3.0       # of sound, until it knows the room
CHECK_EVERY_S = 2.0    # did the default speakers change?


class SpeakerLine:
    """The last seconds of what the speakers played, 16 kHz mono, by time.

    Two sound cards have two clocks: the position follows the arrival times
    a sample at a time instead of drifting away."""

    def __init__(self) -> None:
        self._ring = np.zeros(int(KEPT_S * MIC_SR), np.float32)
        self._lock = threading.Lock()
        self._end = 0            # samples written so far
        self._end_t = None       # when the last of them was played
        self._read = None        # the next sample to hand out
        self._adjust = False

    def write(self, audio: np.ndarray, now: float) -> None:
        with self._lock:
            expected = None if self._end_t is None \
                else self._end_t + len(audio) / MIC_SR
            if expected is None or now - expected > JUMP_S:
                if expected is not None:   # nothing was recorded meanwhile
                    self._put(np.zeros(min(len(self._ring), int(
                        (now - expected) * MIC_SR)), np.float32))
                self._end_t = now
            else:   # smoothed: blocks arrive unevenly
                self._end_t = expected + 0.05 * (now - expected)
            self._put(audio)

    def _put(self, audio: np.ndarray) -> None:
        audio = audio[-len(self._ring):]
        at = (self._end + np.arange(len(audio))) % len(self._ring)
        self._ring[at] = audio
        self._end += len(audio)

    def read(self, count: int, now: float) -> np.ndarray:
        """What was played while the `count` samples up to `now` were heard,
        silence where that is not known."""
        with self._lock:
            if self._end_t is None:
                return np.zeros(count, np.float32)
            want = self._end + int((now - LAG_S - self._end_t) * MIC_SR) - count
            if self._read is None or abs(want - self._read) > JUMP_S * MIC_SR:
                self._read = want
            else:   # one sample per block, once it is worth it
                off = want - self._read
                self._adjust = abs(off) > (0 if self._adjust else SLACK)
                self._read += int(np.sign(off)) if self._adjust else 0
            index = self._read + np.arange(count)
            known = (index < self._end) & (index >= 0) \
                & (index >= self._end - len(self._ring))
            self._read += count
            return np.where(known, self._ring[index % len(self._ring)],
                            0.0).astype(np.float32)


class ToMicRate:
    """Any rate and number of channels -> 16 kHz mono, block by block."""

    def __init__(self, rate: int, channels: int) -> None:
        self.channels = channels
        self._step = rate / MIC_SR
        n = np.arange(-32, 33)
        cut = min(0.45 * MIC_SR / rate, 0.5)
        self._filter = (2 * cut * np.sinc(2 * cut * n)
                        * np.hanning(len(n) + 2)[1:-1]).astype(np.float32)
        self._tail = np.zeros(len(n) - 1, np.float32)
        self._last = 0.0
        self._at = 0.0     # of the next output sample; -1 is _last

    def __call__(self, data: bytes) -> np.ndarray:
        mono = np.frombuffer(data, np.float32).reshape(
            -1, self.channels).mean(axis=1)
        joined = np.concatenate([self._tail, mono])
        self._tail = joined[-len(self._tail):]
        low = np.concatenate([[self._last],
                              np.convolve(joined, self._filter, "valid")])
        at = np.arange(self._at, len(low) - 1, self._step)
        self._at = (at[-1] + self._step if len(at) else self._at) \
            - (len(low) - 1)
        self._last = low[-1]
        return np.interp(at, np.arange(len(low)), low).astype(np.float32)


class _WaveOutCaps(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * 32),
                ("dwFormats", wintypes.DWORD), ("wChannels", wintypes.WORD),
                ("wReserved1", wintypes.WORD), ("dwSupport", wintypes.DWORD)]


def windows_outputs() -> tuple:
    """The speakers Windows has now: (names, index of the default one)."""
    if sys.platform != "win32":
        return ()
    winmm = ctypes.WinDLL("winmm")
    names = []
    for i in range(winmm.waveOutGetNumDevs()):
        caps = _WaveOutCaps()
        winmm.waveOutGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps),
                                 ctypes.sizeof(caps))
        names.append(caps.szPname)
    default, flags = wintypes.DWORD(0xFFFFFFFF), wintypes.DWORD()
    winmm.waveOutMessage(ctypes.c_void_p(0xFFFFFFFF), 0x2015,
                         ctypes.byref(default), ctypes.byref(flags))
    return tuple(names), default.value


def open_loopback(speaker: str, on_audio: Callable) -> tuple:
    """Record what `speaker` ("" = the default one) plays ->
    (its name, a function that stops it). on_audio(16 kHz mono)."""
    import pyaudiowpatch as pa
    audio = pa.PyAudio()
    try:
        device = None
        if speaker:
            device = next((d for d in audio.get_loopback_device_info_generator()
                           if d["name"].startswith(speaker)), None)
            if device is None:
                logger.warning("speakers %r cannot be recorded, using the "
                               "default ones", speaker)
        device = device or audio.get_default_wasapi_loopback()
        rate = int(device["defaultSampleRate"])
        convert = ToMicRate(rate, device["maxInputChannels"])

        def callback(data, *_):
            on_audio(convert(data))
            return None, pa.paContinue

        stream = audio.open(format=pa.paFloat32, rate=rate, input=True,
                            channels=device["maxInputChannels"],
                            input_device_index=device["index"],
                            frames_per_buffer=rate // 100,
                            stream_callback=callback)
    except BaseException:
        audio.terminate()
        raise

    def close() -> None:
        stream.close()
        audio.terminate()
    return device["name"].removesuffix(" [Loopback]"), close


class EchoCanceller:
    """clean(block) for every block from the microphone, between start() and
    stop(). Without a recording of the speakers it changes nothing."""

    def __init__(self, speaker: str = "", opener: Callable = open_loopback,
                 outputs: Callable = windows_outputs) -> None:
        self.speaker = speaker
        self._opener, self._outputs = opener, outputs
        self._line = SpeakerLine()
        self._close: Optional[Callable] = None
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._processor = None
        self._heard = self._left = 0.0
        self._blocks = 0
        self._sound_s = 0.0

    def start(self) -> None:
        """Raises when what the speakers play cannot be recorded."""
        from pywebrtc_audio import AudioProcessor
        self._processor = AudioProcessor(sample_rate=MIC_SR,
                                         echo_cancellation=True)
        self._seen = self._outputs()
        self._open()
        self._stop.clear()
        self._thread = threading.Thread(target=self._watch, daemon=True)
        self._thread.start()

    def _open(self) -> None:
        self._line = line = SpeakerLine()
        name, self._close = self._opener(
            self.speaker, lambda audio: line.write(audio, time.monotonic()))
        logger.info("echo cancellation on, for what %s plays", name)

    def _watch(self) -> None:
        """The avatar's voice moves along when the default speakers change."""
        while not self._stop.wait(CHECK_EVERY_S):
            now = self._outputs()
            if now == self._seen:
                continue
            self._seen = now
            try:
                self._shut()
                self._open()
            except Exception:
                logger.exception("the new speakers cannot be recorded: no "
                                 "echo cancellation until they change again")

    @property
    def learning(self) -> bool:
        return self._sound_s < LEARNING_S

    def clean(self, block: np.ndarray) -> np.ndarray:
        if self._processor is None:
            return block
        played = self._line.read(len(block), time.monotonic())
        out = self._processor.process(block, played)
        if played.any():
            self._blocks += 1
            self._sound_s += len(block) / MIC_SR * bool(
                np.abs(played).max() > 0.003)
            self._heard += float(np.dot(block, block))
            self._left += float(np.dot(out, out))
        return out

    def _shut(self) -> None:
        close, self._close = self._close, None
        if close is not None:
            close()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        try:
            self._shut()
        except Exception:
            logger.exception("closing the recording of the speakers failed")
        self._processor = None
        if self._blocks and self._heard > 0:
            logger.info("echo cancellation off: %.0f s with sound from the "
                        "speakers, the microphone's level went down by "
                        "%.1f dB", self._blocks * 512 / MIC_SR,
                        10 * np.log10(self._heard / max(self._left, 1e-12)))
