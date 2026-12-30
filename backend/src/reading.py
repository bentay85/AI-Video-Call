"""What Kokoro is given to read where the written form would sound wrong (R-43):
addresses, formulas and times. The transcript keeps the text as it is."""
from __future__ import annotations

import re

# ------------------------------------------------------------------- addresses

# "." "/" "-" "@" of an address in the languages the avatar speaks
_SIGNS = {
    "en": ("dot", "slash", "dash", "at"),
    "es": ("punto", "barra", "guion", "arroba"),
    "fr": ("point", "slash", "tiret", "arobase"),
    "it": ("punto", "barra", "trattino", "chiocciola"),
    "pt": ("ponto", "barra", "hífen", "arroba"),
    "hi": ("डॉट", "स्लैश", "डैश", "ऐट"),
    "zh": ("点", "斜杠", "杠", "at"),
    "ja": ("ドット", "スラッシュ", "ハイフン", "アットマーク"),
}
# How an address may end; any two letters are a country. Also "node.js".
_ENDINGS = ("com|org|net|edu|gov|info|biz|app|dev|blog|shop|online|site|tech|news|"
            "store|wiki|cloud|xyz|html|txt|pdf|exe|[a-z]{2}")
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?"
ADDRESS = (r"(?:https?://)?(?<![A-Za-z0-9_@.])(?:[A-Za-z0-9._+-]+@)?"
           rf"(?:{_LABEL}\.)+(?:{_ENDINGS})(?![A-Za-z0-9_@]|\.[A-Za-z0-9])(?:/[^\s<>\"'()，。、！？]*)?")
_ADDRESS = re.compile(ADDRESS)
_LONGEST_PATH = 30   # characters; of a longer one only the site is said


def _spell_address(m: re.Match, code: str) -> str:
    dot, slash, dash, at = _SIGNS.get(code, _SIGNS["en"])
    whole = m[0]
    text = whole.rstrip(".,;:!?")
    end = whole[len(text):]
    site, _, path = re.sub(r"^https?://", "", text).partition("/")
    site = re.sub(r"^www\.", "", site)
    path = re.split(r"[?#]", path)[0].strip("/")
    if path and len(path) <= _LONGEST_PATH:
        site += "/" + path
    for sign, word in ((".", dot), ("/", slash), ("-", dash), ("@", at)):
        site = site.replace(sign, f" {word} ")
    return " ".join(site.replace("_", " ").split()) + end


# -------------------------------------------------------------------- formulas

_POWERS = {   # ² and ³
    "en": (" squared", " cubed"),
    "es": (" al cuadrado", " al cubo"), "fr": (" au carré", " au cube"),
    "it": (" al quadrato", " al cubo"), "pt": (" ao quadrado", " ao cubo"),
    "hi": (" का वर्ग", " का घन"), "zh": ("的平方", "的立方"), "ja": ("の2乗", "の3乗"),
}
_FORMULA = re.compile(
    r"[=²³√^×÷≈≤≥±]|\b(?:squared|cubed|equals?|plus|minus|times|divided by|square root"
    r"|triangle|hypotenuse|variable|formula|equation)\b", re.IGNORECASE)
_NUMBER = (r"(?:\d|(?:one|two|three|four|five|six|seven|eight|nine|ten|zero|half|pi)\b"
           r"|[b-z]\b|[b-z](?:[b-z]\b|\d|\s(?:squared|cubed)))")
# "a" is a letter and no article: before a word of a formula, before "b", or
# where the sentence stops
_LETTER_A = re.compile(
    r"(?<![\w'’.-])[aA](?=\s+(?:squared|cubed)\b(?!\s+(?:number|paper|circle|off))"
    r"|\s+(?:equals|is|are|was)\b"
    rf"|\s+(?:plus|minus|times|over|divided by|to the)\s+\(?(?:the\b|a\b|power\b|{_NUMBER})"
    r"|\s*,?\s*(?:and|or|by|to)\s+[b-zB-Z]\b(?!['’])"
    r"|\s*,\s*[b-zB-Z]\b(?!['’])"
    r"|['’]s\b|\s*[,;:!?)]|\s*\.?\s*$|\s*\.\s)")
# "point A to", "the A team": a capital inside of a sentence, but no title
_CAPITAL_A = re.compile(r"(?<=[a-z0-9,] )A(?=\s+[a-z]|\s*[.,;:!?)]|\s*$)")
_AFTER_SIGN = re.compile(   # "b plus a is", "two a plus"
    r"(\b(?:plus|minus|times|over|equals|[b-z] and)\s+)a(?=\s+(?:plus|minus|times|over"
    r"|equals|squared|cubed|and|is|are)\b(?!\s+(?:half|quarter|third)))")
_PRODUCT = re.compile(r"\b[aA]([bcdxy])\b(?!['’.])")
# espeak reads this as the name of the letter; "a" and "A" are "uh"
_SAID_A = "eh"


def _letters(text: str) -> str:
    text = _LETTER_A.sub(_SAID_A, text)
    text = _AFTER_SIGN.sub(rf"\g<1>{_SAID_A}", text)
    return _CAPITAL_A.sub(_SAID_A, text)


def _spell_formula(text: str, code: str) -> str:
    squared, cubed = _POWERS.get(code, _POWERS["en"])
    formula = bool(_FORMULA.search(text))
    if formula:
        text = re.sub(r"\^\s*\(?2\)?(?!\d)", "²", text)
        text = re.sub(r"\^\s*\(?3\)?(?!\d)", "³", text)
        if code == "en":
            text = re.sub(r"\s*\^\s*\(?(-?\w+)\)?", r" to the power of \1", text)
            if re.search("[=²³]", text):
                # "10 - 4 = 6" was "ten four"
                text = re.sub(r"(?<=[\w)²³])\s*[-−–]\s*(?=[\w(])(?=[^\s]{1,4}(?:\s|$|[=.,)]))",
                              " minus ", text)
                text = re.sub(r"(?<=[\w)²³])\s*/\s*(?=[\w(])", " over ", text)
            text = re.sub(r"\s*([+=×÷])\s*", r" \1 ", text)
            text = re.sub(r"\s\+\s", " plus ", text)
            text = re.sub(r"\s=\s", " equals ", text)
    text = re.sub(r"²(?=[A-Za-z(])", squared + " ", text).replace("²", squared)
    text = re.sub(r"³(?=[A-Za-z(])", cubed + " ", text).replace("³", cubed)
    if code == "en":
        if formula:
            text = _PRODUCT.sub(rf"{_SAID_A} \1", text)
        text = _letters(text)
    return text


# ----------------------------------------------------------------------- times

_TIME = re.compile(r"\b(1?\d|2[0-3]):0(\d)\b(?!:)(\s*[AaPp]\.?[Mm]\b)?")


def _spell_time(m: re.Match) -> str:
    """2:05 was "two zero five"."""
    if m[2] != "0":
        return f"{m[1]} oh {m[2]}{m[3] or ''}"
    if m[3]:
        return m[1] + m[3]
    return f"{m[1]} o'clock" if 0 < int(m[1]) < 13 else m[0]


def parts_aloud(parts: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """A sentence from languages.Reader, as the voice is to read it."""
    return [(aloud(words, code, i == len(parts)), code)
            for i, (words, code) in enumerate(parts, 1)]


def aloud(text: str, code: str, last: bool = True) -> str:
    """`text`, words of the language `code`; `last`: the sentence ends there."""
    out, at = [], 0
    for m in _ADDRESS.finditer(text):   # no formulas in those
        out += [_plain(text[at:m.start()], code, last=False), _spell_address(m, code)]
        at = m.end()
    out.append(_plain(text[at:], code, last))
    return "".join(out)


def _plain(text: str, code: str, last: bool) -> str:
    if code == "en":
        text = _TIME.sub(_spell_time, text)
    if not last:   # "a", then a French word: no letter, though nothing follows
        return _spell_formula(text + "\0", code)[:-1]
    return _spell_formula(text, code)


# "<fr>khanacademy.org</fr>", "2<fr>x</fr>": an address and a letter in a formula
# are in no language, but Qwen4 marks them at times.
_MARKED = re.compile(rf"<([a-z]{{2}})>\s*({ADDRESS}|[A-Za-z0-9]"
                     r"|(?=[^<]*[+=^²³])[A-Za-z0-9+=^²³()*/ −-]+)\s*</\1>")


def unmarked(sentence: str) -> str:
    formula = bool(_FORMULA.search(sentence))
    return _MARKED.sub(
        lambda m: m[2] if formula or len(m[2]) > 1 else m[0], sentence)
