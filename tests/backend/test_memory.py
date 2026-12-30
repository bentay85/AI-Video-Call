"""Tests for what Qwen4 remembers (R-39)."""
import logging

from src.memory import (EMPTY_TO, Memory, picture_tokens, text_tokens,
                        turn_tokens)


def filled(turns, options=None, length=8192, pictures=False, words=40):
    memory = Memory()
    memory.length = length
    memory.configure(options)
    for i in range(turns):
        memory.add(f"question {i}", "word " * words, "webcam" if pictures else "",
                   f"data:{i}" if pictures else None, 500_000)
        memory.trim(400, 300)
    return memory


def test_a_fixed_number_of_turns_is_kept():
    assert [t["transcript"] for t in filled(
        8, {"history": "turns"}).turns] == [
        f"question {i}" for i in range(2, 8)], "six"
    assert len(filled(8, {"history": "turns", "turns": 3}).turns) == 3
    assert len(filled(30, {"history": "turns", "turns": 25}).turns) == 25


def test_all_that_fits_is_kept_by_default():
    assert len(filled(30).turns) == 30
    assert len(filled(300).turns) < 150


def test_the_language_asked_for_can_be_given_up():
    memory = Memory()
    memory.add("Speak Japanese.", "[ja] はい。", "")
    memory.add("Reply in the language I speak.", "[en] Sure.", "")
    memory.add("What now?", "[en] Lunch.", "")
    assert memory.asked == "theirs" == memory.turns[-1]["asked"]
    memory.add("Speak Chinese.", "[zh] 好的。", "")
    assert memory.asked == "zh"


def test_the_language_asked_for_outlives_its_turn():
    memory = Memory()
    memory.configure({"history": "turns"})
    memory.add("Speak Chinese.", "[zh] 好的。", "")
    assert memory.asked == "zh" and "asked" not in memory.turns[0]
    for _ in range(8):
        memory.add("And now?", "[zh] 好的。", "")
        memory.trim(400, 300)
    assert "Speak Chinese." not in [t["transcript"] for t in memory.turns]
    assert memory.asked == "zh" and memory.turns[-1]["asked"] == "zh"
    memory.add("Speak English.", "[en] Sure.", "")
    assert memory.asked == "en" and memory.turns[-1]["asked"] == "zh"


def test_a_full_context_drops_a_good_part_at_once(caplog):
    memory = Memory()
    memory.length = 2000
    memory.configure({"history": "full"})
    sizes = []
    with caplog.at_level(logging.INFO, "backend.memory"):
        for i in range(60):
            memory.add(f"question {i}", "word " * 40, "")
            memory.trim(400, 300)
            sizes.append(len(memory.turns))
            assert memory.tokens(400) < 2000 - 300
    assert max(sizes) > 6, "not a fixed number"
    drops = [i for i in range(1, 60) if sizes[i] <= sizes[i - 1]]
    assert 1 < len(drops) < 20, "rarely, not before every reply"
    assert memory.turns[-1]["transcript"] == "question 59"
    assert caplog.text.count("context full (2000 tokens)") == len(drops)


def test_a_fixed_number_that_does_not_fit_drops_too():
    memory = filled(50, {"history": "turns", "turns": 200}, length=2000)
    assert 1 < len(memory.turns) < 30 and memory.tokens(400) < 1700


def test_pictures_are_kept_as_set():
    def shown(pictures, turns=6):
        memory = filled(turns, {"pictures": pictures}, length=65536,
                        pictures=True)
        return [t.get("image") for t in memory.turns]
    assert shown(1) == [None] * 6, "only the one being answered"
    # with the one of the next turn it is three
    assert shown(3) == [None] * 4 + ["data:4", "data:5"]
    assert shown(0) == [f"data:{i}" for i in range(6)]
    memory = filled(3, {"pictures": 0}, pictures=True)
    memory.configure({"pictures": 1})
    memory.trim(400, 300)
    assert not any("image" in t for t in memory.turns)
    assert all(t["picture"] == "webcam" for t in memory.turns), "its note stays"


def test_old_pictures_go_before_old_words():
    memory = filled(40, {"history": "full", "pictures": 0}, length=6000,
                    pictures=True, words=10)
    assert len(memory.turns) == 40, "no word was lost"
    kept = ["image" in t for t in memory.turns]
    assert kept == sorted(kept) and sum(kept) < 12, "at most the latest"


def test_the_servers_count_corrects_the_estimate():
    memory = filled(5)
    guess = memory.tokens(400)
    memory.learn(2 * guess, guess)
    assert abs(memory.tokens(400) - 2 * guess) < 5
    memory.learn(0, guess)
    assert abs(memory.tokens(400) - 2 * guess) < 5, "no count: nothing learned"


def test_a_refused_request_halves_the_history():
    memory = filled(5)
    assert memory.shrink() and len(memory.turns) == 2
    assert memory.shrink() and memory.shrink() and memory.turns == []
    assert not memory.shrink()


def test_a_huge_last_turn_does_not_loop():
    memory = Memory()
    memory.configure({"history": "full"})
    memory.add("x" * 100_000, "y", "")
    memory.trim(400, 300)
    assert len(memory.turns) == 1


def test_nonsense_options_are_ignored():
    memory = Memory()
    memory.configure({"history": "never", "turns": "many", "pictures": -4,
                      "length": 3})
    assert memory.options == {"history": "full", "turns": 6, "pictures": 0}
    memory.configure(None)
    assert memory.options["pictures"] == 1 and not memory.keeps_pictures


def test_estimates():
    assert text_tokens("你好世界") >= 4 > text_tokens("abcd") - 8
    assert 450 < picture_tokens(500_000) < 600
    assert turn_tokens({"transcript": "a", "reply": "b"}) < 60
    assert 0.3 < EMPTY_TO < 0.8
