"""Microphone capture for the voice pipeline (R-12).

PortAudio through `sounddevice`: 16 kHz mono float32 blocks of MIC_BLOCK
samples (the Silero VAD window) delivered into a queue. Mirrors the
reference app's audio_io mic side (its playback half is not needed here -
Godot owns speakers, the backend owns the mic).

The stream object is injectable (`stream_factory`) so the capture path is
testable without audio hardware.
"""
from __future__ import annotations

import ctypes
import logging
import queue
import sys
import threading
import time
from ctypes import wintypes
from dataclasses import dataclass
from typing import Callable, Optional

import numpy as np

from .vad import MIC_BLOCK, MIC_SR

logger = logging.getLogger(__name__)

# A slow VAD thread must never make PortAudio overrun into garbage: drop
# the oldest blocks (the user speaking faster than we process = stale).
_MAX_QUEUED_BLOCKS = 128  # ~4 s


# PortAudio lists the devices once, when it starts: a headset connected later
# does not exist for it until it is restarted, which kills every open stream.
# So Windows itself is asked, cheaply, whether its microphones changed.
_pa_lock = threading.RLock()
_listed: Optional[tuple] = None   # what Windows had when PortAudio listed
_open_streams = 0


class _WaveInCaps(ctypes.Structure):
    _fields_ = [("wMid", wintypes.WORD), ("wPid", wintypes.WORD),
                ("vDriverVersion", wintypes.UINT),
                ("szPname", wintypes.WCHAR * 32),
                ("dwFormats", wintypes.DWORD), ("wChannels", wintypes.WORD),
                ("wReserved1", wintypes.WORD)]


def windows_inputs() -> tuple:
    """The microphones Windows has right now: (names, index of the default
    one). Under a millisecond; empty on other systems."""
    if sys.platform != "win32":
        return ()
    winmm = ctypes.WinDLL("winmm")
    names = []
    for i in range(winmm.waveInGetNumDevs()):
        caps = _WaveInCaps()
        winmm.waveInGetDevCapsW(ctypes.c_size_t(i), ctypes.byref(caps),
                                ctypes.sizeof(caps))
        names.append(caps.szPname)
    default, flags = wintypes.DWORD(0xFFFFFFFF), wintypes.DWORD()
    # DRVM_MAPPER_PREFERRED_GET on WAVE_MAPPER: how PortAudio asks, too
    winmm.waveInMessage(ctypes.c_void_p(0xFFFFFFFF), 0x2015,
                        ctypes.byref(default), ctypes.byref(flags))
    return tuple(names), default.value


def _sounddevice():
    """The sounddevice module; its first import starts PortAudio."""
    global _listed
    with _pa_lock:
        if _listed is None:
            _listed = windows_inputs()
        import sounddevice as sd
        return sd


def devices_changed() -> bool:
    """A microphone came, went or became the default since PortAudio looked."""
    return _listed is not None and windows_inputs() != _listed


def streams_open() -> int:
    return _open_streams


def reload_devices() -> bool:
    """Restart PortAudio (~40 ms) so it sees the current devices. Refused
    while a microphone is open, whose stream would die."""
    global _listed
    with _pa_lock:
        if _open_streams:
            return False
        sd = _sounddevice()
        _listed = windows_inputs()
        sd._terminate()
        sd._initialize()
    logger.info("microphones changed, now: %s (default %s)", *_listed or ((), None))
    return True


@dataclass
class InputDevice:
    index: int
    name: str
    is_default: bool


# PortAudio lists every device once per host API (MME truncates names to 31
# chars, DirectSound/WASAPI/WDM-KS do not). Rank the listings so one physical
# device collapses to its best entry in the picker.
_HOSTAPI_RANK = {"DirectSound": 0, "WASAPI": 1, "MME": 3}

# WDM-KS (Kernel Streaming) talks to the driver directly, bypassing the
# Windows audio engine. Opening a Bluetooth headset's hands-free mic that way
# makes Windows drop the same earbuds' stereo (A2DP) output, silencing every
# other app (and Godot's playback). Never offer or open it.
_EXCLUDED_HOSTAPIS = {"WDM-KS"}


# Windows' two names for "whatever the default is", which the picker offers
# already; between the real microphones they look like more of them.
_DEFAULT_ALIASES = ("microsoft sound mapper", "primary sound capture driver")


def _friendly_name(name: str) -> str:
    """Collapse driver-path names ("Headset (@System32\\drivers\\bthhfenum.sys,
    #2;%1 Hands-Free%0\\r\\n;(EarFun Air Pro 4))") to "Headset (EarFun Air Pro 4)",
    so a name saved from one host API still matches the same device in another.
    Other names pass through unchanged."""
    if "@System32" not in name and "\\drivers\\" not in name:
        return name
    head = name.split("(", 1)[0].strip()
    open_ = name.rfind("(")
    close = name.rfind(")")
    if open_ < 0 or close <= open_:
        return head or name
    model = name[open_ + 1:close].rstrip(")").strip()
    if not model or "@System32" in model or "\\drivers\\" in model:
        return head or name
    return f"{head} ({model})"


def _name_key(name: str) -> str:
    """Identity of a device across host-API listings: MME truncates names to
    31 chars, so key on the shared 31-char prefix (case-insensitive)."""
    return _friendly_name(name)[:31].casefold()


def _hostapi_name(sd, info: dict) -> str:
    try:
        return str(sd.query_hostapis(info["hostapi"])["name"])
    except Exception:
        return ""


def _is_excluded_hostapi(sd, info: dict) -> bool:
    # PortAudio names them "Windows WDM-KS", "Windows WASAPI", ... : match
    # on a substring, not equality.
    name = _hostapi_name(sd, info)
    return any(x in name for x in _EXCLUDED_HOSTAPIS)


def _hostapi_rank(sd, info: dict) -> int:
    name = _hostapi_name(sd, info)
    for key, rank in _HOSTAPI_RANK.items():
        if key in name:
            return rank
    return len(_HOSTAPI_RANK) + 1


def list_input_devices() -> list[InputDevice]:
    """Host input devices, one entry per physical device (empty when there
    is no audio hardware).

    NB: `sd.query_devices(kind="input")` is *not* a list - with `kind` it
    returns the single default-device dict (that misuse once emptied the
    picker, and voice mode silently recorded a muted default device).
    Enumerate everything and filter instead.
    """
    out: list[InputDevice] = []
    try:
        sd = _sounddevice()
        inputs = [d for d in sd.query_devices()
                  if d["max_input_channels"] >= 1
                  and not _is_excluded_hostapi(sd, d)
                  and not d["name"].lower().startswith(_DEFAULT_ALIASES)]
        default_in = sd.default.device[0]
        default_key = ""
        if default_in is not None and default_in >= 0:
            default_key = _name_key(sd.query_devices(default_in)["name"])
        best: dict[str, InputDevice] = {}
        ranks: dict[str, int] = {}
        for info in inputs:
            key = _name_key(info["name"])
            rank = _hostapi_rank(sd, info)
            if key in ranks and ranks[key] <= rank:
                continue
            ranks[key] = rank
            best[key] = InputDevice(index=info["index"],
                                    name=_friendly_name(info["name"]),
                                    is_default=key == default_key)
        out = list(best.values())
    except Exception:
        logger.exception("audio device enumeration failed")
    return out


class Microphone:
    """Background capture: callback pushes blocks to `q`; start/stop are
    idempotent. `device` is a device index or substring of a device name
    (None = system default)."""

    def __init__(self, device: int | str | None = None,
                 block: int = MIC_BLOCK,
                 stream_factory: Optional[Callable] = None):
        self.device = device
        self.block = block
        self.q: queue.Queue[np.ndarray] = queue.Queue()
        self._factory = stream_factory
        self._stream = None
        self.echo = None   # an echo.EchoCanceller that is running (R-34)
        self._echo_failed = False
        # Set by the first sound: a Bluetooth microphone delivers nothing, or
        # pure zeros, for seconds after it was opened (R-18).
        self.heard = threading.Event()
        self._started = 0.0
        # Human-readable name of the device actually opened (diagnostics:
        # a wrong/silent default device is the classic "no voice" cause).
        self.active_device_name: Optional[str] = None

    def _resolve_device(self) -> int | None:
        if self.device is None or isinstance(self.device, int):
            return self.device
        want = str(self.device)
        devices = list_input_devices()
        low = _friendly_name(want).casefold()  # old saved WDM-KS names too
        for d in devices:  # exact device name first (picker stores it)
            if d.name.casefold() == low:
                logger.info("microphone device %r -> index %d (%s)",
                            self.device, d.index, d.name)
                return d.index
        for d in devices:  # then substring, as before
            if low in d.name.casefold():
                logger.info("microphone device %r -> index %d (%s, partial)",
                            self.device, d.index, d.name)
                return d.index
        logger.warning("no input device matches %r; using default", self.device)
        return None

    def _active_name(self, idx: int | None) -> str:
        """Name of the device the stream will use, for logging/frames."""
        try:
            sd = _sounddevice()
            real = idx if idx is not None else sd.default.device[0]
            return str(sd.query_devices(real)["name"])
        except Exception:
            return f"index {idx}" if idx is not None else "system default"

    def start(self) -> None:
        global _open_streams
        if self._stream is not None:
            return
        self.heard.clear()
        self._started = time.monotonic()
        with _pa_lock:
            self._open()
            _open_streams += 1

    def _open(self) -> None:
        factory = self._factory
        if factory is None:
            sd = _sounddevice()
            idx = self._resolve_device()
            self.active_device_name = self._active_name(idx)

            def factory(callback):  # noqa: F811
                return sd.InputStream(
                    samplerate=MIC_SR, blocksize=self.block, channels=1,
                    dtype="float32", device=idx, callback=callback)

        stream = factory(self._callback)
        try:
            stream.start()
        except Exception:
            stream.close()
            raise
        self._stream = stream
        # PortAudio input latency (large for Bluetooth HFP mics): the raw
        # capture time trails real speech by this much.
        logger.info("microphone capture started (device=%r -> %r, "
                    "%d Hz, block=%d, stream latency=%r s)",
                    self.device, self.active_device_name, MIC_SR, self.block,
                    getattr(self._stream, "latency", None))

    def stop(self) -> None:
        global _open_streams
        if self._stream is None:
            return
        try:
            self._stream.stop()
            close = getattr(self._stream, "close", None)
            if close is not None:
                close()
        except Exception:
            logger.exception("microphone stop failed")
        self._stream = None
        with _pa_lock:
            _open_streams -= 1
        try:
            while True:
                self.q.get_nowait()
        except queue.Empty:
            pass
        logger.info("microphone capture stopped")

    def _callback(self, indata, frames, time_info, status) -> None:
        if status:
            # underruns/overruns are expected occasionally; keep them rare
            logger.warning("audio callback status: %s", status)
        block = np.asarray(indata[:, 0], dtype=np.float32).copy()
        if not self.heard.is_set() and block.any():
            self.heard.set()
            logger.info("first sound from the microphone after %.2f s",
                        time.monotonic() - self._started)
        echo = self.echo
        if echo is not None:   # here, where the time it was heard is known
            try:
                block = echo.clean(block)
            except Exception:
                if not self._echo_failed:
                    self._echo_failed = True
                    logger.exception("echo cancellation failed; the "
                                     "microphone goes on without it")
        if self.q.qsize() >= _MAX_QUEUED_BLOCKS:
            try:
                self.q.get_nowait()
            except queue.Empty:
                pass
        self.q.put(block)
