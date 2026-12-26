"""Tests for the streamed-text SentenceSplitter: abbreviations,
decimals, initials, quotes, one-character-at-a-time streaming and the
long-text safety valve."""
from __future__ import annotations

from src.sentences import SentenceSplitter


def collect(pieces: list[str]) -> list[str]:
    """Feed pieces whole, return every sentence (feed + flush)."""
    sp = SentenceSplitter()
    out: list[str] = []
    for p in pieces:
        out.extend(sp.feed(p))
    out.extend(sp.flush())
    return out


def test_three_sentences():
    assert collect(["Hello there. How are you? I'm fine!"]) == [
        "Hello there.", "How are you?", "I'm fine!"]


def test_abbreviation_and_decimal_survive():
    assert collect(["Dr. Smith paid 3.5 dollars. Okay."]) == [
        "Dr. Smith paid 3.5 dollars.", "Okay."]


def test_short_first_sentence_merges():
    # "Hi!" is shorter than min_chars: not a boundary, merges with the rest.
    assert collect(["Hi! How can I help?"]) == ["Hi! How can I help?"]


def test_short_but_allowed_first_sentence():
    # 5 chars >= min_chars: "Sure." goes out alone, first audio not delayed.
    assert collect(["Sure.", " Here you go"]) == ["Sure.", "Here you go"]


def test_no_whitespace_means_no_boundary():
    assert collect(["a.", "b."]) == ["a.b."]


def test_quote_after_terminal():
    assert collect(['He said "go." Then left.']) == [
        'He said "go."', "Then left."]


def test_initials_do_not_split():
    assert collect(["J. K. Rowling wrote it. Yes."]) == [
        "J. K. Rowling wrote it.", "Yes."]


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


def test_char_by_char_streaming_matches_whole():
    text = 'Sure. Dr. Jones said "go." Then J. K. Rowling paid 3.5 dollars!'
    whole = collect([text])
    sp = SentenceSplitter()
    streamed: list[str] = []
    for ch in text:
        streamed.extend(sp.feed(ch))
    streamed.extend(sp.flush())
    assert streamed == whole


def test_sentences_emitted_live_not_at_flush():
    """The whole point: sentence 2 comes back during streaming, so Kokoro
    can start it while the LLM still generates sentence 3."""
    sp = SentenceSplitter()
    assert sp.feed("First sentence. Second one. Third") == [
        "First sentence.", "Second one."]


def test_speakable_drops_markup_and_emoji_only():
    from src.sentences import speakable
    assert speakable("**Sure!** Use `print` \U0001f600") == "Sure! Use print"
    assert speakable("## A title") == "A title"
    assert speakable("C# has snake_case, and 2 * 3 is 6.") \
        == "C# has snake_case, and 2 * 3 is 6."
    assert speakable("\U0001f44d\ufe0f") == "" and speakable("...") == ""
