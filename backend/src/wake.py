"""The wake word (R-35): is the avatar's name in what the user said, and does
the user say goodbye to it? Works on the text from speech-to-text."""
from __future__ import annotations

import unicodedata
from difflib import SequenceMatcher

from .languages import east_asian

# How alike a heard word and the name must be: Jayne is Jane (0.89) and Jon is
# John (0.86), but join (0.75) and lane (0.75) are not.
ALIKE = 0.8
# A goodbye is short. "Jane, tell me how to say goodbye in French" is not one.
GOODBYE_WORDS = 5
GOODBYE_WIDE = 12   # characters, where there are no spaces

GOODBYES = (
    "bye", "goodbye", "good bye", "good night", "see you", "go to sleep",
    "再见", "拜拜", "晚安", "さようなら", "さよなら", "バイバイ", "おやすみ", "またね",
    "adiós", "hasta luego", "buenas noches", "au revoir", "bonne nuit",
    "à bientôt", "arrivederci", "buonanotte", "ciao", "tchau", "até logo",
    "boa noite", "tschüss", "auf wiedersehen", "gute nacht", "doei",
    "tot ziens", "welterusten", "do widzenia", "dobranoc", "αντίο",
    "καληνύχτα", "안녕히", "잘 자", "잘가", "tạm biệt", "chúc ngủ ngon",
    "وداعا", "مع السلامة", "تصبح على خير",
)


def _words(text: str) -> list[str]:
    """Lower case, without accents and punctuation."""
    text = unicodedata.normalize("NFKD", text.casefold())
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = unicodedata.normalize("NFKC", text)
    return "".join(c if c.isalnum() else " " for c in text).split()


def _wide(text: str) -> bool:
    """Written without spaces, or with endings joined to a name."""
    return any(ord(c) >= 0x1100 for c in text)


def _alike(heard: str, name: str) -> bool:
    if len(name) < 3:
        return heard == name
    return heard[0] == name[0] and SequenceMatcher(
        None, heard, name).ratio() >= ALIKE


def _has(words: list[str], name: list[str], same) -> bool:
    size = len(name)
    return any(all(map(same, words[i:i + size], name))
               for i in range(len(words) - size + 1))


def _sounds(text: str, language: str) -> list[str]:
    if language == "zh":
        from pypinyin import lazy_pinyin
        return lazy_pinyin("".join(_words(text)))
    import pyopenjtalk
    return list(pyopenjtalk.g2p("".join(_words(text)), kana=True))


def called(text: str, name: str, language: str = "en") -> bool:
    """Was the avatar's name said? `language`: the user's or the fallback one, for
    characters that both Chinese and Japanese have."""
    want = _words(name)
    if not want:
        return True   # there is no name to wait for
    words = _words(text)
    if _has(words, want, _alike):
        return True
    # "Max" is enough for Max Power
    if len(want) > 1 and len(want[0]) >= 3 \
            and any(_alike(word, want[0]) for word in words):
        return True
    if _wide(name) and "".join(want) in "".join(words):
        return True
    language = east_asian(name + text, "ja" if language == "ja" else "zh")
    if language and _wide(name):
        sounds = _sounds(name, language)
        return len(sounds) > 1 and _has(_sounds(text, language), sounds,
                                        str.__eq__)
    return False


def goodbye(text: str, name: str, language: str = "en") -> bool:
    """Was it sent to sleep: a short goodbye with its name?"""
    words = _words(text)
    joined = " ".join(words)
    if (len("".join(words)) > GOODBYE_WIDE if _wide(joined)
            else len(words) > GOODBYE_WORDS + len(_words(name))):
        return False
    padded = f" {joined} "
    said = any(" ".join(_words(bye)) in joined if _wide(bye)
               else f" {' '.join(_words(bye))} " in padded
               for bye in GOODBYES)
    return said and called(text, name, language)
