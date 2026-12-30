"""Sentence splitter for streamed LLM text.

Replaces Fragmenter in the voice pipeline: Kokoro must always receive a
complete sentence (prosody), but every sentence must go to synthesis the
moment it is confirmed - not just the first one while the rest waits for
the whole LLM response.
"""
from __future__ import annotations

import re

from .languages import untagged

# Markdown marks only: "C#", "snake_case" and "2 * 3" keep their signs.
_MARKUP = re.compile(r"\*+(?=\S)|(?<=\S)\*+|`+|~~|^#+\s+|(?<!\w)_+|_+(?!\w)")

_SUP = re.compile(r"\s*<sup>\s*(\w+)\s*</sup>", re.IGNORECASE)
# No language tag (R-33) is as long as these.
_HTML = re.compile(r"</?(?:math|sub|strong|b|i|u|span|code|p)>", re.IGNORECASE)


def speakable(sentence: str) -> str:
    """`sentence` as it should be read aloud: no markdown marks, no emoji.
    "" when nothing is left to say (Kokoro raises on text without
    phonemes)."""
    text = _HTML.sub("", _SUP.sub(r"^\1", sentence))
    text = _MARKUP.sub("", text)
    text = "".join(ch for ch in text if ord(ch) < 0x1F000
                   and not 0x2600 <= ord(ch) < 0x27C0 and ch != "\ufe0f")
    text = " ".join(text.split())
    return text if any(ch.isalnum() for ch in text) else ""


_ABBREV = {"mr", "mrs", "ms", "dr", "prof", "sr", "jr", "st", "vs", "etc",
           "e.g", "i.e", "u.s", "a.m", "p.m", "no", "fig", "approx",
           # Spanish, French, Italian, Portuguese
           "sra", "srta", "ud", "uds", "mme", "mlle", "sig", "dott", "dra"}
_CLOSERS = "\"')]”’»」』）】》"
_TERMINALS = ".!?…।"
# The end of words in another language (R-33): "<fr>Oui !</fr> Then"
_CLOSING_TAG = re.compile(r"</[a-z]{2}>", re.IGNORECASE)
# Chinese and Japanese ones: no space follows. "好。" is said with the next.
_WIDE = "。！？"


class SentenceSplitter:
    """Feed streamed text, get COMPLETE sentences back as soon as each one
    is confirmed. A '.', '!' or '?' only ends a sentence once the next
    character (whitespace) has been seen, so '3.5' and 'Dr. Smith' survive."""

    def __init__(self, min_chars: int = 4, max_chars: int = 240) -> None:
        self.min_chars = min_chars
        self.max_chars = max_chars
        self._buf = ""

    def feed(self, text: str) -> list[str]:
        self._buf += text
        out: list[str] = []
        while True:
            cut = self._find_cut()
            if cut is None:
                break
            sentence, self._buf = self._buf[:cut].strip(), self._buf[cut:].lstrip()
            if sentence:
                out.append(sentence)
        return out

    def flush(self) -> list[str]:
        rest, self._buf = self._buf.strip(), ""
        return [rest] if rest else []

    def _find_cut(self):
        buf, i = self._buf, 0
        while i < len(buf):
            ch = buf[i]
            if ch == "\n" and buf[:i].strip():
                return i + 1
            if ch in _TERMINALS or ch in _WIDE:
                j = i + 1
                while j < len(buf) and (buf[j] in _CLOSERS or buf[j] == "<"):
                    tag = _CLOSING_TAG.match(buf, j)
                    if buf[j] == "<" and tag is None:
                        if len(buf) - j < 5:
                            return None   # it may become one: wait
                        break
                    j = tag.end() if tag else j + 1
                if j >= len(buf):
                    break  # next char unknown yet: wait
                if ch in _WIDE:
                    if buf[j] not in _WIDE and len(untagged(buf[:j])) > 2:
                        return j
                elif buf[j].isspace() or buf[j] == "[":   # a tag (R-33)
                    if (ch == "." and self._non_terminal(buf, i)) or \
                            len(untagged(buf[:j]).strip()) < self.min_chars:
                        i = j
                        continue
                    return j
                i = j
                continue
            i += 1
        if len(buf) >= self.max_chars:  # safety valve: never stall forever
            sp = buf.rfind(" ", 0, self.max_chars)
            return sp + 1 if sp > 0 else self.max_chars
        return None

    @staticmethod
    def _non_terminal(buf: str, i: int) -> bool:
        k = i
        while k > 0 and (buf[k - 1].isalnum() or buf[k - 1] == "."):
            k -= 1
        word = buf[k:i]
        return word.lower() in _ABBREV or (len(word) == 1 and word.isupper())
