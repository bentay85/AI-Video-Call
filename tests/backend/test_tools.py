"""Tests for tools through MCP (R-36): real servers, started as a command and
over HTTP. What Qwen4 makes of them is in test_voice_live.py."""
import datetime
import json
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from src import llm as llm_module
from src import tools as tools_module
from src import world_clock
from src.tools import (SEARCH, ServerConfig, ToolBox, may_open, read_config,
                       result_text, sources, split_command)

from test_voice import _wait_for, make_session

SERVER = Path(__file__).with_name("mcp_server.py")
COMMAND = f'"{sys.executable}" "{SERVER}" stdio'


@pytest.fixture(scope="module")
def box():
    toolbox = ToolBox()
    toolbox.configure([ServerConfig("Test", f"TEST_VALUE=42 {COMMAND}")])
    assert _wait_for(lambda: toolbox.status()[0]["state"] == "ready", 20), \
        toolbox.status()
    yield toolbox
    toolbox.close()


def test_what_the_client_sends():
    configs = read_config({"search": True, "servers": [
        {"name": " Home ", "target": "http://x/mcp", "token": "secret"},
        {"name": "Home", "target": "second of that name"},
        {"name": "", "target": "npx x"}, "nonsense",
        {"name": "Files", "target": "npx files", "ask": False}]})
    assert [c.name for c in configs] == [SEARCH, "Home", "Files"]
    assert [c.is_url for c in configs] == [True, True, False]
    assert [c.ask for c in configs] == [True, True, False]
    assert "secret" not in repr(configs)
    assert read_config({"search": "yes", "servers": None}) == []


def test_commands_are_split_as_windows_writes_them():
    assert split_command(r'KEY=a B="b c" "C:\Program Files\x.exe" -y C:\tmp') \
        == ({"KEY": "a", "B": "b c"},
            ["C:\\Program Files\\x.exe", "-y", "C:\\tmp"])


def test_tools_are_offered_and_called(box):
    names = [s["function"]["name"] for s in box.specs(5000)]
    assert names == ["temperature", "set_light", "slow", "broken", "variable"]
    spec = box.specs(5000)[0]["function"]
    assert spec["description"].startswith("The temperature outside")
    assert spec["parameters"]["required"] == ["city"]
    assert box.call("temperature", {"city": "Rome"}) == "Rome: 17 degrees"
    assert box.call("variable", {}) == "42", "KEY=value before the command"
    assert box.call("broken", {}).startswith("Error:")
    assert box.call("temperature", {}).startswith("Error:")
    assert box.call("nothing", {}).startswith("Error:")
    assert box.server_of("set_light") == "Test"
    assert box.must_ask("set_light") and not box.must_ask("temperature")
    assert len(box.specs(200)) < 5, "only what fits"


def test_a_call_can_be_cancelled_and_times_out(box, monkeypatch):
    t0 = time.monotonic()
    assert box.call("slow", {}, lambda: time.monotonic() - t0 > 0.2) is None
    assert time.monotonic() - t0 < 1
    monkeypatch.setattr(tools_module, "CALL_S", 0.3)
    assert box.call("slow", {}) == "Error: it does not answer"


def test_a_server_that_does_not_start_says_why():
    toolbox, told = ToolBox(), []
    toolbox.listen(lambda: told.append(toolbox.status()[0]["state"]))
    try:
        toolbox.configure([ServerConfig("X", "no-such-program-9x7 -y")])
        assert _wait_for(lambda: toolbox.status()[0]["state"] == "failed", 20)
        assert toolbox.status()[0]["message"]
        assert "failed" in told and toolbox.specs(5000) == []
        toolbox.configure([])
        assert toolbox.status() == []
    finally:
        toolbox.close()


def test_http_with_a_token_reconnects(monkeypatch):
    monkeypatch.setattr(tools_module, "RETRY_S", (0.3,))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    toolbox = ToolBox()

    def state(wanted):
        return _wait_for(
            lambda: toolbox.status()[0]["state"] == wanted, 20)

    def start():
        return subprocess.Popen([sys.executable, str(SERVER), str(port)],
                                stderr=subprocess.DEVNULL)
    process = None
    try:
        toolbox.configure([ServerConfig(
            "Web", f"http://127.0.0.1:{port}/mcp", "secret", ask=False)])
        assert state("failed"), "nothing runs there yet"
        process = start()
        assert state("ready"), toolbox.status()
        assert "17" in toolbox.call("temperature", {"city": "Rome"})
        assert not toolbox.must_ask("set_light"), "the user trusts this one"
        process.kill()
        process.wait()
        assert toolbox.call("temperature", {"city": "Rome"}).startswith("Error")
        process = start()
        assert state("ready")
        assert _wait_for(lambda: "17" in toolbox.call(
            "temperature", {"city": "Rome"}), 20)
    finally:
        toolbox.close()
        if process is not None:
            process.kill()


def test_only_addresses_that_somebody_wrote_are_opened():
    seen = "open example.org/news please\nURL: https://www.site.com/a?b=1\n"

    def may(*urls):
        return may_open("web_fetch_exa", {"urls": list(urls)}, seen)
    assert may("https://example.org/news/") and may("https://site.com/a?b=1")
    assert not may("https://site.com/a?b=1&said=secret")
    assert not may("https://example.org/news", "https://evil.com/?q=secret")
    assert not may("https://") and not may_open("web_fetch_exa", {}, seen)
    assert may_open("web_search_exa", {"query": "x"}, "")


def test_the_sources_of_an_answer():
    """R-42, as Exa writes its results."""
    def step(name, text):
        return llm_module.call_steps("", [{"id": name, "name": name,
                                           "arguments": "{}"}], [text])
    found = step("web_search_exa", """Title: Towers
URL: https://a.com/towers
Published: N/A
Highlights:
Some words about towers.

---

Title: Burj  Khalifa [facts]
URL: https://www.b.org/burj?x=1
Published: N/A
Highlights:
The Burj Khalifa is 828 metres high.

---

Title: A file
URL: file:///C:/Windows/notepad.exe

---

Title: N/A
URL: http://c.net/
828

---

Title: D
URL: http://d.net/""")
    reply = "The Burj Khalifa is 828 metres high."
    assert sources(found, reply) == [
        {"title": "Burj Khalifa [facts]", "url": "https://www.b.org/burj?x=1"},
        {"title": "", "url": "http://c.net/"},
        {"title": "Towers", "url": "https://a.com/towers"}]
    opened = step("web_fetch_exa", "# D page\nURL: http://d.net\n\nText")
    pages = sources(found + opened, reply)
    assert [p["title"] for p in pages] == ["D page", "Burj Khalifa [facts]", ""]
    assert sources(step("web_search_exa", "Error: too many requests"), reply) == []
    assert sources(step("other", "Title: x\nURL: http://x.com"), reply) == []
    assert sources([], reply) == []


def test_the_sources_follow_the_answer(box, monkeypatch):
    """After the reply; none in a turn without a search."""
    monkeypatch.setattr(box, "call", lambda *a: "Title: T\nURL: https://t.com/")
    session, sink, engine, llm, say = talk(box, [
        ("Let me look.", [("web_search_exa", {"query": "x"})]),
        ("It is so.", []), ("Yes.", [])])
    try:
        say("What is new?", 1)
        say("Sure?", 2)
        assert [m["sources"] for m in sink.frames()[0]
                if m["type"] == "voice_sources"] == [
                    [{"title": "T", "url": "https://t.com/"}]]
        types = sink.types()
        assert types.index("voice_sources") > types.index("voice_reply")
    finally:
        session.stop()


def test_results_become_text():
    def result(*blocks, structured=None):
        return SimpleNamespace(content=list(blocks),
                               structured_content=structured)
    text = SimpleNamespace(text="hello", type="text")
    image = SimpleNamespace(type="image")
    assert result_text(result(text, image)) == \
        "hello\n(image, cannot be shown to you)"
    assert result_text(result(structured={"a": 1})) == '{"a": 1}'
    assert result_text(result()) == "(done, no answer)"


# ------------------------------------------------------------ in a conversation

class Scripted:
    """An LLM that calls tools as told: each request takes the next answer,
    (words, [(tool, arguments)])."""

    def __init__(self, llm, answers):
        self.answers, self.requests, self.given = answers, [], []
        self.clocks = []
        self.llm = llm
        llm.ask = self.ask

    def ask(self, url, text, history=None, on_text=None, steps=(),
            on_calls=None, tools=None, **kw):
        self.requests.append(list(steps))
        self.clocks.append(kw.get("clock", ""))
        self.given.append({"text": text, "tools": tools,
                           "must_call": kw.get("must_call", False),
                           "history": list(history)})
        words, calls = self.answers.pop(0)
        if words and on_text(words) is False:
            return None
        if calls:
            on_calls([{"id": f"c{i}", "name": n,
                       "arguments": a if isinstance(a, str) else json.dumps(a)}
                      for i, (n, a) in enumerate(calls)])
        return words


def talk(box, answers):
    session, sink, engine, mic, llm, vad = make_session()
    session._tools = box
    scripted = Scripted(llm, answers)
    session.start(mic=False)

    def say(text, turn):
        session.submit_text(text)
        sink.until(lambda: sink.types().count("end") == turn, what="end")
        session.playback_finished(f"voice-{session._turn}")
    return session, sink, engine, scripted, say


def test_a_turn_uses_a_tool_and_goes_on(box):
    session, sink, engine, llm, say = talk(box, [
        ("Let me look.", [("temperature", {"city": "Rome"})]),
        ("It is 17 degrees.", []), ("Yes.", [])])
    try:
        say("How warm is it in Rome?", 1)
        frames = sink.frames()[0]
        call = next(m for m in frames if m["type"] == "voice_tool")
        assert (call["tool"], call["server"], call["asks"]) == (
            "temperature", "Test", False)
        assert json.loads(call["arguments"]) == {"city": "Rome"}
        assert [m["text"] for m in frames if m["type"] == "voice_reply_part"] \
            == ["Let me look.", "It is 17 degrees."]
        assert [m["text"] for m in frames if m["type"] == "voice_reply"] == [
            "Let me look. It is 17 degrees."]
        steps = llm.requests[1]
        assert [s["role"] for s in steps] == ["assistant", "tool"]
        assert steps[1]["content"] == "Rome: 17 degrees"
        say("Sure?", 2)     # it still knows what the tool said
        kept = llm.given[2]["history"][0]
        assert kept["steps"] == steps and kept["reply"] == "It is 17 degrees."
        messages, _ = llm_module._opening("P", [kept], "English",
                                          box.specs(5000))
        assert [m["role"] for m in messages] == [
            "system", "user", "assistant", "tool", "assistant"]
        assert "You have tools" in messages[0]["content"]
    finally:
        session.stop()


def test_the_time_elsewhere_needs_no_server():
    """R-41: a tool of the app, which the transcript does not show."""
    session, sink, engine, llm, say = talk(None, [
        ("", [("get_world_time", {"timezone": "Asia/Tokyo"})]),
        ("It is late there.", []), ("Let me check. No idea.", [])])
    try:
        say("What time is it in Tokyo?", 1)
        assert [t["function"]["name"] for t in llm.given[0]["tools"]] == [
            "get_world_time"]
        assert llm.requests[1][1]["content"].startswith("Asia/Tokyo: ")
        assert "voice_tool" not in sink.types()
        assert replies(sink) == ["It is late there."]
        say("How is the weather?", 2)   # it could not look that up
        assert replies(sink)[1:] == ["Let me check.", "No idea."]
        assert len(llm.given) == 3
    finally:
        session.stop()


def test_a_time_elsewhere_without_a_call_is_not_spoken():
    """R-41, in the first question too."""
    session, sink, engine, llm, say = talk(None, [
        ("", []),   # set below
        ("", [("get_world_time", {"timezone": "Asia/Tokyo"})]),
        ("Here it is.", [])])
    now = datetime.datetime.now()
    llm.answers[0] = (f"It's {(now.hour + 5) % 12 or 12}:{now:%M} there.", [])
    try:
        say("What time is it in Tokyo?", 1)
        assert replies(sink) == ["Here it is."]
        assert [g["must_call"] for g in llm.given] == [False, True, False]
    finally:
        session.stop()


def test_the_time_in_the_next_place_is_not_made_up():
    """R-41: "And in London?" was answered with the time in Paris."""
    here = world_clock.clock(datetime.datetime.now())
    session, sink, engine, llm, say = talk(None, [
        ("", [("get_world_time", {"timezone": "Europe/Paris"})]),
        ("It's 7:05 AM.", []),
        ("Sure. It's also 7:05 AM there. Nice!", []),
        ("", [("get_world_time", {"timezone": "Europe/London"})]),
        ("It's 6:05 AM.", []),
        ("You're welcome!", []), (f"It's {here}.", [])])
    try:
        say("What time is it in Paris?", 1)
        assert "call get_world_time again" not in llm.clocks[0]
        say("And in London?", 2)
        assert "call get_world_time again" in llm.clocks[2]
        assert [g["must_call"] for g in llm.given] == [False] * 3 + [True, False]
        assert replies(sink) == ["It's 7:05 AM.", "Sure.", "It's 6:05 AM."]
        assert "also" not in json.dumps(session._history)
        say("Thanks!", 3)
        say("What time is it here?", 4)
        assert "again" not in llm.clocks[-1] and len(llm.given) == 7
        assert replies(sink)[3:] == ["You're welcome!", f"It's {here}."]
    finally:
        session.stop()


def replies(sink, kind="voice_reply_part"):
    return [m["text"] for m in sink.frames()[0] if m["type"] == kind]


def test_a_promise_to_look_is_kept(box):
    """R-36: "Let me look that up", and then an invented answer."""
    session, sink, engine, llm, say = talk(box, [
        ("[en] Let me look that up.[tool call]\n\nIt is 30 degrees. Hot!", []),
        ("", [("temperature", {"city": "Rome"})]),
        ("[en] It is 17 degrees.", []), ("Yes.", [])])
    try:
        say("How warm is it in Rome?", 1)
        assert [g["must_call"] for g in llm.given] == [False, True, False]
        assert replies(sink) == ["Let me look that up.", "It is 17 degrees."]
        assert replies(sink, "voice_reply") == [
            "Let me look that up. It is 17 degrees."]
        assert llm.requests[1] == []
        assert llm.requests[2][0]["content"] == "[en] Let me look that up."
        say("Sure?", 2)
        assert "30 degrees" not in json.dumps(llm.given[3]["history"])
    finally:
        session.stop()


def test_a_promise_that_cannot_be_kept_is_admitted(box):
    session, sink, engine, llm, say = talk(box, [
        ("Let me check. It is 30 degrees.", []), ("Still 30.", []),
        ("That did not work.", [])])
    try:
        say("How warm is it in Rome?", 1)
        assert len(llm.given) == 3 and not llm.given[2]["must_call"]
        assert "nothing was looked up" in llm.requests[2][1]["content"]
        assert replies(sink) == ["Let me check.", "That did not work."]
    finally:
        session.stop()


def test_words_after_a_promise_are_said_when_the_call_comes(box):
    session, sink, engine, llm, say = talk(box, [
        ("Let me check. One moment.", [("temperature", {"city": "Rome"})]),
        ("17 degrees. Let me check. No, that is it.", [])])
    try:
        say("How warm is it in Rome?", 1)
        assert replies(sink) == ["Let me check.", "One moment.", "17 degrees.",
                                 "Let me check.", "No, that is it."]
        assert len(llm.given) == 2
    finally:
        session.stop()


def test_without_a_tool_that_looks_nothing_is_held_back(box, monkeypatch):
    monkeypatch.setattr(box, "must_ask", lambda name: True)
    session, sink, engine, llm, say = talk(box, [("Let me check. Yes.", [])])
    try:
        say("Am I late?", 1)
        assert replies(sink) == ["Let me check.", "Yes."]
    finally:
        session.stop()


@pytest.mark.parametrize("sentence, promise", [
    ("Let me look that up for you.", True), ("I’ll quickly check that.", True),
    ("Sure, let me search for it.", True), ("Checking the weather now.", True),
    ("Voy a buscarlo.", True), ("Déjame comprobarlo.", True),
    ("Je vais vérifier ça.", True), ("Je regarde ça.", True),
    ("Fammi controllare.", True), ("Vou pesquisar isso.", True),
    ("मैं अभी देखता हूँ।", True), ("मैं इसे खोज रही हूँ।", True),
    ("我帮你查一下新加坡今天的天气。", True), ("让我看看。", True),
    ("調べてみますね。", True), ("今、検索します。", True),
    ("I can look it up if you like.", False), ("I looked it up.", False),
    ("Should I check that? Let me check?", False), ("Let me know.", False),
    ("I'll look forward to it.", False), ("Let me tell you a story.", False),
    ("Me gusta buscar setas.", False), ("我喜欢看书。", False),
    ("昨日調べました。", False), ("C'est un beau jardin.", False)])
def test_what_counts_as_a_promise(sentence, promise):
    assert tools_module.promises_to_look(sentence) == promise


LIGHT = ("set_light", {"room": "kitchen", "on": True})


def test_a_change_waits_for_the_users_yes(box):
    session, sink, engine, llm, say = talk(box, [
        ("", [LIGHT]), ("Shall I?", []),
        ("", [LIGHT]), ("It is on.", []),
        ("", [LIGHT]), ("Shall I?", []),
        ("", [("set_light", {"room": "hall", "on": True})]), ("Shall I?", [])])
    try:
        def asked():
            return [m["asks"] for m in sink.frames()[0]
                    if m["type"] == "voice_tool"]
        say("Light on", 1)
        assert "Not done yet" in llm.requests[1][1]["content"]
        say("Yes", 2)
        assert llm.requests[3][1]["content"].endswith("now on.")
        say("And again", 3)      # one yes is for one time
        assert "Not done yet" in llm.requests[5][1]["content"]
        say("The other one", 4)  # and for these arguments
        assert "Not done yet" in llm.requests[7][1]["content"]
        assert asked() == [True, False, True, True]
    finally:
        session.stop()


def test_it_does_not_go_on_forever(box):
    again = ("", [("temperature", {"city": "Rome"})])
    session, sink, engine, llm, say = talk(box, [
        again] * 7 + [("Enough.", [])])
    try:
        say("How warm?", 1)
        assert len(llm.requests) == 8
        contents = [s["content"] for s in llm.requests[-1]
                    if s["role"] == "tool"]
        assert contents[:6] == ["Rome: 17 degrees"] * 6
        assert "enough" in contents[6]
    finally:
        session.stop()


def test_broken_calls_and_long_results_do_no_harm(box, monkeypatch):
    session, sink, engine, llm, say = talk(box, [
        ("", [("temperature", "{broken"), ("temperature", {"city": "Rome"})]),
        ("Done.", [])])
    monkeypatch.setattr(box, "call", lambda *a: "x" * 100_000)
    try:
        say("How warm?", 1)
        steps = llm.requests[1]
        assert "not valid JSON" in steps[1]["content"]
        assert steps[0]["tool_calls"][0]["function"]["arguments"] == "{}"
        assert len(steps[2]["content"]) < 8300
        assert "cut off" in steps[2]["content"]
    finally:
        session.stop()


def test_the_user_can_interrupt_a_tool(box):
    session, sink, engine, llm, say = talk(box, [
        ("", [("temperature", {"city": "Rome"}), ("slow", {})]),
        ("Yes?", [])])
    try:
        session.submit_text("wait")
        assert _wait_for(lambda: sink.types().count("voice_tool") == 2)
        t0 = time.monotonic()
        session._barge_in()
        session.submit_text("stop")
        sink.until(lambda: "end" in sink.types(), what="the next reply")
        assert time.monotonic() - t0 < 3
    finally:
        session.stop()


def test_memory_drops_results_before_words():
    from src.memory import Memory
    memory = Memory()
    memory.length = 4000
    memory.configure({"history": "full"})
    steps = llm_module.call_steps("", [{"id": "1", "name": "n",
                                        "arguments": "{}"}], ["word " * 800])
    for i in range(5):
        memory.add(f"q{i}", "reply", "", steps=steps)
        memory.trim(300, 300)
    assert len(memory.turns) == 5, "all words are left"
    assert "steps" in memory.turns[-1] and "steps" not in memory.turns[0]


def test_tool_calls_come_in_pieces():
    calls = {}
    for delta in ([{"index": 0, "id": "a", "function": {
                       "name": "f", "arguments": "{\"x\""}}],
                  [{"index": 0, "function": {"arguments": ": 1}"}}],
                  [{"index": 1, "id": "b", "function": {"name": "g"}}]):
        llm_module._collect_calls(b"data: " + json.dumps(
            {"choices": [{"delta": {"tool_calls": delta}}]}).encode(), calls)
    assert [calls[i] for i in sorted(calls)] == [
        {"id": "a", "name": "f", "arguments": '{"x": 1}'},
        {"id": "b", "name": "g", "arguments": ""}]
