"""Tests for finding the avatar's name in what was said (R-35)."""
import pytest

from src.wake import called, goodbye


@pytest.mark.parametrize("text, name, language, expected", [
    ("Jane, what time is it?", "Jane", "en", True),
    ("Hey Jayne.", "Jane", "en", True),
    ("I said, JANE!", "Jane", "en", True),
    ("Jane's here", "Jane", "en", True),
    ("Hi Jon, are you there?", "John", "en", True),
    ("Join us in the lane in January.", "Jane", "en", False),
    ("Join the others.", "John", "en", False),
    ("What time is it?", "Jane", "en", False),
    ("", "Jane", "en", False),
    ("Max, stop.", "Max Power", "en", True),
    ("Hello Max Power.", "Max Power", "en", True),
    ("The power is out.", "Max Power", "en", False),
    ("Al, hello", "Al", "en", True),
    ("All of them", "Al", "en", False),
    ("Hola, José, ¿qué tal?", "Jose", "es", True),
    ("小艾，今天天气怎么样？", "小爱", "zh", True),
    ("今天天气怎么样？", "小爱", "zh", False),
    ("Jane，你好。", "Jane", "zh", True),
    # another language than the predominant one
    ("晓爱，你好吗？", "小爱", "en", True),
    ("ジェーン、元気ですか。", "じぇーん", "en", True),
    ("Salut Jane, ça va ?", "Jane", "zh", True),
    ("ジェーン、元気ですか。", "じぇーん", "ja", True),
    ("元気ですか。", "ジェーン", "ja", False),
    ("제인아, 안녕", "제인", "ko", True),
    ("anything", "", "en", True),
])
def test_the_name_wakes(text, name, language, expected):
    assert called(text, name, language) is expected


@pytest.mark.parametrize("text, name, language, expected", [
    ("Bye, Jane.", "Jane", "en", True),
    ("Okay, good night Jane, thank you.", "Jane", "en", True),
    ("Goodbye Max Power!", "Max Power", "en", True),
    ("Bye.", "Jane", "en", False),
    ("Jane, tell me how to say goodbye in French.", "Jane", "en", False),
    ("Jane, what is a byelaw?", "Jane", "en", False),
    ("Adiós, Jane.", "Jane", "es", True),
    ("再见，小爱。", "小爱", "zh", True),
    ("小爱，法国人说再见的时候会说什么呢？", "小爱", "zh", False),
    ("ジェーン、おやすみ。", "ジェーン", "ja", True),
])
def test_a_goodbye_with_the_name_sends_it_to_sleep(text, name, language,
                                                   expected):
    assert goodbye(text, name, language) is expected
