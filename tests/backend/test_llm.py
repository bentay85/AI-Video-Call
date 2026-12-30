"""Tests for the llama-server client (R-12): ask() against a scripted local
SSE server (message shapes, streaming, abort), sampling, pictures, health."""
from __future__ import annotations

import datetime
import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from src import llm, world_clock


def test_sse_delta():
    assert llm._sse_delta(b'data: {"choices":[{"delta":{"content":"x"}}]}') == "x"
    assert llm._sse_delta(b"data: [DONE]") is False
    assert llm._sse_delta(b": keepalive") is None
    assert llm._sse_delta(b'data: {"choices":[{"delta":{}}]}') == ""


# ------------------------------------------------------------- ask() via a
# scripted local OpenAI-compatible server (captures the payload it receives)

class _Handler(BaseHTTPRequestHandler):
    # class attributes set per test before serving
    sse_chunks: list[str] = []
    last_request: dict = {}

    def log_message(self, *a):  # silence
        pass

    def do_POST(self):
        n = int(self.headers.get("Content-Length", 0))
        body = json.loads(self.rfile.read(n))
        type(self).last_request = body
        self.send_response(200)
        if not body.get("stream"):
            self.end_headers()
            self.wfile.write(b'{"timings": {"prompt_n": 7}}')
            return
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        try:
            for chunk in type(self).sse_chunks:
                delta = json.dumps(
                    {"choices": [{"delta": {"content": chunk}}]})
                self.wfile.write(f"data: {delta}\n\n".encode())
                self.wfile.flush()
            self.wfile.write(b"data: [DONE]\n\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionAbortedError):
            pass  # client aborted the stream (barge-in path)


def _serve():
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    srv = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}"


NONE = llm.PICTURE_NOTES[""] + "\n"   # in front of words without a picture
FIXED = llm.FIXED_NOTE.format(language="English") + "\n"


def _ask(chunks, *args, **kw):
    """One ask() against a server that streams `chunks`."""
    _Handler.sse_chunks = chunks
    srv, url = _serve()
    try:
        return llm.ask(url, *args, **kw), _Handler.last_request
    finally:
        srv.shutdown()


def test_ask_streams_plain_text():
    from src.trace import TurnTrace
    seen, trace = [], TurnTrace("voice")
    reply, req = _ask(["First part ", "and second. "], "what you said",
                      on_text=lambda piece: seen.append(piece),
                      history=[{"transcript": "old", "reply": "past"}],
                      trace=trace)
    assert reply == "[en]First part and second."
    assert seen == ["[en]First part ", "and second. "]
    assert trace.m["llm_sent"] <= trace.m["llm_headers"]
    assert req["stream"] is True
    assert [(m["role"], m["content"]) for m in req["messages"][1:]] == [
        ("user", NONE + FIXED + "old"), ("assistant", "past"),
        ("user", NONE + FIXED + "what you said"), ("assistant", "[en]")]


def test_ask_abort_returns_none():
    calls = []

    def cb(piece):
        calls.append(piece)
        return False  # barge-in: abort immediately

    reply, _ = _ask(["keep talking", " and more"], "hi", on_text=cb)
    assert reply is None and len(calls) == 1


def test_ask_sends_the_recommended_sampling_unless_overridden():
    """Without these the smallest quants can repeat themselves forever."""
    _, req = _ask(["ok"], "hi")
    assert {k: req[k] for k in llm.DEFAULT_SAMPLING} == llm.DEFAULT_SAMPLING
    assert req["presence_penalty"] == 0 and req["temperature"] == 0.7
    _, req = _ask(["ok"], "hi", temperature=0.1, max_tokens=50)
    assert req["temperature"] == 0.1 and req["max_tokens"] == 50


def test_custom_prompt_keeps_the_speech_rules():
    """B-3: the settings-UI prompt replaces only the persona; the rules that
    make a reply speakable are always appended."""
    _, req = _ask(["Ok"], "x", system_prompt="You are a pirate.")
    system = req["messages"][0]["content"]
    assert system.startswith("You are a pirate.")
    assert system.endswith(llm.speech_rules())
    _, req = _ask(["Ok"], "x")
    assert req["messages"][0]["content"].startswith(llm.SYSTEM_PERSONA)


def test_the_avatars_name_joins_the_persona():
    """R-16: the user's text has no name in it, and one in there loses."""
    named = llm.with_name("You are John, a pirate.", "  Ada   Lovelace ")
    assert named.startswith("You are John, a pirate.\n\nYour name is Ada Lovelace,")
    assert llm.with_name("", "Ada").startswith(llm.SYSTEM_PERSONA)
    assert llm.with_name(None, None) == llm.SYSTEM_PERSONA
    assert llm.with_name("Pirate", " ") == "Pirate"
    assert "x" * 41 not in llm.with_name("Pirate", "x" * 500)


def test_picture_travels_with_the_words():
    picture = np.zeros((8, 8, 3), np.uint8)
    _, req = _ask(["Ok"], "what is this?", image=picture)
    # a message of its own, or the server cannot read it ahead (R-12)
    _note, part = req["messages"][-3]["content"]
    assert part["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert req["messages"][-2]["content"].endswith("what is this?")
    _, req = _ask(["Ok"], "", image=picture)   # a picture alone
    assert "what you see" in req["messages"][-2]["content"]


def test_every_message_says_what_picture_came_with_it():
    """The model claimed to see the user with the camera off, most of all
    after it had been on."""
    picture = np.zeros((8, 8, 3), np.uint8)
    for source in ("webcam", "desktop", "attached"):
        _, req = _ask(["Ok"], "hi", image=picture, source=source, history=[
            {"transcript": "before", "reply": "Yes.", "picture": "webcam"}])
        assert req["messages"][1]["content"] == \
            llm.PICTURE_NOTES["webcam"] + f"\n{FIXED}before"
        # in front of the picture, or the model often overlooks it
        assert req["messages"][-3]["content"][0] == {
            "type": "text", "text": llm.PICTURE_NOTES[source] + "\n"}
        assert req["messages"][-2]["content"] == FIXED + "hi"
    _, req = _ask(["Ok"], "hi", source="webcam")   # but none could be taken
    assert req["messages"][-2]["content"] == NONE + FIXED + "hi"
    assert llm.PICTURE_RULES in req["messages"][0]["content"]


def test_unanswered_words_join_the_next_ones():
    """A turn cut off before its reply has nothing to answer it with; two
    user messages in a row or an empty reply confuse the chat template."""
    _, req = _ask(["Ok"], "Alex.", history=[
        {"transcript": "Hello.", "reply": "Hi."},
        {"transcript": "My name", "reply": ""},
        {"transcript": "is", "reply": ""}])
    assert [(m["role"], m["content"]) for m in req["messages"][1:]] == [
        ("user", NONE + FIXED + "Hello."), ("assistant", "Hi."),
        ("user", f"{NONE}{FIXED}My name\n{NONE}{FIXED}is\n{NONE}{FIXED}Alex."),
        ("assistant", "[en]")]
    _, req = _ask(["Ok"], "this one?", image=np.zeros((8, 8, 3), np.uint8),
                  history=[{"transcript": "What about", "reply": ""}])
    assert req["messages"][-3]["content"][0]["text"] == \
        f"{NONE}{FIXED}What about\n{llm.PICTURE_NOTES['attached']}\n"
    assert req["messages"][-2]["content"] == FIXED + "this one?"


def test_the_language_of_the_words_is_noted():
    """R-33: the same in the history, or the server reads it all again."""
    note = llm.SPOKEN_NOTES["zh"] + "\n"
    _, first = _ask(["[zh] 好"], "你好吗", several=True)
    assert first["messages"].pop() == {"role": "assistant", "content": "[zh]"}
    assert first["messages"][-1]["content"] == f"{NONE}{note}你好吗"
    _, then = _ask(["ok"], "Fine", several=True, history=[
        {"transcript": "你好吗", "reply": "[zh] 好"}])
    assert then["messages"][:2] == first["messages"]
    assert then["messages"].pop()["content"] == "["
    assert then["messages"][-1]["content"] == NONE + "Fine"
    _, kept = _ask(["ok"], "你好吗")
    assert kept["messages"].pop()["content"] == "[en]", "set to one"
    assert kept["messages"][-1]["content"] == f"{NONE}{FIXED}你好吗"
    _, french = _ask(["ok"], "Hi", language="French")
    assert french["messages"].pop()["content"] == "[fr]"
    assert "in French and" in french["messages"][-1]["content"]
    picture = np.zeros((8, 8, 3), np.uint8)
    _, seen = _ask(["ok"], "这是什么", several=True, image=picture)
    assert seen["messages"].pop()["content"] == "[zh]"
    assert seen["messages"][-1]["content"] == note + "这是什么"
    _, later = _ask(["ok"], "ok", several=True, history=[
        {"transcript": "这是什么", "reply": "[zh] 猫", "picture": "attached",
         "image": llm.image_data_url(picture)}])
    assert later["messages"][1:3] == seen["messages"][1:]


def test_the_language_the_user_asked_for_is_noted():
    """R-33: in every turn, as it was sent the first time."""
    note = llm.ASKED_NOTE.format(language="Mandarin Chinese") + "\n"
    maybe = llm.MAYBE_NOTE.format(named="Mandarin Chinese")
    history = [{"transcript": "Speak Chinese now.", "reply": "[zh] 好的。"}]
    _, first = _ask(["[zh] 你好"], "What do I do?", several=True, asked="zh",
                    history=history)
    assert first["messages"][1]["content"] == \
        f"{NONE}{maybe}\nSpeak Chinese now."
    assert first["messages"].pop()["content"] == "[zh]"
    assert first["messages"][-1]["content"] == f"{NONE}{note}What do I do?"
    _, then = _ask(["ok"], "你好吗", several=True, asked="zh", history=history + [
        {"transcript": "What do I do?", "reply": "[zh] 你好", "asked": "zh"}])
    assert then["messages"][:4] == first["messages"]
    assert then["messages"].pop()["content"] == "[zh]"
    assert then["messages"][-1]["content"] == f"{NONE}{note}你好吗"
    _, back = _ask(["ok"], "你好吗", several=True, asked="en")
    assert back["messages"].pop()["content"] == "[en]", "the usual one, too"
    assert back["messages"][-1]["content"] == \
        f"{NONE}{llm.ASKED_OTHER_NOTE.format(language='English', spoken='Chinese')}" \
        "\n你好吗"
    _, new = _ask(["ok"], "Speak Chinese", several=True, asked="en")
    assert new["messages"].pop()["content"] == "[zh]"
    assert new["messages"][-1]["content"] == \
        f"{NONE}{llm.SO_FAR_NOTE.format(language='English')}\n{maybe}\n" \
        "Speak Chinese"
    _, about = _ask(["ok"], "What's hello in English?", several=True, asked="zh")
    assert about["messages"].pop()["content"] == "[zh]"
    assert about["messages"][-1]["content"] == \
        f"{NONE}{note}What's hello in English?"
    _, no = _ask(["ok"], "Speak German", several=True)
    assert no["messages"][-2]["content"] == \
        f"{NONE}{llm.REFUSE_NOTE}\nSpeak German"
    _, one = _ask(["ok"], "Speak Chinese", asked="zh")
    assert one["messages"][-2]["content"] == \
        f"{NONE}{llm.FIXED_REFUSE_NOTE.format(language='English')}\nSpeak Chinese"


def test_the_language_the_user_speaks_is_noted():
    """R-33: "reply in the language I speak", and every turn after it."""
    for note, asked, text in (
            (llm.WISH_NOTE.format(language="English"), "ja",
             "Reply in the language I speak, not Japanese."),
            (llm.THEIRS_NOTE, "theirs", "What is the biggest planet?")):
        _, sent = _ask(["en] Ok"], text, several=True, asked=asked)
        assert sent["messages"].pop()["content"] == "[en]"
        assert sent["messages"][-1]["content"] == f"{NONE}{note}\n{text}"
    _, zh = _ask(["ok"], "你好吗", several=True, asked="theirs")
    assert zh["messages"].pop()["content"] == "[zh]"
    assert zh["messages"][-1]["content"] == \
        f"{NONE}{llm.SPOKEN_NOTES['zh']}\n你好吗"


def test_the_app_writes_the_beginning_of_the_reply():
    """R-33: the server streams only what comes after it."""
    seen = []
    reply, _ = _ask([" ", "你", "好"], "你好", several=True, on_text=seen.append)
    assert reply == "[zh]你好" == "".join(seen) and seen[0] == "[zh]你"
    seen = []
    reply, _ = _ask(["en", "] Hi"], "Hm.", several=True, on_text=seen.append)
    assert reply == "[en] Hi" == "".join(seen)
    reply, _ = _ask([" "], "Hello", several=True, on_text=seen.append)
    assert reply == "" and len(seen) == 2, "only a call came"
    _, req = _ask(["ok"], "Hello", several=True, tools=[world_clock.SPEC],
                  must_call=True)
    assert req["messages"][-1]["role"] == "user"
    step = [{"role": "tool", "tool_call_id": "1", "content": "17"}]
    _, req = _ask(["ok"], "Hello", several=True, asked="fr", steps=step)
    assert req["messages"][-2:] == step + [
        {"role": "assistant", "content": "[fr]"}]


def test_a_call_can_be_required():
    tools = [{"type": "function", "function": {"name": "f"}}]
    _, req = _ask(["ok"], "hi", tools=tools, must_call=True)
    assert req["tool_choice"] == "required"
    _, req = _ask(["ok"], "hi", tools=tools)
    assert "tool_choice" not in req
    _, req = _ask(["ok"], "hi", must_call=True)
    assert "tool_choice" not in req


# ------------------------------------------------------------ image attachments

def test_prime_sends_exactly_the_start_of_the_next_request():
    """Any difference and the server would read the conversation again."""
    history = [{"transcript": "old", "reply": "past"},
               {"transcript": "cut off", "reply": ""}]
    _, asked = _ask(["ok"], "the rest", history=history, system_prompt="Pirate")
    assert asked["messages"].pop()["content"] == "[en]"
    srv, url = _serve()
    try:
        timings = llm.prime(url, history, "Pirate")
    finally:
        srv.shutdown()
    primed = _Handler.last_request
    assert timings == {"prompt_n": 7} and primed["max_tokens"] == 1
    assert primed["messages"][:-1] == asked["messages"][:-1]
    assert asked["messages"][-1]["content"].startswith(
        primed["messages"][-1]["content"])


def test_a_kept_picture_is_sent_as_it_was_the_first_time():
    """R-39: any difference and the server would read it again."""
    picture = np.random.default_rng(0).integers(0, 255, (9, 9, 3), np.uint8)
    for said in ("what is it?", ""):
        _, first = _ask(["A cat."], said, image=picture, source="webcam")
        assert first["messages"].pop()["content"] == "[en]"
        kept = {"transcript": said or llm.NO_WORDS, "reply": "A cat.",
                "picture": "webcam", "image": llm.image_data_url(picture)}
        _, then = _ask(["Yes."], "sure?", history=[kept])
        messages = then["messages"]
        assert messages[:3] == first["messages"]
        assert messages[3] == {"role": "assistant", "content": "A cat."}


def test_the_clock_is_in_front_of_the_words_and_stays_there():
    """R-41: as it was sent, or the server reads the turn again."""
    zone = datetime.timezone(datetime.timedelta(hours=8))
    clock = llm.clock_note(datetime.datetime(2026, 12, 30, 14, 5, tzinfo=zone))
    assert clock == (
        "[Now: Wednesday, 30 December 2026, 2:05 PM, UTC+08:00. Yesterday: "
        "Tuesday, 29 December. Tomorrow: Thursday, 31 December]")
    for hour, text in ((0, "12:05 AM"), (12, "12:05 PM"), (9, "9:05 AM")):
        assert text in llm.clock_note(
            datetime.datetime(2026, 1, 2, hour, 5, tzinfo=zone))
    now = datetime.datetime.now()
    assert f"{now.day} {now:%B %Y}" in llm.clock_note(), "the PC's own clock"
    picture = np.zeros((9, 9, 3), np.uint8)
    for image, url in ((None, None), (picture, llm.image_data_url(picture))):
        _, first = _ask(["Two."], "what time is it?", image=image,
                        source="webcam", clock=clock)
        assert first["messages"].pop()["content"] == "[en]"
        assert first["messages"][-1]["content"].endswith(
            f"{clock}\n{FIXED}what time is it?")
        assert llm.CLOCK_RULES in first["messages"][0]["content"]
        assert "2:05 PM, UTC" not in first["messages"][0]["content"]
        turn = {"transcript": "what time is it?", "reply": "Two.",
                "clock": clock, **({"picture": "webcam", "image": url}
                                   if url else {})}
        _, then = _ask(["ok"], "thanks", history=[turn], clock="[Now: later]")
        assert then["messages"][:len(first["messages"])] == first["messages"]
        assert then["messages"][-2]["content"].endswith(
            f"[Now: later]\n{FIXED}thanks")


def test_words_without_an_answer_go_in_front_of_a_kept_picture():
    kept = {"transcript": "this", "reply": "A cat.", "picture": "webcam",
            "image": "data:x"}
    _, req = _ask(["ok"], "and?", history=[
        {"transcript": "look at", "reply": ""}, kept])
    note = req["messages"][1]["content"][0]["text"]
    assert note.startswith(llm.PICTURE_NOTES[""] + f"\n{FIXED}look at")
    assert "and?" in req["messages"][-2]["content"]
    assert "look at" not in req["messages"][-2]["content"]


def test_prime_with_a_picture_sends_the_start_of_the_next_request():
    history = [{"transcript": "old", "reply": "past"}]
    picture = np.random.default_rng(0).integers(0, 255, (9, 9, 3), np.uint8)
    _, asked = _ask(["ok"], "what is it?", history=history, image=picture,
                    source="webcam")
    srv, url = _serve()
    try:
        llm.prime(url, history, image=picture.copy(), source="webcam")
    finally:
        srv.shutdown()
    assert asked["messages"].pop()["content"] == "[en]"
    primed = _Handler.last_request["messages"]
    assert len(primed) == 5 and primed[:-1] == asked["messages"][:-1]
    assert asked["messages"][-1]["content"].startswith(primed[-1]["content"])


def test_prompt_timing_is_logged(caplog):
    caplog.set_level("INFO", "backend.llm")
    llm._log_prompt_timing(b'data: {"timings": {"cache_n": 90, "prompt_n": 12,'
                           b' "prompt_ms": 80.4, "predicted_per_second": 75}}')
    assert "90 tokens known, 12 read in 80 ms" in caplog.text
    llm._log_prompt_timing(b'data: "timings"')   # not what we expect: no raise


def test_image_from_b64_roundtrip_and_downscale():
    """Dropped-file decode (R-20): file bytes -> RGB array for ask()."""
    import base64
    import io

    from PIL import Image

    img = Image.new("RGBA", (40, 30), (255, 0, 0, 128))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    b64 = base64.b64encode(buf.getvalue()).decode()

    arr = llm.image_from_b64(b64)
    assert arr.shape == (30, 40, 3) and arr.dtype == np.uint8
    assert tuple(arr[0, 0]) == (255, 0, 0)  # RGBA converted to RGB

    small = llm.image_from_b64(b64, max_px=100)
    assert small.shape[0] * small.shape[1] <= 110  # downscaled ~<= max_px
    assert small.shape != arr.shape

    # R-21: no more than the largest size in the settings
    buf = io.BytesIO()
    Image.new("RGB", (2400, 1600)).save(buf, "PNG")
    big = llm.image_from_b64(base64.b64encode(buf.getvalue()).decode())
    assert big.shape[0] * big.shape[1] <= 2_000_000

    with pytest.raises(Exception):
        llm.image_from_b64("not base64 at all !!")


def test_image_data_url_feeds_from_b64():
    import base64
    import io

    from PIL import Image

    img = Image.new("RGB", (8, 8), (0, 200, 0))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    arr = llm.image_from_b64(base64.b64encode(buf.getvalue()).decode())
    url = llm.image_data_url(arr)
    assert url.startswith("data:image/jpeg;base64,")


class _SlowPrefillHandler(BaseHTTPRequestHandler):
    """Holds the request open without answering (a long image
    prefill) until the test is over."""
    release = threading.Event()

    def log_message(self, *a):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        type(self).release.wait(timeout=10)


def test_cancel_interrupts_prefill_wait():
    """B-14: a barge-in during prefill (no token yet) must abort the request
    at once, not when the first token finally arrives."""
    import time
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    _SlowPrefillHandler.release.clear()
    srv = ThreadingHTTPServer(("127.0.0.1", port), _SlowPrefillHandler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        token = llm.CancelToken()
        threading.Timer(0.3, token.cancel).start()
        t0 = time.monotonic()
        result = llm.ask(f"http://127.0.0.1:{port}", "hi", cancel=token)
        took = time.monotonic() - t0
        assert result is None
        assert took < 3.0, f"cancel took {took:.1f}s"
    finally:
        _SlowPrefillHandler.release.set()
        srv.shutdown()


def test_cancelled_token_skips_the_request():
    """B-14: a turn superseded before its request starts sends nothing."""
    _Handler.last_request = {}
    token = llm.CancelToken()
    token.cancel()
    assert llm.ask("http://127.0.0.1:1", "hi", cancel=token) is None


def test_cancel_mid_stream_returns_none():
    token = llm.CancelToken()
    # barge-in arrives while tokens stream
    reply, _ = _ask(["one ", "two ", "three"], "hi", cancel=token,
                    on_text=lambda piece: token.cancel())
    assert reply is None


def test_clean_sampling_whitelists_and_coerces():
    """B-25: unknown keys (or keys that would collide with ask()'s own
    parameters) are dropped, numbers are coerced, garbage is dropped."""
    out = llm.clean_sampling({"temperature": "0.7", "top_k": 40.0,
                              "stream_events": 1, "bogus": 2,
                              "top_p": "not a number"})
    assert out == {"temperature": 0.7, "top_k": 40}
    assert isinstance(out["top_k"], int)
    assert llm.clean_sampling(None) == {}


def test_every_request_carries_the_key(monkeypatch):
    """R-15 security: llama-server answers only the app that started it; a
    server with another key is named, not reported as a mystery."""
    seen = []

    class Locked(_Handler):
        sse_chunks = ["Hi."]

        def _refused(self):
            seen.append((self.path, self.headers.get("Authorization")))
            if seen[-1][1] == "Bearer s3cret":
                return False
            self.rfile.read(int(self.headers.get("Content-Length", 0)))
            self.send_response(401)
            self.end_headers()
            return True

        def do_POST(self):
            if not self._refused():
                super().do_POST()

        def do_GET(self):
            if not self._refused():
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"modalities": {"vision": true}}')

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Locked)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        monkeypatch.setenv("LLAMA_API_KEY", "s3cret")
        assert llm.has_vision(url)
        assert llm.prime(url) == {"prompt_n": 7}
        assert llm.ask(url, "hello") == "[en]Hi."
        assert {key for _, key in seen} == {"Bearer s3cret"} and len(seen) == 3
        monkeypatch.delenv("LLAMA_API_KEY")
        with pytest.raises(RuntimeError, match="refuses the key"):
            llm.ask(url, "hello")
        assert seen[-1][1] is None      # no empty "Bearer"
    finally:
        srv.shutdown()


def test_health_and_vision_probe():
    """R-15: only a loaded model counts as healthy, and a model without its
    image projector is noticed."""
    answers = {}

    class Probe(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            code, body = answers[self.path]
            self.send_response(code)
            self.end_headers()
            self.wfile.write(json.dumps(body).encode())

    srv = ThreadingHTTPServer(("127.0.0.1", 0), Probe)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        answers["/health"] = (503, {"status": "loading model"})
        answers["/props"] = (200, {"modalities": {"vision": True}})
        assert not llm.health(url)
        assert llm.has_vision(url)
        answers["/health"] = (200, {"status": "ok"})
        answers["/props"] = (200, {"modalities": {"vision": False}})
        assert llm.health(url)
        assert not llm.has_vision(url)
    finally:
        srv.shutdown()
        srv.server_close()
    assert not llm.health(url) and not llm.has_vision(url)
