"""Chinese and Japanese text -> the sounds that Kokoro reads (R-33).

espeak, which does this for the other languages, makes nearly a third of the
Chinese sounds wrong and cannot read Japanese; misaki does it as Kokoro was
trained. Everything here runs on the processor, 1 to 4 ms per sentence.
"""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Callable

logger = logging.getLogger("backend.g2p")

LANGS = ("cmn", "ja")

# Latin words, which stay together: "Los Angeles", "it's"
_LATIN = re.compile(r"([A-Za-z](?:[A-Za-z' .-]*[A-Za-z])?)")
# How Kokoro writes the sounds for which misaki has a sign of its own
_KOKORO = str.maketrans({
    "g": "ɡ", "ᶄ": "kj", "ᶃ": "ɡj", "ᶀ": "bj", "ᶁ": "dj", "ᶆ": "mj",
    "ᶈ": "pj", "ᶉ": "ɾj", "ƫ": "tj"})

_readers: dict[str, Callable[[str], str]] = {}
_lock = threading.Lock()   # one thread at a time uses the readers


def _chinese() -> Callable[[str], str]:
    import jieba
    jieba.setLogLevel(logging.WARNING)
    from misaki.zh import ZHG2P
    reader = ZHG2P()
    return lambda text: reader(text)[0]


def _japanese() -> Callable[[str], str]:
    from misaki.ja import JAG2P
    reader = JAG2P(version="pyopenjtalk")

    def read(text: str) -> str:
        sounds = reader(text)[0]
        # the second half is one pitch mark per sound, not to be spoken
        return sounds[:len(sounds) // 2]
    return read


def prepare(lang: str) -> None:
    """Load the reader of a language: about 1 s for Chinese."""
    if lang not in LANGS:
        return
    with _lock:
        _reader(lang)


def _reader(lang: str) -> Callable[[str], str]:
    if lang not in _readers:
        t0 = time.perf_counter()
        reader = _chinese() if lang == "cmn" else _japanese()
        reader("你好。" if lang == "cmn" else "こんにちは。")
        _readers[lang] = reader
        logger.info("%s is read by misaki, ready in %.2fs", lang,
                    time.perf_counter() - t0)
    return _readers[lang]


def sounds(text: str, lang: str, english: Callable[[str], str]) -> str:
    """The sounds of a sentence; `english` reads the Latin words in it."""
    out = []
    with _lock:
        reader = _reader(lang)
        for i, part in enumerate(_LATIN.split(text)):
            if not part.strip():
                continue
            out.append(f" {english(part)} " if i % 2 else reader(part))
    return "".join(out).translate(_KOKORO)
