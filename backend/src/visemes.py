"""Phoneme (IPA/Karpach) to viseme mapping.

Two target sets (R-5/R-6):
- VRM: the spec's five mouth visemes aa, ih, ou, ee, oh (man.vrm presets).
- Oculus/RPM 15: aa E I O U PP FF TH DD kk CH SS nn RR + sil - the set
  Ready Player Me GLBs carry as `viseme_*` blend shapes (harry.glb).
Kokoro reports per-phoneme timings; we map each phoneme to the closest
viseme so Godot can drive the blendshapes. Unmappable marks (prosody
capitals, stress marks, length marks) are skipped: timings are
contiguous, so skipping keeps the neighbouring visemes' spans covering
that time.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np

SILENCE = "sil"  # mouth closed between words/punctuation

MERGE_NEXT = "\x00"  # attaches to the following phoneme
EXTEND_PREV = "\x01"  # lengthens the preceding phoneme

VISEME_BY_PHONEME: dict[str, str] = {
    # vowels
    "a": "aa", "ɑ": "aa", "ʌ": "aa", "ə": "aa", "ɚ": "aa", "ɐ": "aa",
    "æ": "aa", "ᴀ": "aa",
    "ɪ": "ih", "ɨ": "ih", "i": "ih", "y": "ih", "ʏ": "ih", "ɜ": "aa",
    "r": "ee",
    "u": "ou", "ʊ": "ou", "ɯ": "ou", "ɰ": "ou",
    "e": "ee", "ɛ": "ee", "œ": "ee", "ç": "ee",
    "o": "oh", "ɔ": "oh", "ø": "oh", "ɒ": "oh", "ɤ": "oh",
    # labials: lip closure
    "m": "ou", "p": "ou", "b": "ou", "w": "ou",
    # labiodental / dental: mouth nearly closed, teeth visible
    "f": "ee", "v": "ee", "ʋ": "ee", "θ": "ee", "ð": "ee", "ɸ": "ee",
    "β": "ou", "ᵻ": "ih",
    # alveolar / postalveolar
    "s": "ee", "z": "ee", "t": "ee", "d": "ee", "n": "ee", "l": "ee",
    "ɹ": "ee", "ɻ": "ee", "ɾ": "ee", "ɽ": "ee", "ʈ": "ee", "ɖ": "ee",
    "ʂ": "ee", "ɳ": "ee", "ɕ": "ee", "ʃ": "ee", "ʒ": "ee", "ʑ": "ee",
    "ʨ": "ee", "ʧ": "ee", "ʤ": "ee", "ʣ": "ee", "ʥ": "ee", "ʦ": "ee",
    "c": "ee", "ɟ": "ee", "ɲ": "ee",
    "ɬ": "ee", "ɮ": "ee",
    # velar / uvular / glottal: back of mouth, rounded-ish
    "k": "oh", "ɡ": "oh", "ŋ": "oh", "x": "oh", "ɣ": "oh", "q": "oh",
    "ɢ": "oh", "ʁ": "oh", "χ": "oh", "ʀ": "oh", "ɴ": "oh", "ʡ": "oh",
    "h": "aa", "ɦ": "aa", "ʔ": MERGE_NEXT,
    # approximants
    "j": "ih", "ʝ": "ih", "ʎ": "ih", "ɥ": "ou",
    # marks
    "ˈ": MERGE_NEXT, "ˌ": MERGE_NEXT, "ː": EXTEND_PREV, "ˑ": EXTEND_PREV,
    "̃": EXTEND_PREV, "ꭧ": EXTEND_PREV,
    "ʰ": MERGE_NEXT, "ʷ": MERGE_NEXT, "ʲ": MERGE_NEXT, "ꭜ": EXTEND_PREV,
    "\u031a": EXTEND_PREV, "\u0329": EXTEND_PREV,
    "ᵊ": MERGE_NEXT, "ᵝ": MERGE_NEXT, "ᵻ": "ih",
    # prosody/case marks Kokoro uses (capitals) are not speech sounds
    "A": MERGE_NEXT, "I": MERGE_NEXT, "O": MERGE_NEXT, "Q": MERGE_NEXT,
    "S": MERGE_NEXT, "T": MERGE_NEXT, "W": MERGE_NEXT, "Y": MERGE_NEXT,
    # separators -> mouth closes
    " ": SILENCE, ",": SILENCE, ".": SILENCE, ";": SILENCE, ":": SILENCE,
    "?": SILENCE, "!": SILENCE, '"': SILENCE, "(": SILENCE, ")": SILENCE,
    "—": SILENCE, "“": SILENCE, "”": SILENCE, "…": SILENCE,
    "-": SILENCE,
    # the tone of the Chinese syllable before it: the mouth stays as it is
    "→": EXTEND_PREV, "↓": EXTEND_PREV, "↗": EXTEND_PREV, "↘": EXTEND_PREV,
}

# Ready Player Me / Oculus 15-viseme set. The RPM GLBs carry exactly these
# as blend shapes (`viseme_aa` ... `viseme_sil`). Unlike the VRM table,
# Kokoro's uppercase diphthong tokens map to their primary vowel instead
# of folding away: with 15 visemes a dropped mid-vowel span would visibly
# close the mouth in the middle of "say"/"my"/"go".
OCULUS_VISEME_BY_PHONEME: dict[str, str] = {
    # open / central vowels
    "a": "aa", "ɑ": "aa", "ʌ": "aa", "ə": "aa", "ɚ": "aa", "ɐ": "aa",
    "æ": "aa", "ᴀ": "aa", "h": "aa", "ɦ": "aa",
    # front unrounded: "see"-side
    "ɪ": "I", "ɨ": "I", "i": "I", "ʏ": "I", "ᵻ": "I", "ɰ": "I",
    "j": "I", "ʝ": "I", "ʎ": "I",
    # front mid: "bed"-side
    "e": "E", "ɛ": "E", "œ": "E", "ɜ": "E", "ç": "E",
    # rounded back: "go"-side
    "o": "O", "ɔ": "O", "ø": "O", "ɒ": "O", "ɤ": "O",
    # rounded front/high: "too"-side
    "u": "U", "ʊ": "U", "ɯ": "U", "y": "U", "ɥ": "U", "w": "U",
    # diphthong letters (misaki): primary target of the glide
    "A": "E", "I": "I", "O": "O", "Q": "O", "W": "U", "Y": "I",
    # lip closure
    "m": "PP", "p": "PP", "b": "PP", "β": "PP",
    # labiodental
    "f": "FF", "v": "FF", "ʋ": "FF", "ɸ": "FF",
    # dental
    "θ": "TH", "ð": "TH",
    # stop / tap alveolars
    "t": "DD", "d": "DD", "ɾ": "DD", "ɽ": "DD", "ʈ": "DD", "ɖ": "DD",
    # sibilant fricatives
    "s": "SS", "z": "SS", "ɬ": "SS", "ɮ": "SS", "ʦ": "SS", "ʣ": "SS",
    # postalveolar fricatives and affricates
    "ʃ": "CH", "ʒ": "CH", "ʑ": "CH", "ɕ": "CH", "ʂ": "CH",
    "ʧ": "CH", "ʤ": "CH", "ʨ": "CH", "ʥ": "CH",
    # nasals
    "n": "nn", "ɳ": "nn", "ɲ": "nn", "ŋ": "nn",
    # approximants / liquids (tongue tip)
    "ɹ": "RR", "ɻ": "RR", "r": "RR", "l": "RR", "ʁ": "RR", "ʀ": "RR",
    # back consonants
    "k": "kk", "ɡ": "kk", "x": "kk", "ɣ": "kk", "q": "kk", "ɢ": "kk",
    "χ": "kk", "ɴ": "kk", "ʡ": "kk", "c": "kk", "ɟ": "kk",
    "ʔ": MERGE_NEXT,
    # marks (same folding rules as the VRM table)
    "ˈ": MERGE_NEXT, "ˌ": MERGE_NEXT, "ː": EXTEND_PREV, "ˑ": EXTEND_PREV,
    "̃": EXTEND_PREV, "ꭧ": EXTEND_PREV,
    "ʰ": MERGE_NEXT, "ʷ": MERGE_NEXT, "ʲ": MERGE_NEXT, "ꭜ": EXTEND_PREV,
    "\u031a": EXTEND_PREV, "\u0329": EXTEND_PREV,
    "ᵊ": MERGE_NEXT, "ᵝ": MERGE_NEXT,
    # case marks that are not diphthong letters
    "S": MERGE_NEXT, "T": MERGE_NEXT,
    # separators -> mouth closes
    " ": SILENCE, ",": SILENCE, ".": SILENCE, ";": SILENCE, ":": SILENCE,
    "?": SILENCE, "!": SILENCE, '"': SILENCE, "(": SILENCE, ")": SILENCE,
    "—": SILENCE, "“": SILENCE, "”": SILENCE, "…": SILENCE,
    "-": SILENCE,
    # the tone of the Chinese syllable before it: the mouth stays as it is
    "→": EXTEND_PREV, "↓": EXTEND_PREV, "↗": EXTEND_PREV, "↘": EXTEND_PREV,
}


def phoneme_viseme(phoneme: str) -> str | None:
    """Viseme for one phoneme char; None means 'fold into neighbours'."""
    return VISEME_BY_PHONEME.get(phoneme)


def phoneme_viseme_oculus(phoneme: str) -> str | None:
    """RPM/Oculus-15 viseme for one phoneme char."""
    return OCULUS_VISEME_BY_PHONEME.get(phoneme)


def visemes_from_timings(
    timings: Sequence[Any],  # objects with .phoneme/.start/.end (kokoro_onnx.Timing)
    mapping: dict[str, str] = VISEME_BY_PHONEME,
) -> list[dict[str, Any]]:
    """Fold phoneme timings into merged viseme spans, sorted by t0.

    Consecutive phonemes mapping to the same viseme become one span, so the
    wire payload stays small. Length marks (EXTEND_PREV) widen the previous
    span; marks that attach forward (MERGE_NEXT) are dropped, since timings
    are contiguous and the next phoneme's span already covers them.
    """
    out: list[dict[str, Any]] = []
    for timing in timings:
        viseme = mapping.get(timing.phoneme)
        if viseme is None:
            continue
        t0, t1 = float(timing.start), float(timing.end)
        if t1 <= t0:
            continue
        if viseme == EXTEND_PREV:
            if out:
                out[-1]["t1"] = max(out[-1]["t1"], t1)
            continue
        if viseme == MERGE_NEXT:
            continue
        if out and out[-1]["v"] == viseme and abs(out[-1]["t1"] - t0) < 1e-6:
            out[-1]["t1"] = t1
        else:
            out.append({"v": viseme, "t0": t0, "t1": t1})
    for span in out:  # round only at the end so merging uses exact bounds
        span["t0"] = round(span["t0"], 4)
        span["t1"] = round(span["t1"], 4)
    return out


def oculus_visemes_from_timings(timings: Sequence[Any]) -> list[dict[str, Any]]:
    """Same folding as visemes_from_timings, onto the RPM/Oculus-15 set."""
    return visemes_from_timings(timings, OCULUS_VISEME_BY_PHONEME)


QUIET = 0.05        # of the loudest moment (-26 dB): nothing left to hear
WINDOW_S = 0.01
RELEASE_S = 0.03    # the mouth closes just after the sound


def close_when_silent(spans: list[dict[str, Any]], audio: np.ndarray,
                      sample_rate: int) -> list[dict[str, Any]]:
    """End the last sound before a pause where it can no longer be heard.

    Kokoro counts the pause after a sentence as part of its last phoneme (up
    to 0.6 s with some voices), which held the mouth open in silence (R-6).
    """
    size = max(1, int(sample_rate * WINDOW_S))
    count = len(audio) // size
    if count == 0:
        return spans
    blocks = np.asarray(audio[:count * size], np.float32).reshape(count, size)
    level = np.sqrt(np.mean(blocks ** 2, axis=1))
    loud = np.nonzero(level > QUIET * level.max())[0]
    out = []
    for i, span in enumerate(spans):
        pause_next = i + 1 == len(spans) or spans[i + 1]["v"] == SILENCE
        if span["v"] != SILENCE and pause_next:
            heard = loud[(loud + 1) * WINDOW_S > span["t0"]]
            heard = heard[heard * WINDOW_S < span["t1"]]
            end = (heard[-1] + 1) * WINDOW_S if len(heard) else span["t0"]
            span = {**span, "t1": round(
                min(span["t1"], float(end) + RELEASE_S), 4)}
        out.append(span)
    return out
