"""Speech-to-text (R-22): Cohere Transcribe 2, run in-process by
transcribe.cpp (Python package `transcribe-cpp`, CUDA 12 build).

A whole utterance takes 40-150 ms on the GPU, so it runs once, at end of
speech.
"""
from __future__ import annotations

import logging
import os
import threading
import time
from pathlib import Path

import numpy as np

from .paths import DEFAULT_STT_MODEL_PATH

logger = logging.getLogger("backend.stt")

SAMPLE_RATE = 16000
# The model rejects less than this (20 ms); no word is that short.
MIN_SAMPLES = 320
_BACKENDS = {"gpu": "cuda", "cpu": "cpu"}


class SttError(RuntimeError):
    pass


def _runtime():
    """The transcribe_cpp module. Importing it loads its DLLs, so only when a
    model is loaded, and after CUDA (cuda.py)."""
    from .cuda import use_packages
    use_packages()
    try:
        import transcribe_cpp
    except Exception as exc:
        raise SttError(f"speech-to-text runtime does not load: {exc}") from exc
    transcribe_cpp.set_log_callback(_native_log)
    return transcribe_cpp


def _native_log(level: int, message: str) -> None:
    """Its own warnings (2) and errors (3), not what it says about loading."""
    if level in (2, 3) and message.strip():
        logger.warning("transcribe.cpp: %s", message.strip())


class SpeechToText:
    """One loaded recognizer. transcribe() may be called from any thread.
    `device` is "gpu" or "cpu"; the environment variable STT_DEVICE wins."""

    def __init__(self, model_path: Path | str = DEFAULT_STT_MODEL_PATH,
                 device: str = "gpu") -> None:
        model_path = Path(model_path)
        if not model_path.is_file():
            raise SttError(f"speech-to-text model is missing: {model_path}")
        self._model_path = model_path
        self._lib = _runtime()
        self._lock = threading.Lock()
        self._wanted = self._pick(device)
        self._model, self._session, self.device = self._open(self._wanted)

    @staticmethod
    def _pick(device: str) -> str:
        wanted = (os.getenv("STT_DEVICE") or device).lower()
        return "cpu" if wanted == "cpu" else "gpu"

    @property
    def fell_back(self) -> bool:
        """On the CPU although the GPU was asked for."""
        return self.device == "cpu" and self._wanted != "cpu"

    def configure(self, device: str = "gpu") -> None:
        """Change how it runs (R-32). Another device loads the model again;
        the old one goes on working until that is done, and stays when it
        fails. Call it from one thread at a time."""
        wanted = self._pick(device)
        if wanted == self._wanted:
            return
        model, session, got = self._open(wanted)
        with self._lock:
            if self._model is None:   # closed meanwhile
                model.close()
                return
            old, self._model, self._session = self._model, model, session
            self._wanted, self.device = wanted, got
            old.close()   # its session with it

    def _open(self, wanted: str) -> tuple:
        """Load the model -> (model, session, "gpu" or "cpu"), warmed up."""
        t0 = time.perf_counter()
        for device in (["cpu"] if wanted == "cpu" else ["gpu", "cpu"]):
            try:
                model, session = self._create(device)
                break
            except Exception as exc:
                logger.warning("speech-to-text failed to load on the %s: %s",
                               device.upper(), exc)
                error = exc
        else:
            raise SttError(
                f"speech-to-text failed to load: {error}") from error
        logger.info("speech-to-text ready in %.1fs on the %s (%s, "
                    "transcribe.cpp %s, %s)", time.perf_counter() - t0,
                    device.upper(), self._model_path.name,
                    self._lib.native_version(), model.backend)
        if device == "cpu":
            logger.warning("speech-to-text runs on the CPU: a spoken turn "
                           "waits about 2.5 s for every second of speech")
        return model, session, device

    def _create(self, device: str) -> tuple:
        model = self._lib.Model(self._model_path, backend=_BACKENDS[device])
        try:
            session = model.session()
            # The first run of each length compiles kernels; do not let the
            # first turns pay. On the CPU there is nothing to compile.
            for seconds in ((1, 3, 5) if device == "gpu" else ()):
                self._recognize(session,
                                np.zeros(seconds * SAMPLE_RATE, np.float32))
        except BaseException:
            model.close()
            raise
        return model, session

    def transcribe(self, audio: np.ndarray,
                   language: str | None = None) -> str:
        """16 kHz mono float32 -> text with punctuation and capitals; "" when
        no words were heard. The model detects the language (R-33), but on a
        short "yes" it may pick a wrong one, unless it is told `language`."""
        with self._lock:
            if self._model is None:
                raise SttError("speech-to-text is closed")
            return self._recognize(self._session, audio, language)

    def _recognize(self, session, audio: np.ndarray,
                   language: str | None = None) -> str:
        samples = np.ascontiguousarray(audio, dtype=np.float32)
        if samples.size < MIN_SAMPLES:
            return ""
        try:
            return session.run(samples, language=language,
                               timestamps="none").text.strip()
        except self._lib.OutputTruncated as exc:
            # It got stuck repeating itself: what it wrote until then
            logger.warning("speech-to-text stopped early: %s", exc)
            return exc.partial_result.text.strip()
        except Exception as exc:
            raise SttError(f"speech-to-text failed: {exc}") from exc

    def close(self) -> None:
        with self._lock:
            model, self._model, self._session = self._model, None, None
            if model is not None:
                model.close()
