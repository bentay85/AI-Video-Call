"""Speech-to-text (R-22): NVIDIA Nemotron Speech Streaming EN 0.6B, run
in-process by NeMo-Speech.cpp through its C API (include/nemo_speech/asr.h).

ctypes on the released DLLs needs no extra Python package, port or process.
The model could transcribe while the user speaks, but a whole utterance
takes only 10-40 ms on the GPU, so it runs once, at end of speech.
"""
from __future__ import annotations

import ctypes as C
import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

from .paths import DEFAULT_STT_MODEL_PATH, DEFAULT_STT_RUNTIME

logger = logging.getLogger("backend.stt")

SAMPLE_RATE = 16000
CPU = -1
_LIB = "nemo_speech_asr_c-3.dll"


class SttError(RuntimeError):
    pass


# Mirrors of the structs in asr.h. They are append-only and start with their
# own size, so trailing fields we never set may be left out.
class _Backend(C.Structure):
    _fields_ = [("size", C.c_size_t), ("gpu", C.c_int32)]


class _Model(C.Structure):
    _fields_ = [("size", C.c_size_t), ("path", C.c_char_p),
                ("name", C.c_char_p)]


class _Config(C.Structure):
    _fields_ = [("size", C.c_size_t),
                ("backend", C.POINTER(_Backend)),
                ("model", C.POINTER(_Model))]


class _Options(C.Structure):
    _fields_ = [("size", C.c_size_t),
                ("request_id", C.c_char_p),
                ("language_code", C.c_char_p),
                ("interim_results", C.c_bool),
                ("word_time_offsets", C.c_bool),
                ("automatic_punctuation", C.c_bool)]


def _load_library(runtime: Path):
    folder = runtime / "bin"
    path = folder / _LIB
    if not path.is_file():
        raise SttError(f"speech-to-text runtime is missing: {path}")
    os.add_dll_directory(str(folder))
    lib = C.CDLL(str(path))
    handle, out = C.c_void_p, C.POINTER(C.c_void_p)
    for name, restype, argtypes in (
            ("create", C.c_int, [C.POINTER(_Config), out]),
            ("destroy", None, [handle]),
            ("recognize_f32", C.c_int,
             [handle, C.POINTER(_Options), C.c_void_p, C.c_size_t, C.c_int32,
              out]),
            ("result_alternative_count", C.c_size_t, [handle]),
            ("result_transcript", C.c_char_p, [handle, C.c_size_t]),
            ("result_destroy", None, [handle]),
            ("last_error", C.c_char_p, []),
            ("version", C.c_char_p, [])):
        fn = getattr(lib, "nemo_speech_asr_" + name)
        fn.restype, fn.argtypes = restype, argtypes
    return lib


class SpeechToText:
    """One loaded recognizer. transcribe() may be called from any thread.
    `device` is "gpu" or "cpu"; the environment variable STT_DEVICE wins."""

    def __init__(self, model_path: Path | str = DEFAULT_STT_MODEL_PATH,
                 runtime: Path | str = DEFAULT_STT_RUNTIME,
                 device: str = "gpu", punctuation: bool = True) -> None:
        model_path = Path(model_path)
        if not model_path.is_file():
            raise SttError(f"speech-to-text model is missing: {model_path}")
        self._model_path = model_path
        self._lib = _load_library(Path(runtime))
        self._lock = threading.Lock()
        self.punctuation = punctuation
        self._wanted = self._pick(device)
        self._handle, self.device = self._open(self._wanted)

    @staticmethod
    def _pick(device: str) -> str:
        wanted = (os.getenv("STT_DEVICE") or device).lower()
        return "cpu" if wanted == "cpu" else "gpu"

    @property
    def fell_back(self) -> bool:
        """On the CPU although the GPU was asked for."""
        return self.device == "cpu" and self._wanted != "cpu"

    def configure(self, device: str = "gpu", punctuation: bool = True) -> None:
        """Change how it runs (R-32). Another device loads the model again;
        the old one goes on working until that is done, and stays when it
        fails. Call it from one thread at a time."""
        self.punctuation = punctuation
        wanted = self._pick(device)
        if wanted == self._wanted:
            return
        self._wanted = wanted
        handle, got = self._open(wanted)
        with self._lock:
            old, self._handle = self._handle, handle
            self.device = got
            if not old:   # closed meanwhile
                old, self._handle = handle, old
            self._call("destroy", old)

    def _open(self, wanted: str) -> tuple:
        """Load the model -> (handle, "gpu" or "cpu"), warmed up."""
        t0 = time.perf_counter()
        for gpu in ([CPU] if wanted == "cpu" else [0, CPU]):
            handle, error = self._create(gpu)
            if not error:
                break
            logger.warning("speech-to-text failed to load on %s: %s",
                           "the CPU" if gpu == CPU else "the GPU", error)
        else:
            raise SttError(f"speech-to-text failed to load: {error}")
        device = "cpu" if gpu == CPU else "gpu"
        # The first run compiles kernels; do not let the first turn pay.
        self._recognize(handle, np.zeros(SAMPLE_RATE, np.float32))
        logger.info("speech-to-text ready in %.1fs on the %s (%s, %s)",
                    time.perf_counter() - t0, device.upper(),
                    self._model_path.name, self._call("version").decode())
        if gpu == CPU and wanted != "cpu":
            logger.warning("speech-to-text runs on the CPU: replies to "
                           "speech start later")
        return handle, device

    def _call(self, name: str, *args):
        return getattr(self._lib, "nemo_speech_asr_" + name)(*args)

    def _error(self) -> str:
        return (self._call("last_error") or b"unknown error").decode(
            "utf-8", "replace")

    def _create(self, gpu: int) -> tuple:
        """Load on `gpu` (CPU = -1) -> (handle, error); "" on success."""
        backend = _Backend(C.sizeof(_Backend), gpu)
        model = _Model(C.sizeof(_Model),
                       str(self._model_path).encode("utf-8"), None)
        handle = C.c_void_p()
        config = _Config(C.sizeof(_Config), C.pointer(backend),
                         C.pointer(model))
        status = self._call("create", C.byref(config), C.byref(handle))
        return handle, "" if status == 0 else self._error()

    def transcribe(self, audio: np.ndarray) -> str:
        """16 kHz mono float32 -> text, with punctuation and capitals unless
        switched off; "" when no words were heard."""
        with self._lock:
            if not self._handle:
                raise SttError("speech-to-text is closed")
            return self._recognize(self._handle, audio)

    def _recognize(self, handle, audio: np.ndarray) -> str:
        samples = np.ascontiguousarray(audio, dtype=np.float32)
        options = _Options(size=C.sizeof(_Options),
                           automatic_punctuation=self.punctuation)
        result = C.c_void_p()
        status = self._call("recognize_f32", handle,
                            C.byref(options), samples.ctypes.data,
                            samples.size, SAMPLE_RATE, C.byref(result))
        if status != 0:
            raise SttError(f"speech-to-text failed: {self._error()}")
        if not result:
            return ""
        try:
            if not self._call("result_alternative_count", result):
                return ""
            text = self._call("result_transcript", result, 0) or b""
            return text.decode("utf-8", "replace").strip()
        finally:
            self._call("result_destroy", result)

    def close(self) -> None:
        with self._lock:
            if self._handle:
                self._call("destroy", self._handle)
                self._handle = C.c_void_p()
