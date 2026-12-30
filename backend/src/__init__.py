"""backend: local speech server for the talking-avatar game (Kokoro TTS,
Cohere speech-to-text, microphone, LLM client, screen/webcam capture)."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path

from .logutil import setup_logger
from .models import Models
from .paths import DEFAULT_MODEL_PATH, DEFAULT_VOICES_PATH
from .server import run_server


def main() -> None:
    """`--wait`: serve at once and load the models when a client asks."""
    log = setup_logger()
    models = Models(load=lambda: _load_models(log, models.stt_opts),
                    voices_path=_voices_path())
    if "--wait" in sys.argv[1:]:
        log.info("the models are loaded on request")
    else:
        models.load()

    host = os.getenv("TTS_HOST", "127.0.0.1")
    port = int(os.getenv("TTS_PORT", "8765"))
    if host not in ("127.0.0.1", "localhost", "::1"):
        # B-2: the Origin guard stops browsers, but on a LAN host even that
        # is thin protection - this process handles microphone audio.
        log.warning("TTS_HOST=%s is NOT loopback: the backend (microphone, "
                    "screenshots) is reachable from the network - only do "
                    "this deliberately", host)
    try:
        asyncio.run(run_server(models, host, port))
    except KeyboardInterrupt:
        log.info("shutting down")


def _voices_path() -> Path:
    return Path(os.getenv("TTS_VOICES", DEFAULT_VOICES_PATH))


def _load_models(log, stt_opts: dict) -> tuple:
    from .engine import Engine  # onnxruntime import after logging is set up

    # fp32 export: the fp16 one produces NaN audio for some inputs/voices
    # (0/0 in the vocoder's atan phase), which shows up as silent segments.
    model_path = Path(os.getenv("TTS_MODEL", DEFAULT_MODEL_PATH))
    voices_path = _voices_path()
    log.info("model=%s voices=%s ONNX_PROVIDER=%s",
             model_path, voices_path, os.getenv("ONNX_PROVIDER", "<auto>"))
    engine = Engine(model_path, voices_path)
    log.info("available voices: %s", ", ".join(engine.kokoro.get_voices()))
    _warm_up(engine, log)
    # Nothing of these may be left for the first seconds of a call (R-24)
    import pyaudiowpatch  # noqa: F401
    import pywebrtc_audio  # noqa: F401

    from . import face, g2p
    for lang in g2p.LANGS:
        try:
            g2p.prepare(lang)
        except Exception:
            log.exception("%s cannot be read aloud", lang)
    return engine, _load_stt(log, stt_opts), _load_vad(log), face.load()


def _load_vad(log):
    """Silero, or None: typed turns must work without it."""
    from .vad import OnnxVad
    try:
        return OnnxVad()
    except Exception:
        log.exception("Silero is unavailable; the microphone cannot be used "
                      "until this is fixed")
        return None


def _load_stt(log, opts: dict):
    """Speech-to-text, or None: typed turns must work without it."""
    from .stt import SpeechToText
    try:
        return SpeechToText(**opts)
    except Exception:
        log.exception("speech-to-text is unavailable; the microphone cannot "
                      "be used until this is fixed")
        return None


def _warm_up(engine, log) -> None:
    """Synthesize one short phrase per default voice at startup so the
    first real turn does not pay the CUDA kernel load / first-inference
    cost. The audio is discarded."""
    import time

    from .engine import DEFAULT_VOICE
    for want in (DEFAULT_VOICE, "af_heart"):
        try:
            voice = engine.first_voice(want)
            t0 = time.perf_counter()
            n = sum(1 for _ in engine.stream("Warm up.", voice, 1.0, "en-us"))
            log.info("warm-up voice=%s: %d segments in %.2fs",
                     voice, n, time.perf_counter() - t0)
        except Exception:
            log.exception("warm-up for voice %s failed; the first real "
                          "turn will be slower", want)


if __name__ == "__main__":
    main()
