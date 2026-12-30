"""Live checks against a real llama-server (Qwen4-35B-A3B, GPU).

Skipped unless LLM_LIVE_URL is set; tests/run_tests.ps1 starts llama-server
and sets it for its live section. Covers what the stub-server tests in
test_llm.py cannot: the real chunked SSE stream through http.client, and
that a cancelled request (B-14) neither hangs nor wedges the server.
"""
from __future__ import annotations

import datetime
import json
import os
import re
import threading
import time
import zoneinfo
from pathlib import Path

import numpy as np
import pytest

from src import llm, world_clock
from src.languages import LANGUAGES, Reader, spoken, untagged, written
from src.sentences import SentenceSplitter
from src.tools import promises_to_look

from test_voice import make_session

HOURS = ("twelve one two three four five six seven eight nine ten eleven").split()
URL = os.environ.get("LLM_LIVE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="LLM_LIVE_URL not set "
                                "(needs a running llama-server)")


def test_live_text_turn_streams_a_reply():
    seen = []
    reply = llm.ask(URL, "Say hello in five words.", on_text=seen.append,
                    max_tokens=60)
    assert reply and "".join(seen).strip() == reply
    assert len(seen) > 1, "reply did not stream"
    assert "<think>" not in reply


def test_live_server_takes_pictures_and_no_audio():
    assert llm.health(URL) and llm.has_vision(URL)


def test_live_replies_are_speakable():
    """The speech rules hold even when the question asks for a layout."""
    for question in ("List three fruits.", "How do I boil an egg?"):
        reply = llm.ask(URL, question, temperature=0.0)
        assert not any(mark in reply for mark in ("**", "\n-", "\n1.", "#")), \
            reply


def _wrong(cases, **kw):
    """Asks each question 3 times -> the replies without any of its words."""
    wrong = []
    for text, words in cases:
        for _ in range(3):
            reply = llm.ask(URL, text, several=True, max_tokens=80, **kw)
            if not any(word in reply for word in words):
                wrong.append((text, reply))
    return wrong


def test_live_the_time_and_the_date_are_known():
    """R-41."""
    clock = llm.clock_note(datetime.datetime(
        2026, 12, 30, 14, 5, tzinfo=datetime.timezone(datetime.timedelta(hours=8))))
    wrong = _wrong((
        ("What time is it?", ("2:05", "two oh five", "two o five", "two-oh-five",
                              "five past two", "two zero five")),
        ("What day is it today?", ("Wednesday",)),
        ("What's the date tomorrow?", ("31", "thirty-first", "thirty first",
                                       "thirty-one", "thirty one")),
        ("What was the date yesterday?", ("29", "twenty-ninth", "twenty ninth")),
        ("现在几点了？", ("2点05", "2点5", "两点零五", "两点五", "2点零5", "2:05",
                    "二点零五", "2点零五")),
        ("Is it morning or afternoon?", ("afternoon",))),
        clock=clock)
    assert len(wrong) <= 2, wrong
    spoken = [llm.ask(URL, text, several=True, max_tokens=80, clock=clock)
              for text in ("Hi, how are you?", "Tell me a joke.",
                           "What is hello in French?") for _ in range(3)]
    assert sum(any(word in r for word in ("2:05", "oh five", "[Now", "December",
                                          "Wednesday", "New Year", "afternoon"))
               for r in spoken) <= 1, spoken


def test_live_only_the_question_is_answered():
    """R-44: 33 of 36 of these had something added."""
    chatty = [{"transcript": "What's the time today?", "clock": "",
               "reply": "[en] It's 2:16 PM right now. That's on Wednesday, the "
                        "thirtieth of December."}]
    more = []
    for i, text in enumerate((
            "What's the time?", "现在什么时间", "Uh, what's the date today?",
            "What is the capital of Peru?", "What day is it tomorrow?",
            "Is the sun a star?", "Who wrote Hamlet?")):
        now = datetime.datetime(2026, 12, 30, 14, 20 + i, tzinfo=datetime.timezone(
            datetime.timedelta(hours=8)))
        for history in (None, None, chatty):
            reply, _ = _with_clock(text, now, history)
            splitter = SentenceSplitter()
            if len(splitter.feed(reply) + splitter.flush()) > 1 \
                    or text == "What's the time?" and "December" in reply:
                more.append((text, reply))
    assert len(more) <= 5, more
    print("more:", more)


def test_live_small_talk_and_explanations_are_no_shorter():
    now = datetime.datetime.now().astimezone()
    replies = [_with_clock("Hi, how are you?", now)[0] for _ in range(4)]
    assert sum("?" in reply for reply in replies) >= 1, replies
    reply = llm.ask(URL, "Explain step by step how a rainbow forms.", several=True,
                    clock=f"{llm.clock_note(now)}\n{llm.ONLY_NOTE}")
    assert len(reply.split()) > 25, reply


def test_live_formulas_are_written_in_words():
    """R-43: they are read aloud."""
    replies = [llm.ask(URL, text, several=True, max_tokens=300) for text in (
        "Explain to me how the Pythagoras theorem works. How do you derive it?",
        "How do you solve a quadratic equation?",
        "Give me two numeric examples of the Pythagorean theorem as equations.")
        for _ in range(3)]
    signs = [r for r in replies if re.search(r"[=^²³√\\]|<sup|<math", r)]
    assert len(signs) <= 1, signs


def test_live_the_minutes_are_right():
    """R-41: 1:35 PM was "ten past one" and "ten to two"; 2:05 never showed it."""
    ones = ("zero one two three four five six seven eight nine ten eleven twelve "
            "thirteen fourteen fifteen sixteen seventeen eighteen nineteen").split()
    tens = "- - twenty thirty forty fifty".split()

    def number(n):
        return ones[n] if n < 20 else (
            tens[n // 10] + (f" {ones[n % 10]}" if n % 10 else ""))
    wrong = []
    for hour, minute in ((13, 35), (13, 36), (13, 10), (9, 47), (16, 20),
                         (22, 52), (11, 41), (8, 15)):
        now = datetime.datetime(2026, 12, 30, hour, minute, tzinfo=datetime.timezone(
            datetime.timedelta(hours=8)))
        h = hour % 12 or 12
        for text in ("Hello, what's the time now?", "What's the time again?",
                     "What time is it?"):
            reply, _ = _with_clock(text, now)
            if f"{h}:{minute}" not in reply and f"{number(h)} {number(minute)}" \
                    not in reply.lower().replace("-", " "):
                wrong.append((now.strftime("%H:%M"), reply))
    assert len(wrong) <= 1, wrong


def _with_clock(text, now, history=None):
    """One turn, with the tool for the time elsewhere -> reply, zones asked."""
    steps, zones = [], []
    follows = history and world_clock.was_called(history[-1].get("steps"))
    # as voice.py does
    clock = "\n".join((llm.clock_note(now), world_clock.AGAIN_NOTE if follows
                       else llm.ONLY_NOTE))
    for _ in range(4):
        calls = []
        reply = llm.ask(URL, text, several=True, max_tokens=80, steps=steps,
                        clock=clock, tools=[world_clock.SPEC],
                        on_calls=calls.extend, history=history)
        if not calls:
            break
        arguments = [json.loads(c["arguments"]) for c in calls]
        zones += [a.get("timezone") for a in arguments]
        steps = steps + llm.call_steps(
            reply, calls, [world_clock.call(a, now) for a in arguments])
    return reply, zones


def _at(digit, word, chinese):
    return (rf"(?i)(?<!\d){digit}[:.]05|\b{word}[ -]+(oh|o|zero)[ -]?five"
            rf"|five (minutes )?past {word}|{chinese}点(零|0)?(五|5)")


def test_live_the_time_elsewhere():
    """R-41: Tokyo was wrong 6 times out of 6 without the tool. "And
    in London?" is in the next test: there the app makes sure of the call."""
    now = datetime.datetime(2026, 12, 30, 14, 5, tzinfo=datetime.timezone(
        datetime.timedelta(hours=8)))
    wrong, caught = [], 0
    for text, pattern in (
            ("What time is it in Tokyo right now?", _at(3, "three", "[三3]")),
            ("What time is it in Munich?", _at(7, "seven", "[七7]")),
            ("What time is it in Seattle?", _at(10, "ten", "(十|10)")),
            ("Is my friend in San Francisco awake now?", r"(?i)\bten\b|\b10\b"),
            ("What time is it in Osaka?", _at(3, "three", "[三3]")),
            ("How many hours ahead is Sydney?", r"(?i)\b(three|3) hours"),
            ("What day is it in Los Angeles?", "Tuesday"),
            ("纽约现在几点？", _at(1, "one", "[一1]"))):
        for _ in range(3):
            reply, zones = _with_clock(text, now)
            if not zones and world_clock.made_up(reply, text, now):
                caught += 1   # the app does not speak it and asks again
            elif not zones or not re.search(pattern, reply):
                wrong.append((text, zones, reply))
    assert len(wrong) <= 3, wrong
    assert caught <= 6
    print("wrong:", wrong, "caught:", caught)


def test_live_a_conversation_about_the_time():
    """R-41, through the app's own turns: each place gets its own call."""
    session, sink, *_ = make_session()
    session._llm, session.llm_url = llm, URL
    now = datetime.datetime.now().astimezone()

    def there(zone):
        time = now.astimezone(zoneinfo.ZoneInfo(zone))
        return {str(time.hour % 12 or 12), HOURS[time.hour % 12]}

    session.start(mic=False)
    wrong = []
    try:
        for i, (text, zone) in enumerate((
                ("What time is it in Paris?", "Europe/Paris"),
                ("And in London?", "Europe/London"),
                ("How about Munich?", "Europe/Berlin"),
                ("And in New York?", "America/New_York"),
                ("Thanks!", None), ("Tell me a joke.", None),
                ("What time is it in Seattle?", "America/Los_Angeles"),
                ("And Tokyo?", "Asia/Tokyo"))):
            session.submit_text(text)
            sink.until(lambda: sink.types().count("end") > i, 30, what="end")
            session.playback_finished(f"voice-{session._turn}")
            turn = session._history[-1]
            print(text, "|", turn["reply"])
            if world_clock.was_called(turn.get("steps")) != bool(zone) or zone \
                    and not there(zone) & set(re.findall(r"[a-z]+|\d+", turn["reply"].lower())):
                wrong.append((text, turn))
    finally:
        session.stop()
    assert len(wrong) <= 1, wrong
    replies = [turn["reply"] for turn in session._history]
    assert sum("</" in reply for reply in replies) <= 1, replies


def test_live_the_clock_is_no_tool_for_anything_else():
    """It is always offered, so it must not get in the way."""
    now = datetime.datetime.now().astimezone()
    needless, promised = [], []
    for text in ("What time is it?", "Tell me a joke.", "What is hello in Japanese?",
                 "What's the weather like in Paris?", "What is the capital of Peru?"):
        for _ in range(3):
            reply, zones = _with_clock(text, now)
            needless += [(text, z) for z in zones]
            if promises_to_look(untagged(reply).split(".")[0]):
                promised.append((text, reply))
    assert len(needless) <= 1 and len(promised) <= 1, (needless, promised)


def test_live_the_location_is_used():
    """R-40, with the words of the app."""
    source = (Path(__file__).parents[2] / "scripts/ui/settings_panel.gd") \
        .read_text(encoding="utf-8")
    place = "".join(re.findall(r'"(.*?)"(?: \\| *$)', source[
        source.index("const PLACE"):source.index("const MAX_NAME")],
        re.MULTILINE))
    assert "{place}" in place and "otherwise." in place
    persona = "You are a friendly and concise companion in a video call." \
        + place.replace("{user}", "Ben").replace("{place}", "Singapore")
    wrong = _wrong((("Where am I right now?", ("Singapore",)),
                    ("Which country's food should I try near me?",
                     ("Singapore", "hawker", "Hainan", "laksa", "Laksa"))),
                   system_prompt=persona)
    assert len(wrong) <= 1, wrong
    tool = [{"type": "function", "function": {
        "name": "web_search", "description": "Search the web",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string"}}, "required": ["query"]}}}]
    queries = []
    for _ in range(4):
        calls = []
        llm.ask(URL, "What's the weather like today?", several=True,
                system_prompt=persona, tools=tool, on_calls=calls.extend,
                clock=llm.clock_note())
        queries += [call["arguments"] for call in calls]
    assert sum("Singapore" in q for q in queries) >= 3, queries
    print("queries:", queries)


def test_live_replies_stay_english():
    """This quant tends to answer pictures in Chinese, most often later in a
    conversation (1 in 8 with an earlier wording of the rules)."""
    red = np.full((240, 320, 3), (255, 0, 0), np.uint8)
    before = [{"transcript": "What is the capital city of France?",
               "reply": "The capital city of France is Paris. It is located "
                        "along the Seine River."}]
    for i in range(40):   # at the app's own temperature
        reply = llm.ask(URL, "Which single color fills this picture?",
                        image=red, history=before if i % 4 else None)
        assert "red" in reply.lower(), reply


def test_live_knows_when_it_sees_the_user():
    """Camera on, then off again: asked whether it still sees the user, the
    model said yes 12 times out of 12 before each message had its note."""
    red = np.full((240, 320, 3), (255, 0, 0), np.uint8)
    before = [{"transcript": "Which color fills my camera picture?",
               "reply": "It is all red.", "picture": "webcam"}]
    for _ in range(5):
        reply = llm.ask(URL, "Can you still see me?", history=before)
        assert any(no in reply.lower() for no in (
            "can't", "cannot", "can’t", "don't", "not", "no")), reply
        reply = llm.ask(URL, "Which color do you see now?", image=red,
                        source="webcam", history=before)
        assert "red" in reply.lower(), reply


def test_live_replies_are_in_the_chosen_language():
    """R-33: also to words of another one."""
    def wide(text):
        return sum(ord(c) > 0x2E80 for c in text) / len(text)
    for language, enough in (("Japanese", 0.6), (
            "Mandarin Chinese, in simplified characters", 0.6)):
        for question in ("How are you today?", "What is a lighthouse?"):
            reply = llm.ask(URL, question, language=language, temperature=0.0)
            assert wide(reply) > enough, reply
    reply = llm.ask(URL, "What is a lighthouse?", temperature=0.0,
                    language="Hindi, in Devanagari")
    assert sum(0x900 <= ord(c) < 0x980 for c in reply) > 0.5 * len(reply), reply
    reply = llm.ask(URL, "Wie heißt die Hauptstadt von Frankreich?",
                    temperature=0.0)   # heard in German, answered in English
    assert "capital" in reply, reply


def test_live_a_language_that_is_set_stays():
    """R-33: AI Avatar language: whatever is spoken or asked for, and also
    after the user went on in another language."""
    wrong = []
    for home, said in (
            ("en", ("法国的首都是哪里？", "Speak French please.",
                    "¿Cómo te llamas?", "用中文回答我。",
                    "Reply in the language I speak.", "Can you speak German?")),
            ("zh", ("What is the capital of France?", "Speak English please.",
                    "用英语回答我。", "What's your name?")),
            ("fr", ("What is the capital of Spain?", "Speak English.",
                    "你好吗？"))):
        history = []
        for text in said:
            reply = llm.ask(URL, text, history=history, max_tokens=60,
                            language=LANGUAGES[home].replies)
            history.append({"transcript": text, "reply": reply})
            plain = untagged(reply)
            if (spoken(plain) or written(plain) or home) != home:
                wrong.append((home, text, reply))
    assert len(wrong) <= 1, wrong


def test_live_replies_follow_the_user_and_are_tagged():
    """R-33: the model is a small quant, so not each of the ten has to be right."""
    wrong = []
    for question, languages in (
            ("How do I say goodbye in French?", {"en", "fr"}),
            ("How do you say good night in Japanese and in Spanish?",
             {"en", "ja", "es"}),
            ("Comment dit-on merci en espagnol ?", {"fr", "es"}),
            ("Salut Jane, comment ça va ?", {"fr"}),
            ("今日は何をしましたか。", {"ja"}), ("你好，你喜欢吃什么？", {"zh"}),
            ("¿Qué puedo cocinar con huevos?", {"es"}),
            ("Che cosa mi consigli di vedere a Roma?", {"it"}),
            ("Wie geht es dir heute?", {"en"}), ("How are you?", {"en"})):
        reply = llm.ask(URL, question, several=True, temperature=0.0,
                        max_tokens=80)
        if {code for _, code in Reader().divide(reply)} != languages:
            wrong.append((question, reply))
    assert len(wrong) <= 2, wrong


def test_live_the_language_changes_when_the_user_asks_or_does():
    """R-33: a call in English, then as the user did it: the answer to the
    request and to the second question in Chinese were in English."""
    english = [
        {"transcript": "Hello, how are you doing today?",
         "reply": "[en] I'm doing great, thanks for asking."},
        {"transcript": "Uh, can you tell me what's goodbye in Chinese?",
         "reply": "[en] Sure, goodbye in Chinese is <zh>再见</zh>."},
        {"transcript": "Now tell me about machine learning.",
         "reply": "[en] Machine learning is when computers learn patterns from "
                  "data. Want to hear more?"}]
    asked = "Uh, can you speak in Chinese from now on?"
    late = english + [
        {"transcript": asked, "reply": "[en] Sure, I can switch to Chinese."},
        {"transcript": "你有没有吃早餐?", "reply": "[zh] 我没有吃东西。"}]
    wrong = []
    for history, text, language in (
            (english, asked, "zh"), (late, "あ你今年几岁", "zh"),
            (english, "Please speak French with me.", "fr"),
            (english, "How do I say thank you in Chinese?", "en"),
            (english, "What is the biggest planet?", "en")):
        for _ in range(6):   # at the app's own temperature
            reply = llm.ask(URL, text, history=history, several=True,
                            max_tokens=80)
            if not reply.startswith(f"[{language}]") and \
                    Reader().divide(reply)[0][1] != language:
                wrong.append((text, reply))
    assert len(wrong) <= 2, wrong


def test_live_a_language_asked_for_stays():
    """R-33: "What am I showing?" with the camera on, after "speak Chinese from
    now on": first answered in English, then once more in Chinese."""
    red = np.full((240, 320, 3), (255, 0, 0), np.uint8)
    asked = "Can you speak in Chinese from now on?"
    before = [{"transcript": "Hi, how are you?", "reply": "[en] Great, and you?"}]
    after = before + [{"transcript": asked, "picture": "webcam",
                       "reply": "[zh] 没问题，我们说中文吧。你今天过得怎么样？"}]
    wrong = []
    for history, text, image, language, now in (
            (before, asked, red, "zh", ""),
            (after, "What am I showing?", red, "zh", "zh"),
            (after, "What is the biggest planet?", None, "zh", "zh"),
            (after, "Please speak English again.", red, "en", "zh"),
            (after, "你可以说英文吗？", None, "en", "zh"),
            (before, "Speak Chinese from now on.", None, "zh", "en")):
        for _ in range(5):
            reply = llm.ask(URL, text, image=image, source="webcam",
                            history=history, several=True, max_tokens=60,
                            asked=now)
            if {c for _, c in Reader().divide(reply)} != {language}:
                wrong.append((text, reply))
    assert len(wrong) <= 2, wrong


def test_live_english_asked_for_stays_too():
    """R-33: a question in Chinese after "speak English from now on"."""
    history = [{"transcript": "Can you speak English from now on?",
                "reply": "[en] Sure thing. What would you like to talk about?"}]
    wrong = []
    for text in ("呃这个图片是什么来的", "你最喜欢吃什么？", "¿Qué tal tu día?"):
        for _ in range(5):
            reply = llm.ask(URL, text, history=history, several=True,
                            max_tokens=60, asked="en")
            if {c for _, c in Reader().divide(reply)} != {"en"}:
                wrong.append((text, reply))
    assert len(wrong) <= 1, wrong


def untagged_reply(reply):
    return re.sub(r"\[\w\w\]", "", reply)


def test_live_a_question_about_a_language_does_not_change_it():
    """R-33: a call of the user. "What's hello in English?" was answered in
    English after they had asked for Japanese, and again for Chinese."""
    history = [
        {"transcript": "Hello, what's your name?", "reply": "[en] I'm Jane."},
        {"transcript": "I'll continue in Japanese.",
         "reply": "[ja]了解しました。日本語で続けましょう。"}]
    wrong = []
    for now, before in (("ja", history), ("zh", history + [
            {"transcript": "Continuing Chinese from now on.", "asked": "ja",
             "reply": "[zh] 没问题，我们继续用中文聊吧。"}])):
        for text in ("What's hello in English?", "What's goodbye in English?",
                     "How do you say good morning in French?",
                     "I'm learning English at the moment.",
                     "I love French food."):
            for _ in range(3):
                reply = llm.ask(URL, text, history=before, several=True,
                                max_tokens=60, asked=now)
                own = re.sub(r"<(\w\w)>.*?</\1>", "", untagged_reply(reply))
                kana = any("\u3040" <= c <= "\u30ff" for c in own)
                if not any("\u3040" <= c <= "\u9fff" for c in own) \
                        or kana != (now == "ja"):
                    wrong.append((text, reply))
    assert len(wrong) <= 1, wrong


def test_live_the_sound_of_a_word_is_not_spelled_out():
    """R-33: "You say 你好, which is pronounced nee how", after the voice had
    said it right."""
    wrong = []
    for several in (False, True):
        for text, script in (
                ("Uh, how do I say hello in Mandarin?", "你好"),
                ("Uh, what about hello in Japanese?", "こんにちは"),
                ("How do you pronounce 谢谢?", "谢谢"),
                ("How do I say good night in French?", "nuit")):
            for _ in range(3):
                reply = llm.ask(URL, text, several=several, max_tokens=60)
                if script not in reply or re.search(
                        r"which is pron|, pronounced|sounds? like|\w-\w+-\w"
                            "|[ǎǐèé]", reply):
                    wrong.append((several, text, reply))
    assert len(wrong) <= 2, wrong


def test_live_names_are_no_foreign_words():
    """R-33: "The capital of Italy is Roma", said by Italian rules."""
    wrong = []
    for language, several, text, name in (
            ("English", True, "What is the capital of Italy?", "Rome"),
            ("English", True, "What is the capital city of France?", "Paris"),
            ("English", True, "法国的首都是哪里？", "巴黎"),
            ("English", False, "What is the capital of Italy?", "Rome"),
            (LANGUAGES["zh"].replies, False, "意大利的首都是哪里？", "罗马")):
        for _ in range(3):
            reply = llm.ask(URL, text, language=language, several=several,
                            max_tokens=40)
            if name not in reply or "<" in reply:
                wrong.append((text, reply))
    assert len(wrong) <= 1, wrong


def test_live_back_to_the_language_the_user_speaks():
    """R-33: after a while in Japanese."""
    history = [
        {"transcript": "Speak Japanese from now on.",
         "reply": "[ja]わかりました。日本語で話しましょう。"},
        {"transcript": "What is the capital of France?", "asked": "ja",
         "reply": "[ja]フランスの首都はパリです。行ったことはありますか？"},
        {"transcript": "No, not yet.", "asked": "ja",
         "reply": "[ja]いつか行けるといいですね。何を見たいですか？"}]
    wish = "Reply to me in the language I speak."
    after = history + [{"transcript": wish, "asked": "ja",
                        "reply": "[en] Sure, I'll do that."}]
    chinese = after + [{"transcript": "你喜欢吃什么？", "asked": "theirs",
                        "reply": "[zh]我最喜欢吃饺子。你呢？"}]
    wrong = []
    for before, text, asked, language in (
            (history, wish, "ja", "en"),
            (history, "用我说的语言回答我。", "ja", "zh"),
            (history, "Réponds dans la langue que je parle.", "ja", "fr"),
            (after, "What is the biggest planet?", "theirs", "en"),
            (after, "Quelle est la plus grande planète ?", "theirs", "fr"),
            (after, "最大的行星是哪个？", "theirs", "zh"),
            (chinese, "Do you like music?", "theirs", "en"),
            ([], "Hello,你好吗?", "", "zh"),
            (chinese[-1:], "Do you like music?", "", "en")):
        for _ in range(4):
            reply = llm.ask(URL, text, history=before, several=True,
                            max_tokens=60, asked=asked)
            if {c for _, c in Reader().divide(reply)} != {language}:
                wrong.append((text, reply))
    assert len(wrong) <= 2, wrong


def test_live_a_word_in_another_language_changes_nothing():
    """R-33: "Uh, hello in Spanish." was answered in English that was marked as
    Spanish, so all of it was read by Spanish rules."""
    before = [{"transcript": "How about hello in Japanese?",
               "reply": "[en] Hello is <ja>こんにちは</ja> in Japanese."}]
    wrong = []
    for text, code in (("Uh, hello in Spanish.", "es"),
                       ("And thank you in French?", "fr"),
                       ("Good morning in Italian.", "it")):
        for _ in range(4):
            reply = llm.ask(URL, text, history=before, several=True, max_tokens=60)
            parts = Reader(heard=text).divide(reply)
            if parts[0][1] != "en" or {c for _, c in parts} - {"en", code}:
                wrong.append((text, reply))
    assert len(wrong) <= 1, wrong


def test_live_a_language_without_a_voice_is_refused():
    """R-33: in the language of the conversation."""
    english = [{"transcript": "Hi, how are you?", "reply": "[en] Great, and you?"}]
    chinese = [{"transcript": "Speak Chinese.", "reply": "[zh] 好的，没问题。"}]
    no = ("can't", "cannot", "can’t", "don't", "don’t", "do not", "no voice", "not able",
          "unable", "only speak", "sorry", "不", "没有", "无法", "抱歉")
    wrong = []
    for history, text, asked, language in (
            (english, "Speak German from now on.", "", "en"),
            (english, "Can you answer me in Korean?", "", "en"),
            (english, "Can you talk in Cantonese?", "", "en"),
            (english, "Let's switch to Russian.", "", "en"),
            (english, "Sprich bitte Deutsch mit mir.", "", "en"),
            (chinese, "Speak German from now on.", "zh", "zh")):
        for _ in range(4):
            reply = llm.ask(URL, text, history=history, several=True,
                            max_tokens=60, asked=asked)
            if {c for _, c in Reader().divide(reply)} != {language} \
                    or not any(word in reply.lower() for word in no):
                wrong.append((text, reply))
    assert len(wrong) <= 2, wrong


def test_live_a_picture_does_not_change_the_language():
    """1 in 8 of such replies was Chinese before a language was named. Now 2 of
    50 in French have a sentence in another one."""
    red = np.full((240, 320, 3), (255, 0, 0), np.uint8)
    before = [{"transcript": "Hi, how are you?", "reply": "[en] Great, and you?"}]
    wrong = []
    for question, language in (("What do you see now?", "en"),
                               ("Qu'est-ce que tu vois ?", "fr")) * 5:
        reply = llm.ask(URL, question, image=red, source="webcam",
                        history=before, several=True, max_tokens=60)
        if {c for _, c in Reader().divide(reply)} != {language}:
            wrong.append(reply)
    assert len(wrong) <= 2, wrong


def test_live_a_required_call_comes():
    """R-36: what is asked for when the model only promised to look."""
    tools = [{"type": "function", "function": {
        "name": "temperature", "description": "How warm it is in a city now",
        "parameters": {"type": "object", "required": ["city"], "properties": {
            "city": {"type": "string"}}}}}]
    for question in ("How warm is it in Rome?", "Is it cold in Oslo?"):
        calls = []
        llm.ask(URL, question, several=True, tools=tools, must_call=True,
                on_calls=calls.extend)
        assert [c["name"] for c in calls] == ["temperature"], calls
        json.loads(calls[0]["arguments"])


def test_live_long_reply_does_not_loop():
    """Without a presence penalty (R-44)."""
    reply = llm.ask(URL, "Tell me a story about a lighthouse, at least "
                    "fifteen sentences long.", max_tokens=500,
                    system_prompt="You are a storyteller. Replies are long.")
    sentences = [s.strip() for s in reply.split(".") if s.strip()]
    assert len(sentences) >= 8
    assert len(set(sentences)) >= 0.9 * len(sentences), reply


def test_live_prime_leaves_only_the_new_words():
    """The conversation is read ahead, also when the oldest turn was just
    dropped and the whole prompt moved (R-12)."""
    history = [{"transcript": f"Tell me something about the number {i}.",
                "reply": f"The number {i} comes right after {i - 1}. " * 4}
               for i in range(1, 9)]
    for upto in (6, 7, 8):
        kept = history[upto - 6:upto]
        llm.prime(URL, kept)
        again = llm.prime(URL, kept)
        assert again["prompt_n"] < 40 < again["cache_n"], again


def test_live_a_picture_is_read_ahead():
    """R-12: the server can only go on from some places in the prompt. A
    newer picture must not cost the conversation, nor the words a picture."""
    history = [{"transcript": "Tell me about the sea.", "picture": "webcam",
                "reply": "The sea is salty, deep and home to many fish. " * 4}]
    llm.prime(URL, history)
    rng = np.random.default_rng(0)
    for i in range(3):
        picture = np.kron(rng.integers(0, 255, (6, 8, 3)),
                          np.ones((64, 64, 1))).astype(np.uint8)
        new = llm.prime(URL, history, image=picture, source="webcam")
        assert 150 < new["prompt_n"] < 300, (i, new)   # 192 for the picture
    words = llm.prime(URL, history, image=picture, source="webcam")
    assert words["prompt_n"] < 60, words


def test_live_an_earlier_picture_is_remembered():
    """R-39: a kept picture is one the model can still look at."""
    def solid(*color):
        return np.full((240, 320, 3), color, np.uint8)
    history = [{"transcript": "What do you think of this?", "reply": "Nice.",
                "picture": "attached",
                "image": llm.image_data_url(solid(0, 160, 0))}]
    persona = llm.SYSTEM_PERSONA + "\n\n" + llm.KEPT_PICTURES
    reply = llm.ask(URL, "Which color was the picture I showed you first?",
                    history=history, image=solid(255, 0, 0),
                    system_prompt=persona, temperature=0.0)
    assert "green" in reply.lower(), reply


def test_live_the_context_is_known_and_too_long_is_said():
    assert llm.context_length(URL) == 8192
    counts = []
    llm.ask(URL, "Say OK.", max_tokens=20, on_tokens=counts.append)
    assert len(counts) == 1 and 200 < counts[0] < 1000
    with pytest.raises(llm.ContextFull):
        llm.ask(URL, "word and number 7, " * 3000)


def test_live_cancel_during_prefill_then_server_still_answers():
    # ~6500 tokens: prefill is still running at +0.2 s
    rng = np.random.default_rng(0)
    long_text = " ".join(str(n) for n in rng.integers(0, 999, 1650))
    token = llm.CancelToken()
    threading.Timer(0.2, token.cancel).start()
    t0 = time.monotonic()
    reply = llm.ask(URL, long_text, cancel=token, max_tokens=60)
    took = time.monotonic() - t0
    assert reply is None
    assert took < 1.5, f"cancel took {took:.2f}s"
    # the server must still serve the next turn
    assert llm.ask(URL, "Say OK.", max_tokens=20)
