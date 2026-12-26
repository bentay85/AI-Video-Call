"""Live checks against a real llama-server (Qwen4-35B-A3B, GPU).

Skipped unless LLM_LIVE_URL is set; tests/run_tests.ps1 starts llama-server
and sets it for its live section. Covers what the stub-server tests in
test_llm.py cannot: the real chunked SSE stream through http.client, and
that a cancelled request (B-14) neither hangs nor wedges the server.
"""
from __future__ import annotations

import os
import threading
import time

import numpy as np
import pytest

from src import llm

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


def test_live_long_reply_does_not_loop():
    """Tiny quants tend to repeat themselves without a presence penalty."""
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
        llm.prime(URL, history[:upto])
        again = llm.prime(URL, history[:upto])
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
