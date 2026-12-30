"""Tests for the face movement (R-7): what is sent, that it is one unbroken
run per utterance, and that nothing here can hold up or break the speech."""
import asyncio
import json
import sys
import threading
import time

import numpy as np
import pytest

from src import face as face_mod
from src.engine import Segment
from src.face import (FPS, HEAD_REST, RATE, Face, HeadSmoother, close_blinks,
                      to_model_rate)
from src.server import FrameSink, speak
from src.voice import VoiceSession

FRAME = RATE // FPS
WAIT = 16       # frames the model holds back, as the real one


class FakeModel:
    """One frame per 40 ms; the head turns with the frame number."""

    def __init__(self):
        self.resets = 0
        self.broken = False
        self.gate = None

    def reset(self):
        self.resets += 1
        self.samples = self.out = 0

    def _frames(self, count):
        out = np.zeros((max(count, 0), 118), np.float32)
        out[:, 106:109] = HEAD_REST
        out[:, 106] += 0.001 * (self.out + np.arange(len(out)))
        self.out += len(out)
        return out

    def __call__(self, audio):
        if self.gate is not None:
            self.gate.wait(5.0)
        if self.broken:
            raise RuntimeError("model broke")
        self.samples += len(audio)
        return self._frames(self.samples // FRAME - WAIT - self.out)

    def flush(self):
        return self._frames(self.samples // FRAME - self.out)


class FakeArkit:
    names = ["browInnerUp", "eyeBlinkLeft", "eyeBlinkRight", "eyeWideLeft",
             "eyeWideRight", "jawOpen", "mouthClose", "noseSneerLeft"]

    def __call__(self, frames):
        return np.tile(np.array([0.5, 0.75, 0.1, 0.4, 0.4, 1, 1, 0.2],
                                np.float32), (len(frames), 1))


@pytest.fixture
def fake():
    face = Face(FakeModel(), FakeArkit())
    yield face
    face.close()


def sound(seconds, rate=24000):
    return np.zeros(int(seconds * rate), np.float32)


def run(face, *segments, id="u1"):
    sent = []
    for i, seconds in enumerate(segments):
        face.feed(sent.append, id, sound(seconds), 24000, i == 0)
    face.finish(sent.append, id)
    face.close()
    return sent


def test_an_utterance_is_one_unbroken_run(fake):
    sent = run(fake, 1.5, 0.3, 2.2)
    assert fake._model.resets == 1, "not once per sentence"
    assert len(sent) > 2, "it arrives bit by bit"
    at = 0
    for message in sent:
        assert (message["type"], message["id"]) == ("face", "u1")
        assert message["start"] == pytest.approx((at + 0.5) / FPS, abs=1e-3)
        assert len(message["weights"]) == len(message["head"]) > 0
        at += len(message["head"])
    assert at == int(4.0 * FPS), "a frame for all of the speech"
    yaw = np.concatenate([m["head"] for m in sent])[:, 0]
    # a steady turn stays one through the smoothing, away from the ends
    assert np.allclose(np.diff(yaw)[8:-8], 0.001, atol=2e-5)
    json.dumps(sent)


def test_only_the_face_moves_never_the_mouth(fake):
    message = run(fake, 2.0)[0]
    assert message["names"] == ["browInnerUp", "eyeBlinkLeft", "eyeBlinkRight",
                                "eyeWideLeft", "eyeWideRight", "noseSneerLeft"]
    assert message["weights"][0] == [0.5, 1.0, 0.1, 0.0, 0.36, 0.2]


def test_blinks_close_the_eyes_and_small_lid_moves_stay():
    lid = close_blinks(np.linspace(0, 1, 101))
    assert np.allclose(lid[:31], np.linspace(0, 0.3, 31))
    assert (lid[65:] == 1.0).all() and (np.diff(lid) >= 0).all()


def test_the_head_is_smoothed_the_same_in_pieces():
    raw = np.random.default_rng(1).normal(size=(90, 3))
    whole = HeadSmoother()(raw, last=True)
    smooth = HeadSmoother()
    parts = [smooth(raw[a:b], last=b == 90)
             for a, b in ((0, 3), (3, 4), (4, 40), (40, 41), (41, 90))]
    assert np.allclose(np.concatenate(parts), whole) and whole.shape == (90, 3)
    assert np.abs(np.diff(whole, axis=0)).mean() \
        < 0.25 * np.abs(np.diff(raw, axis=0)).mean()


def test_resampling_keeps_speech_and_drops_what_does_not_fit():
    t = np.arange(24000) / 24000
    for hz, kept in ((300, True), (4000, True), (10000, False)):
        out = to_model_rate(np.sin(2 * np.pi * hz * t), 24000)
        assert len(out) == RATE
        want = np.sin(2 * np.pi * hz * np.arange(RATE) / RATE) * kept
        assert np.abs(out - want)[100:-100].max() < 0.01, hz
    same = np.ones(10, np.float32)
    assert np.array_equal(to_model_rate(same, RATE), same)


def test_the_speech_does_not_wait_for_it(fake):
    fake._model.gate = threading.Event()
    sent = []
    started = time.perf_counter()
    fake.feed(sent.append, "u1", sound(3), 24000, True)
    fake.finish(sent.append, "u1")
    assert time.perf_counter() - started < 0.5 and sent == []
    fake._model.gate.set()
    fake.close()
    assert sum(len(m["head"]) for m in sent) == 3 * FPS


def test_a_cancelled_reply_stops_and_the_next_one_runs(fake):
    old, new = [], []
    fake.feed(old.append, "voice-1", sound(3), 24000, True, lambda: True)
    fake.finish(old.append, "voice-1")
    fake.feed(new.append, "voice-2", sound(1), 24000, True, lambda: False)
    # late, and of an utterance that another one replaced
    fake.feed(old.append, "voice-1", sound(3), 24000, False)
    fake.finish(new.append, "voice-2")
    fake.close()
    assert old == []
    assert sum(len(m["head"]) for m in new) == FPS


def test_a_failure_costs_one_utterance_of_movement(fake, caplog):
    sent = []
    fake._model.broken = True
    fake.feed(sent.append, "u1", sound(2), 24000, True)
    fake.finish(sent.append, "u1")
    deadline = time.monotonic() + 5
    while "face movement failed" not in caplog.text:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    fake._model.broken = False
    fake.feed(sent.append, "u2", sound(2), 24000, True)
    fake.finish(sent.append, "u2")
    fake.close()
    assert {m["id"] for m in sent} == {"u2"}


def test_without_the_package_the_backend_still_loads(monkeypatch, caplog):
    monkeypatch.setitem(sys.modules, "callable_lipsync", None)
    assert face_mod.load() is None
    assert "face model failed to load" in caplog.text


class SpyFace:
    def __init__(self, order):
        self.order = order

    def feed(self, send_json, utterance_id, audio, rate, first, cancelled):
        self.order.append(("feed", utterance_id, len(audio), rate, first))

    def finish(self, send_json, utterance_id):
        self.order.append(("finish", utterance_id))


class TwoSentences:
    def first_voice(self, preferred):
        return preferred

    def stream(self, text, voice, speed=1.0, lang=None):
        for _ in range(2):
            yield Segment(audio=sound(0.2), sample_rate=24000, timings=[])


def test_speak_feeds_each_segment_after_it_was_sent():
    order = []

    class Sink:
        def send_json(self, payload):
            order.append(payload["type"])

        def send_bytes(self, data):
            order.append("audio")

    asyncio.run(speak(Sink(), {"id": "u1", "text": "hi"}, TwoSentences(),
                      SpyFace(order)))
    assert order == [
        "segment", "audio", ("feed", "u1", 4800, 24000, True),
        "segment", "audio", ("feed", "u1", 4800, 24000, False),
        "end", ("finish", "u1")]


def test_a_spoken_reply_is_one_utterance():
    """The sentences of a turn are synthesized one by one."""
    order = []

    class Llm:
        def check_server(self, *args, **kwargs):
            pass

    class Sink:
        def send_json(self, payload):
            pass

        def send_bytes(self, data):
            pass

    session = VoiceSession(TwoSentences(), Sink(), llm=Llm(), mic=object(),
                           vad_model=object(), face=SpyFace(order))
    worker = threading.Thread(target=session._synth_worker, daemon=True)
    worker.start()
    try:
        turn = session._turn
        session._synths[turn] = {"queued": 0, "done": 0}
        session._queue_synth(turn, [("One.", "en")])
        session._queue_synth(turn, [("Two.", "en")])
        session._await_synth(turn)
    finally:
        session._stop.set()
        worker.join(5)
    assert [e[-1] for e in order if e[0] == "feed"] == [
        True, False, False, False]
    assert order[-1] == ("finish", f"voice-{turn}")


def test_the_real_model_moves_the_face():
    face = face_mod.load()
    assert face is not None
    t = np.arange(3 * 24000) / 24000
    # a buzz in syllables: enough for the model to react to
    voice = (0.2 * np.sign(np.sin(2 * np.pi * 130 * t))
             * (np.sin(2 * np.pi * 3 * t) > 0)).astype(np.float32)
    sent = []
    face.feed(sent.append, "u1", voice, 24000, True)
    face.finish(sent.append, "u1")
    face.close()
    names = sent[0]["names"]
    assert {"browInnerUp", "eyeBlinkLeft", "eyeLookInLeft", "noseSneerLeft",
            "cheekSquintLeft"} <= set(names)
    assert not [n for n in names if n.startswith(("mouth", "jaw", "tongue"))]
    weights = np.concatenate([m["weights"] for m in sent])
    head = np.concatenate([m["head"] for m in sent])
    assert weights.shape == (3 * FPS, len(names)) and head.shape == (75, 3)
    assert weights.min() >= 0.0 and weights.max() <= 1.0
    assert np.isfinite(head).all() and 0.001 < np.abs(head).max() < 0.6
    assert np.ptp(weights, axis=0).max() > 0.05
