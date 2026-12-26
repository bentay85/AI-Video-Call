from types import SimpleNamespace

import numpy as np
from kokoro_onnx.config import get_vocab

from src.visemes import (
    EXTEND_PREV,
    MERGE_NEXT,
    OCULUS_VISEME_BY_PHONEME,
    SILENCE,
    VISEME_BY_PHONEME,
    close_when_silent,
    oculus_visemes_from_timings,
    phoneme_viseme,
    phoneme_viseme_oculus,
    visemes_from_timings,
)


def T(phoneme: str, start: float, end: float) -> SimpleNamespace:
    return SimpleNamespace(phoneme=phoneme, start=start, end=end)


def test_every_model_vocabulary_phoneme_is_mapped():
    """Both mappings must stay total over the model's vocabulary."""
    vocab = get_vocab()
    for name, mapping in (
        ("VRM", VISEME_BY_PHONEME),
        ("oculus", OCULUS_VISEME_BY_PHONEME),
    ):
        unmapped = [ph for ph in vocab if ph not in mapping]
        assert unmapped == [], f"{name}: unmapped phonemes: {unmapped!r}"


def test_both_maps_cover_the_same_token_set():
    assert set(VISEME_BY_PHONEME) == set(OCULUS_VISEME_BY_PHONEME)


def test_viseme_classes_are_vrm_presets():
    for viseme in VISEME_BY_PHONEME.values():
        assert viseme in {"aa", "ee", "ih", "oh", "ou", SILENCE,
                          MERGE_NEXT, EXTEND_PREV}


def test_viseme_classes_are_oculus_15():
    # The 14 mouth visemes Ready Player Me GLBs carry as viseme_* blend
    # shapes, plus sil; aa and sil exist in both spellings.
    for viseme in OCULUS_VISEME_BY_PHONEME.values():
        assert viseme in {"aa", "E", "I", "O", "U", "PP", "FF", "TH", "DD",
                          "kk", "CH", "SS", "nn", "RR", SILENCE,
                          MERGE_NEXT, EXTEND_PREV}


def test_vowels_map_to_matching_visemes():
    assert phoneme_viseme("ɑ") == "aa"
    assert phoneme_viseme("i") == "ih"
    assert phoneme_viseme("u") == "ou"
    assert phoneme_viseme("ɛ") == "ee"
    assert phoneme_viseme("o") == "oh"


def test_marks_fold_into_neighbours():
    assert phoneme_viseme("ˈ") == MERGE_NEXT
    assert phoneme_viseme("ː") == EXTEND_PREV
    assert phoneme_viseme("h") == "aa"


def test_consecutive_same_visemes_merge():
    timings = [T("ə", 0.0, 0.1), T("ɑ", 0.1, 0.3), T("n", 0.3, 0.4)]
    out = visemes_from_timings(timings)
    assert out == [{"v": "aa", "t0": 0.0, "t1": 0.3},
                   {"v": "ee", "t0": 0.3, "t1": 0.4}]


def test_marks_do_not_create_spans_and_spans_stay_sorted():
    timings = [T("ˈ", 0.0, 0.02), T("h", 0.02, 0.1), T("ɑ", 0.1, 0.2),
               T("ː", 0.2, 0.3), T(" ", 0.3, 0.5), T("m", 0.5, 0.6)]
    out = visemes_from_timings(timings)
    assert [v["v"] for v in out] == ["aa", "sil", "ou"]
    assert out[0] == {"v": "aa", "t0": 0.02, "t1": 0.3}  # h+ɑ+ː merged
    for a, b in zip(out, out[1:]):
        assert a["t1"] <= b["t0"]


def test_oculus_consonant_classes():
    assert phoneme_viseme_oculus("m") == "PP"
    assert phoneme_viseme_oculus("f") == "FF"
    assert phoneme_viseme_oculus("θ") == "TH"
    assert phoneme_viseme_oculus("t") == "DD"
    assert phoneme_viseme_oculus("ʧ") == "CH"
    assert phoneme_viseme_oculus("s") == "SS"
    assert phoneme_viseme_oculus("n") == "nn"
    assert phoneme_viseme_oculus("ɹ") == "RR"
    assert phoneme_viseme_oculus("k") == "kk"


def test_oculus_vowel_classes():
    assert phoneme_viseme_oculus("æ") == "aa"
    assert phoneme_viseme_oculus("ɪ") == "I"
    assert phoneme_viseme_oculus("ɛ") == "E"
    assert phoneme_viseme_oculus("ɔ") == "O"
    assert phoneme_viseme_oculus("u") == "U"


def test_oculus_diphthong_letters_keep_a_viseme():
    """Unlike the VRM map, glide letters must not open mouth-closed gaps."""
    timings = [T("s", 0.0, 0.05), T("A", 0.05, 0.15), T("m", 0.15, 0.2)]
    out = oculus_visemes_from_timings(timings)
    assert [v["v"] for v in out] == ["SS", "E", "PP"]


def test_oculus_folding_merges_runs_and_extends_marks():
    timings = [T("t", 0.0, 0.05), T("ə", 0.05, 0.15), T("ː", 0.15, 0.2),
               T(" ", 0.2, 0.4), T("b", 0.4, 0.5), T("ɔ", 0.5, 0.6)]
    out = oculus_visemes_from_timings(timings)
    assert out == [
        {"v": "DD", "t0": 0.0, "t1": 0.05},
        {"v": "aa", "t0": 0.05, "t1": 0.2},
        {"v": "sil", "t0": 0.2, "t1": 0.4},
        {"v": "PP", "t0": 0.4, "t1": 0.5},
        {"v": "O", "t0": 0.5, "t1": 0.6},
    ]


def test_mouth_closes_with_the_sound_not_with_the_phoneme():
    """The voice counts the pause after a sentence as its last phoneme: the
    mouth stayed open for half a second of silence."""
    rate = 24000
    audio = np.zeros(int(rate * 2.0), np.float32)
    audio[int(rate * 0.1):int(rate * 0.5)] = 0.4    # "two"
    audio[int(rate * 1.0):int(rate * 1.4)] = 0.4    # "sea"
    spans = [{"v": "DD", "t0": 0.1, "t1": 0.2},
             {"v": "U", "t0": 0.2, "t1": 0.9},      # then a comma
             {"v": "sil", "t0": 0.9, "t1": 1.0},
             {"v": "SS", "t0": 1.0, "t1": 1.2},
             {"v": "I", "t0": 1.2, "t1": 1.95},
             {"v": "sil", "t0": 1.95, "t1": 2.0}]
    out = close_when_silent(spans, audio, rate)
    assert [s["v"] for s in out] == [s["v"] for s in spans]
    assert [s["t0"] for s in out] == [s["t0"] for s in spans]
    ends = [s["t1"] for s in out]
    np.testing.assert_allclose(ends, [0.2, 0.53, 1.0, 1.2, 1.43, 2.0],
                               atol=0.011)
    assert close_when_silent(spans, np.zeros(0, np.float32), rate) == spans
