"""Tests for the streamed-text SentenceSplitter: abbreviations,
decimals, initials, quotes, one-character-at-a-time streaming and the
long-text safety valve."""
from __future__ import annotations

import pytest

from src.sentences import SentenceSplitter


def collect(pieces: list[str]) -> list[str]:
    """Feed pieces whole, return every sentence (feed + flush)."""
    sp = SentenceSplitter()
    out: list[str] = []
    for p in pieces:
        out.extend(sp.feed(p))
    out.extend(sp.flush())
    return out


@pytest.mark.parametrize("text, sentences", [
    ("Hello there. How are you? I'm fine!",
     ["Hello there.", "How are you?", "I'm fine!"]),
    ("Dr. Smith paid 3.5 dollars. Okay.",
     ["Dr. Smith paid 3.5 dollars.", "Okay."]),
    # shorter than min_chars: not a boundary, merges with the rest
    ("Hi! How can I help?", ["Hi! How can I help?"]),
    # just long enough: goes out alone, the first audio is not delayed
    ("Sure. Here you go", ["Sure.", "Here you go"]),
    ("a.b.", ["a.b."]),
    ('He said "go." Then left.', ['He said "go."', "Then left."]),
    ("J. K. Rowling wrote it. Yes.", ["J. K. Rowling wrote it.", "Yes."])])
def test_sentences(text, sentences):
    """The same whether the text comes at once or in single characters."""
    assert collect([text]) == sentences
    assert collect(list(text)) == sentences


def test_safety_valve_chunks_long_text():
    text = "word " * 400  # 2000 chars, no punctuation at all
    out = collect([text])
    assert out, "no chunks"
    assert all(len(chunk) <= 240 for chunk in out)
    assert " ".join(out).split() == text.split()  # no content lost


def test_boundary_released_by_next_piece():
    sp = SentenceSplitter()
    assert sp.feed("It works.") == []      # next char unknown: wait
    assert sp.feed(" Next") == ["It works."]
    # during streaming, not only at the flush
    assert sp.feed(" one. Second one. Third") == ["Next one.", "Second one."]


def test_speakable_drops_markup_and_emoji_only():
    from src.sentences import speakable
    assert speakable("**Sure!** Use `print` \U0001f600") == "Sure! Use print"
    assert speakable("## A title") == "A title"
    assert speakable("C# has snake_case, and 2 * 3 is 6.") \
        == "C# has snake_case, and 2 * 3 is 6."
    assert speakable("\U0001f44d\ufe0f") == "" and speakable("...") == ""
