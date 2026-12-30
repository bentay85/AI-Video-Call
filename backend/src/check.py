"""Do the models still do their work? Asked before a newer version or another
language model is used (R-38): that a program starts does not mean that it is
right. A few seconds. Returns what is wrong, for the user."""
from __future__ import annotations

import logging
import re
import time

import numpy as np

from . import llm as llm_module
from .stream import INFERENCE_LOCK

log = logging.getLogger("backend.check")

SENTENCE = "The quick brown fox jumps over the lazy dog."
LLM_TIMEOUT_S = 60.0


def speech(engine, stt, vad) -> str:
    """The voice says a sentence, speech-to-text has to understand it."""
    if stt is None:
        return "speech-to-text did not load"
    if vad is None:
        return "Silero did not load"
    try:
        with INFERENCE_LOCK:
            segments = list(engine.stream(SENTENCE, "af_heart"))
        pcm = np.concatenate([s.audio for s in segments])
        at = np.arange(int(len(pcm) / 1.5)) * 1.5       # 24 -> 16 kHz
        heard = stt.transcribe(np.interp(at, np.arange(len(pcm)), pcm)
                               .astype(np.float32), "en")
    except Exception as exc:
        log.exception("the speech check failed")
        return str(exc) or type(exc).__name__
    want = set(re.findall(r"\w+", SENTENCE.lower()))
    got = want & set(re.findall(r"\w+", heard.lower()))
    log.info("speech check: %d of %d words understood", len(got), len(want))
    return "" if len(got) >= len(want) - 2 else \
        "the voice cannot be understood"


def language_model(url: str) -> str:
    """It has to see and to answer: the color of a picture."""
    red = np.zeros((240, 320, 3), np.uint8)
    red[..., 0] = 220
    t0 = time.perf_counter()
    try:
        reply = llm_module.ask(
            url, "Which color is this picture? Answer with one word.",
            image=red, source="attached", temperature=0.0, max_tokens=60,
            timeout=LLM_TIMEOUT_S)
    except Exception as exc:
        log.exception("the check of the language model failed")
        return str(exc) or type(exc).__name__
    log.info("language model check: %r in %.1fs", (reply or "")[:80],
             time.perf_counter() - t0)
    return "" if "red" in (reply or "").lower() else \
        "it does not see what is in a picture"
