"""Tests for the llama-server client (R-12): ask() against a scripted local
SSE server (message shapes, streaming, abort), sampling, pictures, health."""
from __future__ import annotations

import json
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np
import pytest

from src import llm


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
    assert reply == "First part and second."
    assert seen == ["First part ", "and second. "]
    assert trace.m["llm_sent"] <= trace.m["llm_headers"]
    assert req["stream"] is True
    assert [(m["role"], m["content"]) for m in req["messages"][1:]] == [
        ("user", NONE + "old"), ("assistant", "past"),
        ("user", NONE + "what you said")]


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
    assert req["presence_penalty"] == 1.5 and req["temperature"] == 0.7
    _, req = _ask(["ok"], "hi", temperature=0.1, max_tokens=50)
    assert req["temperature"] == 0.1 and req["max_tokens"] == 50


def test_custom_prompt_keeps_the_speech_rules():
    """B-3: the settings-UI prompt replaces only the persona; the rules that
    make a reply speakable are always appended."""
    _, req = _ask(["Ok"], "x", system_prompt="You are a pirate.")
    system = req["messages"][0]["content"]
    assert system.startswith("You are a pirate.")
    assert system.endswith(llm.SPEECH_RULES)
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
    _note, part = req["messages"][-2]["content"]
    assert part["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert req["messages"][-1]["content"].endswith("what is this?")
    _, req = _ask(["Ok"], "", image=picture)   # a picture alone
    assert "what you see" in req["messages"][-1]["content"]


def test_every_message_says_what_picture_came_with_it():
    """The model claimed to see the user with the camera off, most of all
    after it had been on."""
    picture = np.zeros((8, 8, 3), np.uint8)
    for source in ("webcam", "desktop", "attached"):
        _, req = _ask(["Ok"], "hi", image=picture, source=source, history=[
            {"transcript": "before", "reply": "Yes.", "picture": "webcam"}])
        assert req["messages"][1]["content"] == \
            llm.PICTURE_NOTES["webcam"] + "\nbefore"
        # in front of the picture, or the model often overlooks it
        assert req["messages"][-2]["content"][0] == {
            "type": "text", "text": llm.PICTURE_NOTES[source] + "\n"}
        assert req["messages"][-1]["content"] == "hi"
    _, req = _ask(["Ok"], "hi", source="webcam")   # but none could be taken
    assert req["messages"][-1]["content"] == NONE + "hi"
    assert llm.PICTURE_RULES in req["messages"][0]["content"]


def test_unanswered_words_join_the_next_ones():
    """A turn cut off before its reply has nothing to answer it with; two
    user messages in a row or an empty reply confuse the chat template."""
    _, req = _ask(["Ok"], "Alex.", history=[
        {"transcript": "Hello.", "reply": "Hi."},
        {"transcript": "My name", "reply": ""},
        {"transcript": "is", "reply": ""}])
    assert [(m["role"], m["content"]) for m in req["messages"][1:]] == [
        ("user", NONE + "Hello."), ("assistant", "Hi."),
        ("user", f"{NONE}My name\n{NONE}is\n{NONE}Alex.")]
    _, req = _ask(["Ok"], "this one?", image=np.zeros((8, 8, 3), np.uint8),
                  history=[{"transcript": "What about", "reply": ""}])
    assert req["messages"][-2]["content"][0]["text"] == \
        f"{NONE}What about\n{llm.PICTURE_NOTES['attached']}\n"
    assert req["messages"][-1]["content"] == "this one?"


# ------------------------------------------------------------ image attachments

def test_prime_sends_exactly_the_start_of_the_next_request():
    """Any difference and the server would read the conversation again."""
    history = [{"transcript": "old", "reply": "past"},
               {"transcript": "cut off", "reply": ""}]
    _, asked = _ask(["ok"], "the rest", history=history, system_prompt="Pirate")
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
        assert llm.ask(url, "hello") == "Hi."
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
