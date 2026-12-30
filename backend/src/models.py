"""The backend's speech models, loaded at the start or when the app asks
(R-24): with `--wait` the camera, the screen and the microphone list work
before anything is in graphics memory."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .tools import ToolBox

log = logging.getLogger("backend.models")

WAITING, LOADING, READY, FAILED = "waiting", "loading", "ready", "failed"


def read_voice_names(path: Path) -> list[str]:
    """The voices in Kokoro's voice file, without loading the model."""
    import numpy as np
    with np.load(path) as voices:
        return list(voices.files)


class Models:
    """`load` returns (engine, stt, vad, face); without it they are here already.
    `voices_path` is where the voice names are before that."""

    def __init__(self, engine: Any = None, stt: Any = None,
                 load: Optional[Callable[[], tuple]] = None,
                 voices_path: Optional[Path] = None, vad: Any = None,
                 face: Any = None) -> None:
        self.engine = engine
        self.stt = stt      # None: speech-to-text is unavailable
        self.vad = vad      # an OnnxVad, None: it did not load
        self.face = face    # a face.Face, None: the face stays idle (R-7)
        self.state = READY if load is None else WAITING
        self._load = load
        self._voices_path = voices_path
        self._lock = threading.Lock()
        # How speech-to-text runs (R-32), arguments of SpeechToText
        self.stt_opts = {"device": "gpu"}
        self.tools = ToolBox()   # not a model, but shared like one (R-36)

    def voices(self) -> list[str]:
        """What can be picked (R-16), also before the models are loaded; none
        while the voice file is not downloaded."""
        if self.state == READY:
            return self.engine.kokoro.get_voices()
        if self._voices_path is None or not self._voices_path.is_file():
            return []
        try:
            return read_voice_names(self._voices_path)
        except Exception:
            log.exception("cannot read the voices in %s", self._voices_path)
            return []

    def set_stt(self, opts: dict) -> None:
        """Change how speech-to-text runs. Before the models are loaded that
        is only noted for then; else it blocks until it is done."""
        self.stt_opts = {
            "device": "cpu" if opts.get("device") == "cpu" else "gpu"}
        log.info("speech-to-text settings: %s", self.stt_opts)
        if self.state not in (LOADING, READY):
            return
        with self._lock:   # a load under way may have begun with the old ones
            if self.state == READY and self.stt is not None:
                self.stt.configure(**self.stt_opts)

    def places(self) -> dict:
        """Where the loaded models run (R-24), {} before that. "none": it did
        not load; "fell_back": on the CPU without being asked to."""
        if self.state != READY:
            return {}
        return {name: {"device": model.device, "fell_back": model.fell_back}
                if model is not None else {"device": "none", "fell_back": False}
                for name, model in (("kokoro", self.engine),
                                    ("stt", self.stt), ("vad", self.vad))}

    def load(self) -> None:
        """Blocks until the models are there; a second caller waits for the
        first. Raises what went wrong; the next call tries again."""
        with self._lock:
            if self.state == READY:
                return
            self.state = LOADING
            t0 = time.perf_counter()
            try:
                self.engine, self.stt, self.vad, self.face = self._load()
            except BaseException:
                self.state = FAILED
                raise
            self.state = READY
            log.info("models loaded in %.1fs", time.perf_counter() - t0)
