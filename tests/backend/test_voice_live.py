"""End-to-end conversation on the real models: Kokoro speaks the user's line,
the real Silero VAD cuts the utterance, Nemotron transcribes it, the real
Qwen4 server answers (and sees pictures), and Kokoro speaks the reply. Only the microphone and the
speakers are replaced.

Everything else in the suite scripts at least one of these stages, so this is
where a wrong audio format, a dropped image, swapped color channels or a
broken reply format would show up (R-3, R-4, R-12, R-18).

Skipped unless LLM_LIVE_URL is set; tests/run_tests.ps1 starts llama-server.
"""
from __future__ import annotations

import functools
import os
import time

import numpy as np
import pytest

from src.engine import Engine
from src.paths import DEFAULT_MODEL_PATH, DEFAULT_VOICES_PATH
from src.stt import SpeechToText
from src.voice import VoiceSession

from test_voice import BLOCK, FakeCapture, FakeMic, FakeSink

URL = os.environ.get("LLM_LIVE_URL", "")
pytestmark = pytest.mark.skipif(not URL, reason="LLM_LIVE_URL not set "
                                "(needs a running llama-server)")
TURN_S = 40.0
# Replies begin to feel unnatural after two seconds (Miller 1968, cited for
# talking avatars by Maslych et al. 2025, arXiv 2507.22352). The limit is
# lower, close to what the app does, so that a change that slows it down shows.
REPLY_LIMIT_S = 1.2


class OrderedSink(FakeSink):
    """Also records the order in which frames and audio were sent."""

    def __init__(self):
        super().__init__()
        self.order: list[str] = []

    def send_json(self, payload):
        super().send_json(payload)
        self.order.append(payload["type"])

    def send_bytes(self, data):
        super().send_bytes(data)
        self.order.append("pcm")


@functools.lru_cache(maxsize=1)
def stt():
    return SpeechToText()


class Talk:
    """One conversation: say() speaks into the microphone, type() types."""

    def __init__(self, engine, **kw):
        self.engine = engine
        self.sink = OrderedSink()
        self.mic = FakeMic()
        self.session = VoiceSession(
            engine, self.sink, llm_url=URL, mic=self.mic, stt=stt(),
            sampling={"temperature": 0.0, "max_tokens": 200}, **kw)
        self.turn = 0

    def __enter__(self):
        self.session.start()
        return self

    def __exit__(self, *exc):
        self.session.stop()

    def feed(self, text):
        for chunk in spoken(self.engine, text):
            self.mic.q.put(chunk)

    def _ends(self):
        return [m for m in self.sink.frames()[0] if m["type"] == "end"]

    def _finish(self, before):
        self.sink.until(lambda: len(self._ends()) > before
                        or "voice_error" in self.sink.types(),
                        timeout=TURN_S, what="end of the reply")
        frames = self.sink.frames()[0]
        errors = [m for m in frames if m["type"] == "voice_error"]
        assert not errors, errors
        end = self._ends()[-1]
        # the client reports playback done; the session listens again
        self.session.playback_finished(end["id"])
        said = [m for m in frames if m["type"] == "voice_user"][-1]["text"]
        reply = [m for m in frames if m["type"] == "voice_reply"][-1]["text"]
        assert end["audio_seconds"] > 0.2, "the reply was not spoken"
        return said, reply

    def say(self, text):
        n = len(self._ends())
        self.feed(text)
        return self._finish(n)

    def type(self, text, image=None):
        n = len(self._ends())
        assert self.session.submit_text(text, image=image)
        return self._finish(n)


@pytest.fixture(scope="module")
def engine():
    return Engine(DEFAULT_MODEL_PATH, DEFAULT_VOICES_PATH)


def spoken(engine, text, voice="af_heart"):
    """`text` as 16 kHz microphone windows, with silence around it."""
    pcm = np.concatenate([s.audio for s in engine.stream(text, voice)])
    n = int(len(pcm) * 16000 / 24000)
    pcm = np.interp(np.arange(n) * 1.5, np.arange(len(pcm)), pcm)
    quiet = np.zeros(16000, np.float32)
    pcm = np.concatenate([quiet[:4800], pcm, quiet]).astype(np.float32)
    pcm = pcm[:len(pcm) // BLOCK * BLOCK]
    return list(pcm.reshape(-1, BLOCK))


def solid(r, g, b):
    return np.full((240, 320, 3), (r, g, b), np.uint8)


def test_spoken_question_is_heard_answered_and_spoken(engine):
    with Talk(engine) as talk:
        said, reply = talk.say("What is the capital city of France?")
        assert "france" in said.lower()
        assert "paris" in reply.lower()
        # the words appear before the answer starts
        order = talk.sink.order
        assert order.index("voice_user") < order.index("voice_reply_part")
        audio = np.concatenate(
            [np.frombuffer(b, "<i2") for b in talk.sink.frames()[1]])
        assert np.abs(audio).max() > 1000, "the spoken reply is silent"
        spans = [m for m in talk.sink.frames()[0] if m["type"] == "segment"]
        assert all(m["visemes"] and m["oculus"] for m in spans)


def test_kokoro_runs_on_the_gpu(engine):
    """A silent fall back to CPU makes every reply lag (R-3)."""
    assert "CUDAExecutionProvider" in engine.kokoro.sess.get_providers()


def test_speech_starts_before_the_reply_is_complete(engine):
    # A long reply: a short one is written faster than any sentence is
    # synthesized.
    persona = "You are a storyteller. Every reply is at least ten sentences."
    with Talk(engine, system_prompt=persona) as talk:
        talk.session.sampling["max_tokens"] = 600
        talk.type("Describe the ocean in ten long sentences.")
        order = talk.sink.order
        assert order.index("pcm") < order.index("voice_reply")


def test_the_reply_starts_within_a_natural_pause(engine):
    """From the user's last word to the avatar's first sound (R-31), while the
    model is still writing the rest and competes for the GPU (R-4). The
    average of three rounds counts."""
    persona = "You are a storyteller. Every reply is at least ten sentences."
    waits = []
    with Talk(engine, system_prompt=persona) as talk:
        for topic in ("the ocean", "a forest", "the desert"):
            # at the speed of speech: the model gets ready meanwhile (R-12)
            before = len(talk._ends())
            for chunk in spoken(engine, f"Tell me a story about {topic}."):
                talk.mic.q.put(chunk)
                time.sleep(BLOCK / 16000)
            talk._finish(before)
            marks = talk.session._traces[talk.session._turn].m
            waits.append(marks["tts_audio_sent"] - marks["speech_end"])
            print(f"{topic}: first sound after {waits[-1]:.2f} s, of which "
                  "speech synthesis "
                  f"{marks['tts_audio_sent'] - marks['tts_start']:.2f} s")
    average = sum(waits) / len(waits)
    print(f"average: {average:.2f} s")
    assert average < REPLY_LIMIT_S, waits


def test_spoken_facts_are_remembered(engine):
    with Talk(engine) as talk:
        talk.say("My favourite animal is the elephant.")
        _, reply = talk.say("Which animal is my favourite?")
        assert "elephant" in reply.lower()


def test_custom_persona_keeps_streaming_and_transcript(engine):
    persona = "You are a grumpy pirate. Always say arr."
    with Talk(engine, system_prompt=persona) as talk:
        said, reply = talk.say("What is the capital city of France?")
        assert "france" in said.lower()
        assert "arr" in reply.lower() and "*" not in reply


def test_dropped_image_is_seen(engine):
    with Talk(engine) as talk:
        _, reply = talk.type("What single color fills this picture?",
                             image=solid(255, 0, 0))
        assert "red" in reply.lower()


def test_captured_picture_is_seen_with_a_spoken_question(engine):
    capture = FakeCapture(frame=solid(0, 0, 255))
    with Talk(engine, capture=capture) as talk:
        _, reply = talk.say("What color do you see in the picture?")
        assert capture.grabs >= 1
        assert "blue" in reply.lower()


def test_talking_over_the_reply_interrupts_it(engine):
    with Talk(engine) as talk:
        n = len(talk._ends())
        talk.session.submit_text("Tell me a long story about a dragon.")
        talk.sink.until(lambda: "pcm" in talk.sink.order, timeout=TURN_S,
                        what="the story to start")
        talk.feed("Stop. What is the capital city of France?")
        talk.sink.until(lambda: "voice_interrupted" in talk.sink.types(),
                        timeout=TURN_S, what="the interruption")
        talk.sink.until(
            lambda: any("paris" in m.get("text", "").lower()
                        for m in talk.sink.frames()[0]
                        if m["type"] == "voice_reply"),
            timeout=TURN_S, what="the answer to the new question")
        assert "cancel" in talk.sink.types()
        assert len(talk._ends()) >= n
