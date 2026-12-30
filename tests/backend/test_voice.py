"""Tests for the voice pipeline orchestration (R-12).

Everything is injected (fake engine/sink/mic/VAD model/llm), so the whole
VAD -> LLM -> TTS-fragment -> frame sequence runs deterministically with
no GPU, no audio hardware and no llama-server.
"""
from __future__ import annotations

import queue
import threading
import time

import numpy as np
import pytest

from src import llm as llm_module
from src import voice as voice_module
from src.engine import Segment, lang_for_voice, lang_in
from src.trace import TurnTrace
from src.voice import VoiceSession, voice_id

BLOCK = 512


class FakeSink:
    def __init__(self):
        self._lock = threading.Lock()
        self.json: list[dict] = []
        self.blobs: list[bytes] = []

    def send_json(self, payload: dict) -> None:
        with self._lock:
            self.json.append(payload)

    def send_bytes(self, data: bytes) -> None:
        with self._lock:
            self.blobs.append(data)

    def frames(self):
        with self._lock:
            return list(self.json), list(self.blobs)

    def states(self):
        return [m["state"] for m in self.frames()[0]
                if m.get("type") == "voice_state"]

    def types(self):
        return [m.get("type") for m in self.frames()[0]]

    def until(self, pred, timeout=5.0, what="condition"):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if pred():
                return
            time.sleep(0.01)
        raise AssertionError(f"timeout waiting for {what}: {self.frames()[0]}")


class FakeMic:
    def __init__(self):
        self.q: queue.Queue = queue.Queue()
        self.device = None
        self.started = 0
        self.stopped = 0

    def start(self):
        self.started += 1

    def stop(self):
        self.stopped += 1


class FakeEngine:
    """first_voice + stream: one 0.2 s segment per call, timings empty.
    Records the resolved synth language like the real Engine does
    (B-12: lang=None means derive it from the voice id)."""

    def __init__(self):
        self.texts: list[str] = []
        self.langs: list[str] = []
        self._lock = threading.Lock()

    def first_voice(self, preferred):
        return preferred

    def stream(self, text, voice, speed=1.0, lang=None):
        parts = [(text, None)] if isinstance(text, str) else text
        with self._lock:
            self.texts.append(" ".join(words for words, _ in parts))
            self.langs.append("+".join(
                lang or (lang_in(code, voice) if code else lang_for_voice(voice))
                for _, code in parts))
        yield Segment(audio=np.zeros(4800, np.float32), sample_rate=24000,
                      timings=[])


class FakeCapture:
    """Vision stand-in (R-18): returns a fixed frame, records grabs."""

    def __init__(self, source="desktop", frame=None, fail=False):
        self.source = source
        self.frame = frame if frame is not None \
            else np.full((6, 8, 3), 3, np.uint8)
        self.fail = fail
        self.max_px = 500_000
        self.grabs = 0
        self.warms = 0
        self.closed = 0
        self.applied: list[dict] = []

    def grab(self):
        self.grabs += 1
        if self.fail:
            raise RuntimeError("capture device on fire")
        return self.frame

    def warm(self):
        self.warms += 1
        return True

    def set_options(self, opts):
        # Mirrors the real FrameCapture: a dict in, unknown keys ignored.
        opts = dict(opts or {})
        self.applied.append(opts)
        if "source" in opts:
            self.source = str(opts["source"] or "off").strip().lower()

    def describe(self):
        return f"fake:{self.source}"

    def close(self):
        self.closed += 1


class FakeScriptedVad:
    """Scripts per-window probabilities for the real VADIterator."""

    def __init__(self, probs):
        self.probs = list(probs)
        self.calls = 0
        self._lock = threading.Lock()

    def reset_states(self, batch_size=1):
        pass

    def __call__(self, chunk, sr=16000):
        with self._lock:
            p = self.probs[min(self.calls, len(self.probs) - 1)]
            self.calls += 1
        return p


class FakeLlm:
    """health/has_vision/ask stand-ins; ask streams reply pieces, then returns
    the whole reply. `gate` (when given) parks ask() between streamed pieces
    so tests can interrupt at a known point."""

    def __init__(self, reply="Hello there. How are you?", gate=None,
                 pieces=None, error=None):
        self.reply = reply
        self.gate = gate          # threading.Event: cleared = parked at gate
        self.at_gate = threading.Event()
        self.pieces = pieces      # optional list of reply chunks to stream
        self.error = error        # when set, ask() raises it (LLM down)
        self.calls: list[dict] = []
        self.aborted = threading.Event()
        self.primed: list[list] = []   # history of each prime()
        self.prompts: list = []        # system prompt of each request
        self.prime_error = None
        self.looked: list[tuple] = []  # image and source of each prime()

    def prime(self, url, history=None, system_prompt=None, image=None,
              source="", language="English", several=False, tools=None):
        self.language, self.several = language, several
        self.looked.append((image, source))
        self.primed.append(history)
        self.prompts.append(system_prompt)
        if self.prime_error is not None:
            raise self.prime_error
        return {"prompt_n": 12, "prompt_ms": 100.0}

    def health(self, url, timeout=3.0):
        return True

    def context_length(self, url, timeout=3.0):
        return 8192

    def has_vision(self, url, timeout=3.0):
        return False  # exercises the "no image input" warning path

    def ask(self, url, text, history=None, image=None, system_prompt=None,
            on_text=None, **kw):
        self.prompts.append(system_prompt)
        self.calls.append({"text": text, "url": url,
                           "image": image, "history": list(history or []),
                           "cancel": kw.get("cancel"),
                           "kw": {k: v for k, v in kw.items()
                                  if k not in ("cancel", "trace",
                                               "on_tokens", "language", "clock",
                                               "tools", "steps", "on_calls",
                                               "several")}})
        self.clock = kw.get("clock")
        self.language, self.several = kw.get("language"), kw.get("several")
        if self.error is not None:
            raise self.error
        pieces = self.pieces if self.pieces is not None else [self.reply]
        for i, piece in enumerate(pieces):
            if on_text and on_text(piece) is False:
                self.aborted.set()
                return None
            if self.gate is not None and i < len(pieces) - 1:
                self.at_gate.set()
                self.gate.wait(timeout=5.0)
        return "".join(pieces).strip()


class FakeStt:
    """Speech-to-text stand-in: always hears the same words."""

    def __init__(self, transcript="heard words", error=None):
        self.transcript = transcript
        self.error = error
        self.calls: list[np.ndarray] = []

    def transcribe(self, audio, language=None):
        self.calls.append(audio)
        self.language = language
        if self.error is not None:
            raise self.error
        return self.transcript


def make_session(probs=None, capture=None, transcript="heard words",
                 stt_error=None, **llm_kw):
    sink = FakeSink()
    engine = FakeEngine()
    mic = FakeMic()
    llm = FakeLlm(**llm_kw)
    vad = FakeScriptedVad(probs if probs is not None else [0.1] * 400)
    session = VoiceSession(engine, sink, llm=llm, mic=mic, vad_model=vad,
                           stt=FakeStt(transcript, stt_error),
                           voice="am_adam", capture=capture)
    return session, sink, engine, mic, llm, vad


def speech_chunks(n_loud=6, n_silent=20):
    """Drives the real VADIterator/UtteranceTracker to start and close one
    utterance with the default options."""
    return ([np.full(BLOCK, 0.3, np.float32)] * n_loud
            + [np.zeros(BLOCK, np.float32)] * n_silent)


# ------------------------------------------------------------------ turns

def test_vad_settings_apply_to_an_open_microphone():
    """The settings panel pushes edits live: a longer pause setting must
    count for the running microphone, not only after Stop/Start."""
    session, sink, engine, mic, llm, vad = make_session(probs=[0.0])
    session.start()
    try:
        it = session._tracker.vad
        session.apply_options(vad_opts={"threshold": 0.7,
                                        "min_silence_ms": 900,
                                        "min_speech_ms": 320,
                                        "max_utterance_s": 30})
        assert (session._tracker._min_run, session._tracker._max_s) == (10, 30)
        assert session._tracker.vad is it    # same stream, not reopened
        assert it.threshold == pytest.approx(0.7)
        assert it.neg_threshold == pytest.approx(0.55)
        assert it.min_silence_samples == pytest.approx(16000 * 0.9)
    finally:
        session.stop()


def test_a_pause_of_200_ms_ends_a_turn_by_default():
    """R-31: the wait for silence is part of every reply's delay."""
    session, *_ = make_session(probs=[0.0])
    session.start()
    try:
        assert session._tracker.vad.min_silence_samples == 3200
        assert session._min_silence_s == pytest.approx(0.2)
    finally:
        session.stop()


def test_spoken_turn_streams_frames_and_states():
    # start after window 0, close after min_silence (200 ms = 7 windows)
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs)
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        frames, blobs = sink.frames()
        types = [m.get("type") for m in frames]
        assert "voice_user" in types and "voice_reply" in types
        # mic turn: the You-line placeholder arrives before the reply
        assert "voice_user_pending" in types \
            and types.index("voice_user_pending") < types.index("voice_reply")
        user = next(m for m in frames if m["type"] == "voice_user")
        reply = next(m for m in frames if m["type"] == "voice_reply")
        assert user["text"] == "heard words" and user["turn"] == 1
        assert reply["text"] == "Hello there. How are you?"
        # splitter: first sentence separate, rest follows
        assert engine.texts == ["Hello there.", "How are you?"]
        # every reply sentence is pushed to the UI as it is confirmed
        parts = [m for m in frames if m["type"] == "voice_reply_part"]
        assert [p["text"] for p in parts] == ["Hello there.", "How are you?"]
        assert all(p["turn"] == 1 for p in parts)
        segs = [m for m in frames if m["type"] == "segment"]
        assert [s["id"] for s in segs] == [voice_id(1)] * 2
        assert [s["segment"] for s in segs] == [0, 1]
        end = next(m for m in frames if m["type"] == "end")
        assert end["id"] == voice_id(1) and end["segments"] == 2
        assert end["audio_seconds"] == pytest.approx(0.4)
        assert len(blobs) == 2 and len(blobs[0]) == 4800 * 2
        # states: listening (start) -> thinking -> speaking
        assert session.state == "speaking"
        assert sink.states()[:3] == ["listening", "thinking", "speaking"]
        # client reports playback finished -> listening again
        session.playback_finished(voice_id(1))
        assert session.state == "listening"
        # the model gets the transcript, and the user sees it before the
        # reply starts
        assert llm.calls[0]["text"] == "heard words"
        assert session._stt.calls[0].size >= 3 * BLOCK
        assert types.index("voice_user") < types.index("voice_reply_part")
        assert types.index("voice_reply_part") < types.index("voice_reply")
    finally:
        session.stop()
    assert mic.started == 1 and mic.stopped == 1
    assert session.state == "idle"


def test_health_failure_does_not_start():
    sink, engine, mic, vad = FakeSink(), FakeEngine(), FakeMic(), FakeScriptedVad([0.1])

    class DeadLlm(FakeLlm):
        def health(self, url, timeout=3.0):
            return False

    session = VoiceSession(engine, sink, llm=DeadLlm(), mic=mic,
                           vad_model=vad)
    with pytest.raises(RuntimeError):
        session.start()
    assert mic.started == 0            # microphone never opened
    assert session.state == "idle"
    assert sink.frames()[0] == []      # start_voice() reports the error frame


def test_typed_text_turn_skips_vad():
    session, sink, engine, mic, llm, vad = make_session()
    session.start()
    try:
        assert session.submit_text("please say hi")
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert session._stt.calls == []
        assert llm.calls[0]["text"] == "please say hi"
        user = next(m for m in sink.json if m["type"] == "voice_user")
        assert user["text"] == "please say hi"  # typed text is the transcript
        # the reply (not the prompt) is what gets spoken, split as usual
        assert engine.texts == ["Hello there.", "How are you?"]
    finally:
        session.stop()


def test_submit_text_rejected_when_idle():
    session, sink, engine, mic, llm, vad = make_session()
    assert session.submit_text("hello") is False


def test_speech_without_words_is_not_answered():
    """A cough or a door passes the VAD but has no transcript: close the
    "You: (...)" line and listen on, without asking the model."""
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 6 + [0.0] * 30, transcript="")
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: "voice_user" in sink.types(), what="voice_user")
        sink.until(lambda: session.state == "listening", what="listening")
        assert [m["text"] for m in sink.json
                if m["type"] == "voice_user"] == [""]
        assert llm.calls == [] and engine.texts == []
        assert "voice_error" not in sink.types()
        assert session._history == []
    finally:
        session.stop()


def test_speech_to_text_failure_is_reported():
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 6 + [0.0] * 30, stt_error=RuntimeError("out of memory"))
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: "voice_error" in sink.types(), what="voice_error")
        types = sink.types()
        assert types.index("voice_user") < types.index("voice_error")
        sink.until(lambda: session.state == "listening", what="listening")
        assert llm.calls == []
    finally:
        session.stop()


def test_microphone_needs_speech_to_text_but_typing_does_not():
    sink, mic = FakeSink(), FakeMic()
    session = VoiceSession(FakeEngine(), sink, llm=FakeLlm(), mic=mic,
                           vad_model=FakeScriptedVad([0.1]), stt=None)
    session.start(mic=False)
    try:
        with pytest.raises(RuntimeError, match="speech-to-text"):
            session.start_mic()
        assert mic.started == 0
        assert session.submit_text("hi")
        sink.until(lambda: "end" in sink.types(), what="end frame")
    finally:
        session.stop()


def test_words_cut_off_before_the_reply_are_not_forgotten():
    """Pausing in mid-sentence starts a turn that the rest of the sentence
    interrupts: the first half must still reach the model."""
    waiting, release = threading.Event(), threading.Event()

    class SlowLlm(FakeLlm):
        def ask(self, url, text, history=None, **kw):
            if not self.calls:
                self.calls.append({"text": text, "history": []})
                waiting.set()
                release.wait(5.0)
                return None      # aborted before the first token
            return super().ask(url, text, history, **kw)

    sink, llm = FakeSink(), SlowLlm()
    session = VoiceSession(FakeEngine(), sink, llm=llm, mic=FakeMic(),
                           vad_model=FakeScriptedVad([0.1]), stt=FakeStt())
    session.start(mic=False)
    try:
        session.submit_text("my name is")
        assert waiting.wait(5.0)
        session.submit_text("Alex")
        release.set()
        sink.until(lambda: "end" in sink.types(), what="end frame")
        assert llm.calls[1]["history"] == [
            {"transcript": "my name is", "reply": "", "picture": ""}]
    finally:
        release.set()
        session.stop()


def test_llm_failure_still_sends_voice_user():
    """B-8: a mic turn shows "You: (...)" until its voice_user arrives, so
    one must also precede the error when the LLM call raises."""
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(
        probs=probs, error=RuntimeError("llama-server not reachable"))
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "voice_error"
                               for m in sink.json), what="voice_error frame")
        frames = sink.frames()[0]
        types = [m.get("type") for m in frames]
        assert "voice_user" in types, "placeholder would hang without it"
        assert types.index("voice_user") < types.index("voice_error")
        user = next(m for m in frames if m["type"] == "voice_user")
        assert user["text"] == "heard words"
    finally:
        session.stop()


def test_empty_reply_still_sends_voice_user():
    """B-8: model returned nothing to say - the heard transcript must still
    close the UI's "You: (...)" placeholder."""
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs,
                                                        reply="")
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "voice_user"
                               for m in sink.json), what="voice_user frame")
        user = next(m for m in sink.frames()[0]
                    if m["type"] == "voice_user")
        assert user["text"] == "heard words"
        assert not any(m.get("type") == "voice_reply"
                       for m in sink.frames()[0])
    finally:
        session.stop()


def test_typed_turn_with_image():
    """R-20: a dropped image rides along to the LLM on typed turns."""
    image = np.full((16, 24, 3), 123, np.uint8)
    session, sink, engine, mic, llm, vad = make_session()
    session.start()
    try:
        assert session.submit_text("what is this?", image=image)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        call = llm.calls[0]
        assert call["text"] == "what is this?"
        assert call["image"] is not None
        assert call["image"].shape == (16, 24, 3)
    finally:
        session.stop()


def test_typed_image_only_turn_reaches_llm():
    image = np.full((8, 8, 3), 7, np.uint8)
    session, sink, engine, mic, llm, vad = make_session()
    session.start()
    try:
        assert session.submit_text("", image=image)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert llm.calls[0]["text"] == ""
        assert llm.calls[0]["image"] is not None
    finally:
        session.stop()


def test_attach_plus_image_turn_does_not_leak_into_the_next_turn():
    """B-4: a dropped image reaches the backend twice - voice_attach at drop
    time and the image field of the typed turn. The pending voice_attach
    copy used to survive the typed turn and ride into the NEXT turn as a
    stale picture; the typed image must consume both."""
    dropped = np.full((8, 8, 3), 1, np.uint8)
    typed = np.full((8, 8, 3), 2, np.uint8)
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        session.attach_image(dropped)              # the drop itself
        assert session.submit_text("what is this?", image=typed)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="first end frame")
        assert llm.calls[0]["image"] is typed      # explicit image wins
        session.submit_text("no picture now")
        sink.until(lambda: len(llm.calls) >= 2, what="second LLM call")
        assert llm.calls[1]["image"] is None, (
            "the dropped image leaked into the following turn")
    finally:
        session.stop()


# ------------------------------------------------- conversation without mic
# R-18: the conversation box is a model turn whether or not the microphone
# is open; the mute button only gates the VAD side.

def test_typed_turn_runs_with_the_mic_closed():
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        assert mic.started == 0, "the microphone must stay closed"
        assert session._mic_on is False
        assert session.submit_text("what is on my screen?")
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert llm.calls[0]["text"] == "what is on my screen?"
        assert engine.texts == ["Hello there.", "How are you?"]
        # the reply is spoken; the typed line is never sent to the TTS engine
        assert "what is on my screen?" not in engine.texts
        # no listening gate without a microphone: the turn rests in "idle"
        sink.until(lambda: session.state == "idle", what="idle after turn")
        assert sink.json[-1] == {"type": "voice_state", "state": "idle"}
        assert not [m for m in sink.frames()[0] if m.get("type") == "mic_state"]
    finally:
        session.stop()
    assert mic.started == 0


def test_mic_close_and_reopen_keep_the_conversation():
    """stop_mic closes the microphone but keeps the session, its history and
    typed turns alive; start_mic re-opens the gate without a restart."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        assert session.submit_text("first")
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="first end frame")
        session.start_mic()
        assert mic.started == 1 and session._mic_on is True
        assert session.state == "listening"
        on = [m for m in sink.frames()[0] if m.get("type") == "mic_state"]
        assert on and on[-1]["on"] is True
        session.stop_mic()
        assert mic.stopped == 1 and session._mic_on is False
        off = [m for m in sink.frames()[0] if m.get("type") == "mic_state"]
        assert off[-1]["on"] is False
        assert session.state == "idle"
        # still the same conversation: typed turn works, history survived
        assert session.submit_text("second")
        sink.until(lambda: len(llm.calls) >= 2, what="second LLM call")
        assert llm.calls[1]["history"], "history must survive closing the mic"
        assert llm.calls[1]["history"][-1]["transcript"] == "first"
        # and the gate can be opened again on the same session
        session.start_mic()
        assert mic.started == 2 and session.state == "listening"
    finally:
        session.stop()


@pytest.mark.parametrize("comes", [True, False])
def test_the_user_waits_until_the_microphone_hears(comes, monkeypatch):
    """R-18: a Bluetooth microphone is open for seconds before any sound."""
    monkeypatch.setattr("src.voice.MIC_WAIT_S", 60 if comes else 0.2)
    session, sink, engine, mic, llm, vad = make_session()
    mic.heard = threading.Event()
    session.start()
    try:
        def states():
            return [(m["on"], m["hears"]) for m in sink.frames()[0]
                    if m["type"] == "mic_state"]
        assert states()[0] == (True, False)
        if comes:
            mic.heard.set()
        sink.until(lambda: len(states()) == 2, what="the microphone")
        assert states()[1] == (True, True)
    finally:
        session.stop()


def test_echo_cancellation_starts_before_the_microphone(monkeypatch):
    """R-34: the other way round it took 3.3 s with a Bluetooth one."""
    order = []

    class Echo:
        def __init__(self, speaker):
            pass

        def start(self):
            order.append("echo")

        def stop(self):
            order.append("echo off")

    monkeypatch.setattr("src.voice.EchoCanceller", Echo)
    session, sink, engine, mic, llm, vad = make_session()
    session._echo_opts = {"on": True}

    def broken():
        order.append("mic")
        raise RuntimeError("no such device")

    mic.start = broken
    session.start(mic=False)
    try:
        with pytest.raises(RuntimeError, match="no such device"):
            session.start_mic()
        assert order == ["echo", "mic", "echo off"]
        assert not session.mic_on
    finally:
        session.stop()


def test_start_mic_needs_a_live_llm():
    """Opening the microphone fails fast (that is an explicit user action);
    the closed-mic conversation path does not check at start."""
    sink, engine, mic, vad = FakeSink(), FakeEngine(), FakeMic(), \
        FakeScriptedVad([0.1])

    class DeadLlm(FakeLlm):
        def health(self, url, timeout=3.0):
            return False

    session = VoiceSession(engine, sink, llm=DeadLlm(), mic=mic,
                           vad_model=vad)
    session.start(mic=False)      # no fail-fast: llama-server may still load
    assert session._running is True
    assert sink.frames()[0] == []
    with pytest.raises(RuntimeError):
        session.start_mic()
    assert mic.started == 0
    session.stop()


def test_the_llm_is_told_the_avatars_name():
    """R-16: in the request and in what is read ahead of it, which must be
    the same text; a new name counts from the next turn."""
    llm = FakeLlm()
    session = VoiceSession(FakeEngine(), FakeSink(), llm=llm,
                           vad_model=FakeScriptedVad([0.1]),
                           system_prompt="Pirate", avatar_name="Ada")
    session.start(mic=False)
    try:
        session.prepare()
        assert _wait_for(lambda: llm.primed)
        session.submit_text("hi")
        assert _wait_for(lambda: llm.calls)
        assert set(llm.prompts) == {llm_module.with_name("Pirate", "Ada")}
        session.apply_options(avatar_name="Bob")
        assert session._persona() == llm_module.with_name("Pirate", "Bob")
        session.apply_options(voice="af_heart")
        assert "Bob" in session._persona()      # not sent: stays
    finally:
        session.stop()


def test_the_language_reaches_the_ears_and_the_replies():
    """R-33: also when it is read ahead, or the LLM reads all of it twice."""
    session, sink, engine, mic, llm, vad = make_session()
    stt = FakeStt()
    session._stt = stt
    session.apply_options(user_language="de")
    session.start(mic=False)
    try:
        session.prepare()
        assert _wait_for(lambda: llm.primed) and llm.language == "English"
        session._hear(9, np.zeros(16000, np.float32), None, TurnTrace(9))
        assert stt.language == "de"
        session.apply_options(user_language="", voice="jf_alpha")
        assert session._home == "ja", "the voice says it when nothing is set"
        session.submit_text("hi")
        sink.until(lambda: "end" in sink.types(), what="end")
        assert llm.language == "Japanese"
        assert llm.several
        session._hear(9, np.zeros(16000, np.float32), None, TurnTrace(9))
        assert stt.language is None, "speech-to-text detects it"
        session.apply_options(avatar_language="fr", user_language="ja")
        session.submit_text("hi")
        assert _wait_for(lambda: sink.types().count("end") == 2)
        assert llm.language == "French" and not llm.several
        session._hear(9, np.zeros(16000, np.float32), None, TurnTrace(9))
        assert stt.language == "ja"
        session.apply_options(speed=1.0)
        assert session._home == "fr" and session._user_language == "ja", "stays"
    finally:
        session.stop()


@pytest.mark.parametrize("one, langs", [
    (False, ["en-us+fr-fr+en-us", "en-us+ja", "en-us"]),
    (True, ["en-us+fr-fr+en-us", "en-us+ja", "en-us"])])
def test_tags_pick_the_sounds_and_are_not_shown(one, langs):
    """R-33: only the LLM sees its own tags again, so that it keeps on."""
    pieces = ["[e", "n] It is <f", "r>au revoir</", "fr> in French. Or <ja>",
              "さようなら</ja>", "! Try it."]
    session, sink, engine, mic, llm, vad = make_session(pieces=pieces)
    session.apply_options(voice="af_heart",
                          avatar_language="en" if one else "")
    session.start(mic=False)
    try:
        session.submit_text("how do I say goodbye?")
        sink.until(lambda: "end" in sink.types(), what="end")
        assert engine.langs == langs
        assert engine.texts[0].startswith("It is au revoir")
        frames = sink.frames()[0]
        shown = [m["text"] for m in frames if m["type"] == "voice_reply_part"]
        assert shown == ["It is au revoir in French.", "Or さようなら!", "Try it."]
        assert [m["text"] for m in frames if m["type"] == "voice_reply"] \
            == [" ".join(shown)]
        assert session._history[-1]["reply"] == "".join(pieces)
        assert llm.clock.startswith("[Now: ") \
            and llm.clock.endswith(llm_module.ONLY_NOTE) \
            and session._history[-1]["clock"] == llm.clock, "R-41"
    finally:
        session.stop()


def test_the_avatar_waits_for_its_name():
    """R-35: before it nothing is answered, shown, kept or looked at."""
    sink, llm, stt = FakeSink(), FakeLlm(), FakeStt()
    capture = FakeCapture()
    session = VoiceSession(FakeEngine(), sink, llm=llm, stt=stt,
                           mic=FakeMic(), vad_model=FakeScriptedVad([0.1]),
                           capture=capture, avatar_name="Jane", wake=True)
    session.start()

    def asleep():
        return [m["asleep"] for m in sink.frames()[0]
                if m["type"] == "voice_asleep"]

    def ends():
        return sink.types().count("end")

    try:
        assert asleep() == [True]
        grabs = capture.grabs
        stt.transcript = "What a nice day."
        session._on_utterance(np.zeros(16000, np.float32))
        assert _wait_for(lambda: stt.calls)
        time.sleep(0.2)
        assert stt.calls and not llm.calls and session._history == []
        assert not {"voice_user", "voice_user_pending"} & set(sink.types())
        assert capture.grabs == grabs

        stt.transcript = "Jane, how are you?"
        session._on_utterance(np.zeros(16000, np.float32))
        sink.until(lambda: ends() == 1, what="the answer")
        assert llm.calls[0]["text"] == "Jane, how are you?"
        assert not llm.calls[0]["history"] and asleep() == [True, False]
        session.playback_finished(f"voice-{session._turn}")

        stt.transcript = "And tomorrow?"   # no timeout, no name needed
        session._on_utterance(np.zeros(16000, np.float32))
        sink.until(lambda: ends() == 2, what="the second answer")
        session.playback_finished(f"voice-{session._turn}")

        stt.transcript = "Bye, Jane."
        session._on_utterance(np.zeros(16000, np.float32))
        sink.until(lambda: ends() == 3, what="the farewell")
        assert asleep() == [True, False, True]
        session.playback_finished(f"voice-{session._turn}")

        stt.transcript = "Now what?"
        session._on_utterance(np.zeros(16000, np.float32))
        time.sleep(0.4)
        assert len(llm.calls) == 3
        session.submit_text("typed")       # always answered
        sink.until(lambda: ends() == 4, what="the typed one")
        assert session.asleep
        session.apply_options(wake=False)
        assert asleep()[-1] is False
    finally:
        session.stop()


def test_apply_options_reconfigures_a_live_session():
    # own Microphone (never opened here): the device option must be movable
    session = VoiceSession(FakeEngine(), FakeSink(), llm=FakeLlm(),
                           vad_model=FakeScriptedVad([0.1]))
    session.start(mic=False)
    try:
        session.apply_options(voice="af_heart", system_prompt="be terse",
                              sampling={"temperature": 0.3},
                              vad_opts={"min_silence_ms": 800}, speed=1.2)
        assert session.voice == "af_heart"
        assert session.system_prompt == "be terse"
        assert session.sampling == {"temperature": 0.3}
        assert session.vad_opts == {"min_silence_ms": 800}
        assert session._min_silence_s == pytest.approx(0.8)
        assert session.speed == pytest.approx(1.2)
        # a new device is picked up while the mic is closed...
        session.apply_options(device="Microphone (New)")
        assert session._mic.device == "Microphone (New)"
        # ...and while it is open: the old stream closes, start() opens it
        session._mic_on = True
        session.apply_options(device="Microphone (New)")
        assert session.mic_on, "the same device is left alone"
        session.apply_options(device="Microphone (Later)")
        assert session._mic.device == "Microphone (Later)"
        assert not session.mic_on
    finally:
        session._mic_on = False
        session.stop()


def test_closing_the_microphone_lets_the_reply_finish():
    """R-18: muting is not interrupting."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start()
    try:
        assert session.submit_text("hello")
        session.stop_mic()
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="the reply")
        assert not any(m.get("type") == "voice_interrupted"
                       for m in sink.json)
    finally:
        session.stop()


def test_apply_options_back_to_system_default():
    """B-5: the mic picker's "<system default>" entry sends device=""; it
    must rebuild the Microphone with None. Before the "" / absent split,
    going back to the default after choosing a specific mic did nothing
    until an app restart."""
    session = VoiceSession(FakeEngine(), FakeSink(), llm=FakeLlm(),
                           vad_model=FakeScriptedVad([0.1]))
    session.start(mic=False)
    try:
        session.apply_options(device="Microphone (Realtek)")
        assert session._mic.device == "Microphone (Realtek)"
        session.apply_options(device="")
        assert session._mic.device is None
        assert session._mic_device is None
        # no device key at all still leaves the choice alone
        session.apply_options(device="Microphone (Realtek)")
        session.apply_options()
        assert session._mic.device == "Microphone (Realtek)"
    finally:
        session.stop()


def test_synth_language_follows_the_voice():
    """B-12: with no explicit lang every synth call derives the phonemizer
    language from the CURRENT voice id, so non-English voices get right
    phonemes and a mid-session voice switch (R-16 picker) stays
    consistent instead of pinning everything to en-us."""
    session, sink, engine, mic, llm, vad = make_session()
    session.apply_options(voice="jf_alpha")
    session.start(mic=False)                    # typed turns only
    try:
        assert session.submit_text("go")
        sink.until(lambda: engine.langs
                   and all(l == "ja" for l in engine.langs),
                   what="ja synths")
        session.apply_options(voice="bf_emma")   # British
        assert session.submit_text("again")
        sink.until(lambda: len(engine.langs) >= 4, what="second turn")
        assert engine.langs[-1] == "en-gb"
        assert session.lang is None             # nothing was pinned
    finally:
        session.stop()


# ------------------------------------------------------- vision attachment
# R-18: the desktop/webcam frame is captured at end-of-speech and rides into
# the model request; a dropped image overrides it for one turn only.

def test_vision_frame_captured_at_end_of_speech():
    frame = np.full((12, 16, 3), 200, np.uint8)
    shot = FakeCapture(source="desktop", frame=frame)
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs,
                                                        capture=shot)
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert shot.grabs == 1, "exactly one capture per spoken turn"
        call = llm.calls[0]
        assert call["image"] is not None
        assert call["image"].shape == (12, 16, 3)
        assert call["text"] == "heard words"      # words + image together
        captured = [m for m in sink.frames()[0] if m["type"] == "voice_captured"]
        assert captured and captured[0]["source"] == "desktop"
        assert captured[0]["image"] == [16, 12]   # W,H for the UI
        # the model is told what the picture is, the transcript is not
        assert call["kw"]["source"] == "desktop"
        user = next(m for m in sink.frames()[0] if m["type"] == "voice_user")
        assert set(user) == {"type", "turn", "text"}
        assert session._history[0]["picture"] == "desktop"
    finally:
        session.stop()


def test_vision_off_sends_no_image():
    shot = FakeCapture(source="off")
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs,
                                                        capture=shot)
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert shot.grabs == 0
        assert llm.calls[0]["image"] is None
        assert llm.calls[0]["kw"]["source"] == ""
    finally:
        session.stop()


def test_attached_image_overrides_capture_for_one_turn():
    attached = np.full((4, 4, 3), 11, np.uint8)
    shot = FakeCapture(source="webcam", frame=np.full((6, 6, 3), 22, np.uint8))
    probs = [0.9] * 6 + [0.0] * 30 + [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs,
                                                        capture=shot)
    session.start()
    try:
        session.attach_image(attached)
        assert [m for m in sink.frames()[0] if m["type"] == "voice_attached"]
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: len(llm.calls) >= 1, what="first LLM call")
        assert llm.calls[0]["image"].shape == (4, 4, 3), "the dropped image wins"
        assert shot.grabs == 0, "no automatic capture while one is attached"
        session.playback_finished(voice_id(session._turn))
        sink.until(lambda: session.state == "listening", what="listening again")
        # next turn: the automatic capture resumes
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: len(llm.calls) >= 2, what="second LLM call")
        assert shot.grabs == 1
        assert llm.calls[1]["image"].shape == (6, 6, 3)
        assert [c["kw"]["source"] for c in llm.calls] == ["attached", "webcam"]
    finally:
        session.stop()


def _used(sink):
    return sink.types().count("voice_image_used")


def test_a_dropped_image_stays_until_it_is_answered():
    """A pause in mid-sentence ends a turn: going on must not cost the
    image, and neither must a noise or a failed reply (R-18)."""
    dropped = np.full((4, 4, 3), 11, np.uint8)
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        capture=FakeCapture(source="webcam"), gate=gate,
        pieces=["So", " what. ", "Yes."])
    session.start(mic=False)
    try:
        session.attach_image(dropped)
        assert session.submit_text("what do you think of")
        assert llm.at_gate.wait(3)      # nothing was said yet
        assert _used(sink) == 0
        llm.at_gate.clear()
        assert session.submit_text("this one?")   # cuts the first one off
        gate.set()
        sink.until(lambda: "end" in sink.types(), what="the reply")
        assert [c["kw"]["source"] for c in llm.calls] == ["attached"] * 2
        assert np.array_equal(llm.calls[1]["image"], dropped)
        assert _used(sink) == 1
        types = sink.types()
        assert types.index("voice_image_used") < types.index("end")
        assert session._pending_image is None and session._lent is None
    finally:
        gate.set()
        session.stop()


def test_noise_and_a_failed_reply_do_not_use_up_a_dropped_image():
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 6 + [0.0] * 30, transcript="",
        capture=FakeCapture(source="off"), error=RuntimeError("LLM is down"))
    session.start()
    try:
        session.attach_image(np.full((4, 4, 3), 11, np.uint8))
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        sink.until(lambda: "voice_user" in sink.types(), what="the noise")
        assert _wait_for(lambda: session._pending_image is not None)
        assert _wait_for(lambda: session.state == "listening")
        assert session.submit_text("what is it?")
        sink.until(lambda: "voice_error" in sink.types(), what="the failure")
        assert _wait_for(lambda: session._pending_image is not None)
        assert _used(sink) == 0
    finally:
        session.stop()


def test_a_newer_or_removed_image_wins_over_the_one_given_back():
    session, sink, engine, mic, llm, vad = make_session()
    old, new = (np.full((4, 4, 3), v, np.uint8) for v in (1, 2))
    session._lent = old
    session.attach_image(new)
    session._image_used(session._turn)   # the answer to the old one
    assert _used(sink) == 0, "the client would drop the newer one"
    assert np.array_equal(session._pending_image, new)
    session._lent = old
    session._give_image_back()
    assert np.array_equal(session._pending_image, new)
    session._pending_image, session._lent = None, old
    session.attach_image(None)           # Remove, while the model thinks
    session._give_image_back()
    assert session._pending_image is None


def test_attached_image_is_used_up_by_a_typed_turn():
    attached = np.full((5, 7, 3), 9, np.uint8)
    shot = FakeCapture(source="off")
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        session.attach_image(attached)
        assert session.submit_text("look at this")
        sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                   what="end frame")
        assert llm.calls[0]["image"] is not None
        assert session._pending_image is None, "attachment consumed"
        # the following turn is text-only again
        assert session.submit_text("and now?")
        sink.until(lambda: len(llm.calls) >= 2, what="second LLM call")
        assert llm.calls[1]["image"] is None
        assert [c["kw"]["source"] for c in llm.calls] == ["attached", ""]
    finally:
        session.stop()


def test_typed_turn_carries_a_webcam_picture_but_never_the_screen():
    shot = FakeCapture(source="webcam")
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        def ask(text, **kw):
            n = len(llm.calls)
            assert session.submit_text(text, **kw)
            sink.until(lambda: len(llm.calls) > n, what="llm call")
            return llm.calls[n]["kw"]["source"], llm.calls[n]["image"]

        source, image = ask("do you see me?")
        assert source == "webcam" and image is not None and shot.grabs == 1
        assert any(m["type"] == "voice_captured" and m["source"] == "webcam"
                   for m in sink.frames()[0]), "the client logs it"
        # an image of the user's own goes first
        source, _ = ask("and this?", image=np.zeros((4, 4, 3), np.uint8))
        assert source == "attached" and shot.grabs == 1
        shot.fail = True   # the message is still answered
        assert ask("still there?") == ("", None)
        shot.fail, shot.source = False, "desktop"
        grabs = shot.grabs
        assert ask("and my screen?") == ("", None) and shot.grabs == grabs
    finally:
        session.stop()


def test_removed_attachment_is_not_sent():
    """The Remove button used to clear only the client's copy, so the next
    turn still showed the model the image the user had taken back."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        session.attach_image(np.zeros((4, 4, 3), np.uint8))
        session.attach_image(None)
        assert session.submit_text("hello")
        sink.until(lambda: bool(llm.calls), what="llm call")
        assert llm.calls[0]["image"] is None
    finally:
        session.stop()


def test_capture_failure_is_non_fatal(caplog):
    import logging
    shot = FakeCapture(source="desktop", fail=True)
    probs = [0.9] * 6 + [0.0] * 30
    session, sink, engine, mic, llm, vad = make_session(probs=probs,
                                                        capture=shot)
    session.start()
    try:
        with caplog.at_level(logging.ERROR, logger="backend.voice"):
            for chunk in speech_chunks(6, 30):
                mic.q.put(chunk)
            sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                       what="the turn still completes")
        assert llm.calls[0]["image"] is None
        warns = [m for m in sink.frames()[0] if m["type"] == "voice_warning"]
        assert warns and "capture failed" in warns[0]["message"]
        errors = [r for r in caplog.records if r.levelno >= logging.ERROR
                  and "capture failed" in r.getMessage()]
        assert errors, "the failed capture is in the log"
        assert errors[0].exc_info, "with the exception detail for debugging"
    finally:
        session.stop()


def test_vision_settings_update_a_running_session():
    shot = FakeCapture(source="off")
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        session.set_vision({"source": "desktop", "x": 12, "y": 34,
                            "width": 800, "height": 600, "nonsense": 1})
        assert shot.applied and shot.source == "desktop"
        # The session forwards the settings dict as-is; FrameCapture drops
        # keys it does not know (test_capture.py covers that filtering).
        assert shot.applied[0]["x"] == 12
        session.apply_options(vision={"source": "webcam"})
        assert shot.source == "webcam"
    finally:
        session.stop()
    assert shot.closed == 1, "the camera is released when the session stops"


# ------------------------------------------------------------------- tracing

def _timing_lines(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "backend.timing"]


def test_turn_trace_collects_marks_and_reports(caplog):
    """One typed turn: every backend mark is set, and the client's
    voice_timing frame completes the trace with one TIMING log line."""
    import logging
    from src.trace import TurnTrace  # noqa: F401 (sanity import)
    session, sink, engine, mic, llm, vad = make_session()
    session.start()
    try:
        with caplog.at_level(logging.INFO, logger="backend.timing"):
            assert session.submit_text("hello")
            sink.until(lambda: any(m.get("type") == "end" for m in sink.json),
                       what="end frame")
            trace = session._traces[1]
            for name in ("speech_end", "vad_detected", "llm_first_token",
                         "sentence1_queued", "tts_start",
                         "tts_audio_sent"):
                assert name in trace.m, f"missing mark {name}"
            # marks must not go backwards
            marks = trace.m
            assert marks["speech_end"] <= marks["llm_first_token"] \
                <= marks["sentence1_queued"] \
                <= marks["tts_start"] <= marks["tts_audio_sent"]
            now_ms = int(time.time() * 1000)
            session.record_client_timing({
                "id": voice_id(1), "pcm_rx_ms": now_ms,
                "play_ms": now_ms + 5, "output_latency_ms": 40.0})
        assert 1 not in session._traces  # reported and dropped
    finally:
        session.stop()
    line = _timing_lines(caplog)[-1]
    assert "TIMING turn=1 src=typed" in line
    assert "godot_pcm_rx=" in line and "audible_est=" in line
    assert "END-TO-END speech_end->audible" in line


def test_record_client_timing_ignores_unknown_ids():
    session, sink, engine, mic, llm, vad = make_session()
    session.record_client_timing({"id": "u3", "pcm_rx_ms": 1})
    session.record_client_timing({"id": "voice-99", "pcm_rx_ms": 1})
    session.record_client_timing({"id": "voice-nonsense", "pcm_rx_ms": 1})
    assert session._traces == {}


def test_barge_in_reports_interrupted_trace(caplog):
    import logging
    probs = [0.9] * 6 + [0.0] * 30
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        probs=probs,
        pieces=["First sentence here. ", "Second sentence follows."],
        gate=gate)
    session.start()
    try:
        with caplog.at_level(logging.INFO, logger="backend.timing"):
            session.submit_text("first question")
            llm.at_gate.wait(timeout=5.0)
            for chunk in speech_chunks(6, 0):
                mic.q.put(chunk)
            sink.until(lambda: any(m.get("type") == "cancel"
                                   for m in sink.json), what="cancel frame")
            gate.set()
        assert 1 not in session._traces
        line = _timing_lines(caplog)[-1]
        assert "turn=1" in line and "INCOMPLETE (interrupted)" in line
    finally:
        gate.set()
        session.stop()


# -------------------------------------------------------------- barge-in

def test_barge_in_cancels_turn_and_aborts_llm():
    probs = [0.9] * 6 + [0.0] * 30
    gate = threading.Event()  # cleared: ask() parks between streamed pieces
    session, sink, engine, mic, llm, vad = make_session(
        probs=probs,
        pieces=["First sentence here. ", "Second sentence follows."],
        gate=gate)
    session.start()
    try:
        session.submit_text("first question")
        # park point: the first reply piece has streamed (so a fragment is
        # already being synthesized) and ask() is waiting for the second
        llm.at_gate.wait(timeout=5.0)
        # user starts speaking while the assistant still thinks/speaks
        for chunk in speech_chunks(6, 0):
            mic.q.put(chunk)
        sink.until(lambda: any(m.get("type") == "cancel" for m in sink.json),
                   what="cancel frame")
        gate.set()  # let ask() continue: it must now see the abort
        sink.until(llm.aborted.is_set, timeout=5.0, what="llm abort")
        # an interrupted turn stays in the history: the
        # model must not forget what it was asked and had already said
        sink.until(lambda: bool(session._history),
                   timeout=5.0, what="interrupted turn kept in history")
        # a typed line is known even though its turn was cut short
        assert session._history[-1]["transcript"] == "first question"
        assert session._history[-1]["reply"] == "First sentence here."
        frames = sink.frames()[0]
        cancel = next(m for m in frames if m["type"] == "cancel")
        assert cancel["id"] == voice_id(1)
        interrupted = next(m for m in frames
                           if m["type"] == "voice_interrupted")
        assert interrupted["turn"] == 2
        assert session._turn == 2
        # the aborted turn never reports an end frame
        frames = sink.frames()[0]
        assert not [m for m in frames if m.get("type") == "end"]
        # only fragments emitted before the cancel reached the client
        segs = [m for m in frames if m["type"] == "segment"]
        assert all(s["id"] == voice_id(1) for s in segs)
        assert len(segs) <= 2
        # and the second fragment never reached the synthesizer (the first
        # one either made it before the cancel or was dropped from the queue)
        assert all(t == "First sentence here." for t in engine.texts)
        assert len(engine.texts) <= 1
    finally:
        gate.set()
        session.stop()


# ----------------------------------------------------- explicit turn cancel

def test_ui_cancel_stops_turn_and_drops_queue():
    """B-9: voice_cancel (Stop pressed / avatar switched mid-turn) drops the
    thinking turn AND utterances still queued - nothing may produce speech
    for a superseded request. Reuses the barge-in machinery, so the client
    gets its cancel/voice_interrupted frames and the session rests."""
    probs = [0.1] * 400  # microphone stays quiet: the typed turn drives it
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        probs=probs,
        pieces=["First sentence here. ", "Second sentence follows."],
        gate=gate)
    session.start()
    try:
        session.submit_text("first question")
        llm.at_gate.wait(timeout=5.0)   # parked between reply sentences
        # an utterance still waiting behind the thinking turn (white-box:
        # a second submit_text would barge in through the UI path instead)
        session._utt_q.put((np.zeros(BLOCK, np.float32), None, "", "queued",
                            TurnTrace("q")))
        session.cancel()
        frames = sink.frames()[0]
        cancel = next(m for m in frames if m["type"] == "cancel")
        assert cancel["id"] == voice_id(1)
        interrupted = next(m for m in frames
                           if m["type"] == "voice_interrupted")
        assert interrupted["turn"] == 2
        gate.set()  # ask() wakes up, sees the newer turn, aborts
        sink.until(llm.aborted.is_set, timeout=5.0, what="llm abort")
        # the queued utterance is gone: the LLM was never asked again
        sink.until(lambda: session.state == "listening",
                   what="resting state after cancel")
        assert len(llm.calls) == 1
        assert llm.calls[0]["text"] == "first question"
        # only the fragment streamed before the cancel ever synthesised
        assert all(t == "First sentence here." for t in engine.texts)
        assert len(engine.texts) <= 1
        assert not [m for m in sink.frames()[0]
                    if m["type"] in ("end", "voice_reply")]
    finally:
        gate.set()
        session.stop()


def test_ui_cancel_with_nothing_in_flight():
    """B-9: cancel is a no-op when no turn is queued or running - no stray
    cancel/voice_interrupted frames, the resting state stays."""
    session, sink, engine, mic, llm, vad = make_session(probs=[0.1] * 400)
    session.start()
    try:
        session.cancel()
        frames = sink.frames()[0]
        assert not [m for m in frames
                    if m["type"] in ("cancel", "voice_interrupted",
                                     "voice_user")]
        assert session.state == "listening"
    finally:
        session.stop()


def test_barge_in_closes_user_placeholder():
    """B-8 follow-through: a MIC turn interrupted before it is transcribed
    gets no voice_user of its own, so _barge_in closes the UI's "You: (...)"
    stand-in with an empty one."""
    hearing, release = threading.Event(), threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 6 + [0.0] * 30)

    def slow(audio, language):
        hearing.set()
        release.wait(5.0)
        return "too late"

    session._stt.transcribe = slow
    session.start()
    try:
        for chunk in speech_chunks(6, 30):
            mic.q.put(chunk)
        assert hearing.wait(5.0)
        assert session._user_pending_turn == 1
        session._barge_in()
        release.set()
        sink.until(lambda: bool(session._history), what="words remembered")
        users = [m for m in sink.frames()[0] if m["type"] == "voice_user"]
        assert users == [{"type": "voice_user", "turn": 1, "text": ""}]
        assert session._user_pending_turn is None
        assert session._history[0]["transcript"] == "too late"
        assert llm.calls == []
    finally:
        release.set()
        session.stop()


def test_session_without_a_voice_uses_the_default():
    """voice is optional in the protocol; an empty id made Kokoro raise."""
    voices = []

    class SpyEngine(FakeEngine):
        def stream(self, text, voice, speed=1.0, lang=None):
            voices.append(voice)
            return super().stream(text, voice, speed, lang)

    sink = FakeSink()
    session = VoiceSession(SpyEngine(), sink, llm=FakeLlm(), mic=FakeMic(),
                           vad_model=FakeScriptedVad([0.1]))
    session.start(mic=False)
    try:
        assert session.submit_text("hi")
        sink.until(lambda: "end" in sink.types(), what="end frame")
        assert set(voices) == {"am_adam"}
    finally:
        session.stop()


def test_a_language_the_user_asked_for_stays():
    """R-33: also for questions in another one."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        for i, (text, reply) in enumerate((
                ("Speak Chinese from now on.", "[zh] 好的。"),
                ("What am I doing?", "[zh] 你好。"),
                ("English again.", "[en] Sure."),
                ("Fine.", "[en] Yes."))):
            llm.reply = reply
            session.submit_text(text)
            sink.until(lambda: sink.types().count("end") == i + 1, what="end")
            session.playback_finished(f"voice-{session._turn}")
        assert [c["kw"].get("asked", "") for c in llm.calls] == [
            "", "zh", "zh", "en"]
    finally:
        session.stop()


def test_every_turn_gets_its_own_number():
    """Only a barge-in used to advance the turn, so an ordinary conversation
    logged and reported every exchange as turn 1."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        for n in (1, 2, 3):
            assert session.submit_text(f"question {n}")
            sink.until(lambda: session.state == "speaking", what="speaking")
            session.playback_finished(voice_id(n))
            assert session.state == "idle", n
        ends = [m["id"] for m in sink.json if m["type"] == "end"]
        assert ends == [voice_id(1), voice_id(2), voice_id(3)]
        assert not [m for m in sink.json if m["type"] == "cancel"]
    finally:
        session.stop()


def test_cancel_closes_the_placeholder_of_a_queued_spoken_turn():
    """Speech that ends while another turn still runs is queued under the
    NEXT turn number; cancelling must close its "You: (...)" line too."""
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        pieces=["First sentence here. ", "Second sentence follows."],
        gate=gate)
    session.start()
    try:
        session.submit_text("first question")
        llm.at_gate.wait(timeout=5.0)
        session._on_utterance(np.full(BLOCK, 0.3, np.float32))
        assert session._user_pending_turn == 2
        session.cancel()
        assert {"type": "voice_user", "turn": 2, "text": ""} in sink.json
        assert session._user_pending_turn is None
    finally:
        gate.set()
        session.stop()


def test_synthesis_failure_reaches_the_client_once():
    """A voice that cannot be synthesized used to give a silent reply with
    the reason only in the log."""
    session, sink, engine, mic, llm, vad = make_session()

    def broken(*a, **kw):
        raise RuntimeError("no such language")

    engine.stream = broken
    session.start(mic=False)
    try:
        assert session.submit_text("hi")   # two sentences come back
        sink.until(lambda: any(m["type"] == "end" for m in sink.json),
                   what="end frame")
        errors = [m for m in sink.json if m["type"] == "voice_error"]
        assert len(errors) == 1 and "no such language" in errors[0]["message"]
    finally:
        session.stop()


def test_emoji_only_fragment_is_shown_but_not_spoken():
    session, sink, engine, mic, llm, vad = make_session(
        reply="Hello there. \U0001f600")
    session.start(mic=False)
    try:
        assert session.submit_text("hi")
        sink.until(lambda: any(m["type"] == "end" for m in sink.json),
                   what="end frame")
        assert engine.texts == ["Hello there."]
        parts = [m["text"] for m in sink.json
                 if m["type"] == "voice_reply_part"]
        assert parts == ["Hello there.", "\U0001f600"]
    finally:
        session.stop()


# ------------------------------------------------------------- watchdog

def test_watchdog_resumes_listening_without_report():
    session, sink, engine, mic, llm, vad = make_session()
    session._mic_on = True  # the watchdog resumes the listening gate only
                            # while the microphone is open (R-18)
    session.state = "speaking"
    session._playback_deadline = time.monotonic() - 1.0
    session._watchdog()
    assert session.state == "listening"
    assert sink.json[-1] == {"type": "voice_state", "state": "listening"}


def test_watchdog_with_mic_closed_rests_in_idle():
    """R-18: with the microphone closed there is no listening gate, so a
    finished turn returns the session to "idle"."""
    session, sink, engine, mic, llm, vad = make_session()
    session.state = "speaking"
    session._playback_deadline = time.monotonic() - 1.0
    session._watchdog()
    assert session.state == "idle"
    assert sink.json[-1] == {"type": "voice_state", "state": "idle"}


def test_playback_finished_ignores_foreign_ids():
    session, sink, engine, mic, llm, vad = make_session()
    session._mic_on = True
    session.state = "speaking"
    session.playback_finished("typed-utterance-9")
    session.playback_finished("voice-notanumber")
    session.playback_finished("voice-99")  # older turn, not current
    assert session.state == "speaking"
    session.playback_finished(voice_id(session._turn))
    assert session.state == "listening"


def test_barge_in_cancels_the_llm_request_token():
    """B-14: the barge-in path fires the in-flight request's CancelToken, so
    a prefill that has produced no token yet is aborted too."""
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 6 + [0.0] * 30,
        pieces=["First sentence here. ", "Second sentence follows."],
        gate=gate)
    session.start()
    try:
        session.submit_text("first question")
        llm.at_gate.wait(timeout=5.0)
        token = llm.calls[0]["cancel"]
        assert token is not None and not token.cancelled
        session.cancel()
        assert token.cancelled
    finally:
        gate.set()
        session.stop()


def test_session_sampling_is_whitelisted():
    """B-25: an unknown sampling key from the UI no longer reaches ask() as
    a keyword (it raised TypeError and failed the turn)."""
    session, sink, engine, mic, llm, vad = make_session()
    session.apply_options(sampling={"temperature": 0.5, "bogus": 1})
    session.start(mic=False)
    try:
        assert session.submit_text("hi")
        sink.until(lambda: bool(llm.calls), what="llm call")
        assert llm.calls[0]["kw"] == {"temperature": 0.5, "source": ""}
    finally:
        session.stop()


def test_first_sentence_is_spoken_while_the_model_still_writes():
    """R-4/R-12: audio of sentence one leaves before sentence two exists."""
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        gate=gate, pieces=["First sentence here. ", "Second one follows."],
        reply="First sentence here. Second one follows.")
    session.start(mic=False)
    try:
        session.submit_text("go")
        assert llm.at_gate.wait(5.0)
        sink.until(lambda: sink.frames()[1], what="audio of sentence one")
        assert "voice_reply" not in sink.types()
        assert engine.texts == ["First sentence here."]
        gate.set()
        sink.until(lambda: "end" in sink.types(), what="end frame")
        assert engine.texts[1] == "Second one follows."
    finally:
        gate.set()
        session.stop()


def _wait_for(pred, timeout=3.0):
    deadline = time.monotonic() + timeout
    while not pred() and time.monotonic() < deadline:
        time.sleep(0.01)
    return pred()


def test_llm_is_prepared_while_the_user_speaks(monkeypatch):
    monkeypatch.setattr(voice_module, "PREPARE_EVERY_S", 0.01)
    session, sink, engine, mic, llm, vad = make_session(probs=[0.9] * 400)
    session.start()
    try:
        session._history = [{"transcript": "a", "reply": "b"}]
        time.sleep(0.25)
        assert llm.primed == [], "nobody is speaking yet"
        for _ in range(8):
            mic.q.put(np.full(BLOCK, 0.3, np.float32))
        assert _wait_for(lambda: len(llm.primed) >= 3), "not kept awake"
        assert llm.primed[0] == [{"transcript": "a", "reply": "b"}]
        session.stop_mic()
        time.sleep(0.15)
        n = len(llm.primed)
        time.sleep(0.25)
        assert len(llm.primed) == n, "still running with the microphone closed"
    finally:
        session.stop()


def test_llm_is_prepared_once_per_typing_signal():
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        session.prepare()
        assert _wait_for(lambda: llm.primed)
        time.sleep(0.3)
        assert len(llm.primed) == 1
    finally:
        session.stop()


def test_no_preparing_while_a_reply_is_written(monkeypatch):
    monkeypatch.setattr(voice_module, "PREPARE_EVERY_S", 0.01)
    gate = threading.Event()
    session, sink, engine, mic, llm, vad = make_session(
        gate=gate, pieces=["One. ", "Two."])
    session.start(mic=False)
    try:
        session.submit_text("hi")
        assert llm.at_gate.wait(3)
        session.prepare()
        time.sleep(0.3)
        assert llm.primed == []
    finally:
        gate.set()
        session.stop()


class NumberedCapture(FakeCapture):
    """Every picture is another one: its value counts the grabs."""

    def grab(self):
        super().grab()
        return np.full((6, 8, 3), self.grabs, np.uint8)


def test_pictures_are_read_ahead_and_the_latest_one_counts(monkeypatch):
    """R-12: reading the picture is most of the wait for a reply."""
    monkeypatch.setattr(voice_module, "PICTURE_EVERY_S", 0.05)
    shot = NumberedCapture(source="desktop")
    # talks through the first 10 windows, silent afterwards
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 10 + [0.0] * 30, capture=shot)
    session.start()
    try:
        for chunk in speech_chunks(10, 0):
            mic.q.put(chunk)
        assert _wait_for(lambda: len(llm.looked) >= 4)
        # the conversation first, or the next picture would cost more
        assert llm.looked[0] == (None, "")
        assert all(source == "desktop" for _, source in llm.looked[1:])
        for chunk in speech_chunks(0, 30):
            mic.q.put(chunk)
        sink.until(lambda: llm.calls, what="the question")
        call = llm.calls[0]
        assert call["image"] is llm.looked[-1][0], "read ahead for nothing"
        assert call["image"][0, 0, 0] >= 3 and call["kw"]["source"] == "desktop"
        n = len(llm.looked)
        sink.until(lambda: "end" in sink.types(), what="the reply")
        assert session._seen is None, "used up"
        time.sleep(0.2)
        assert len(llm.looked) == n, "nobody speaks"
    finally:
        session.stop()


def test_no_new_picture_while_the_user_pauses(monkeypatch):
    """The turn may be over: it would have to wait for that picture."""
    monkeypatch.setattr(voice_module, "PICTURE_EVERY_S", 0.01)
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 8 + [0.0] * 30, capture=NumberedCapture("desktop"))
    session.start()
    try:
        for chunk in speech_chunks(8, 2):   # 64 ms of silence: still open
            mic.q.put(chunk)
        assert _wait_for(lambda: session._tracker.pausing)
        time.sleep(0.15)
        n = len(llm.looked)
        time.sleep(0.3)
        assert len(llm.looked) == n
    finally:
        session.stop()


def test_a_picture_read_long_ago_is_taken_again(monkeypatch):
    shot = NumberedCapture(source="webcam")
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        session.prepare()   # typing
        assert _wait_for(lambda: session._seen)
        assert session.submit_text("one")
        sink.until(lambda: len(llm.calls) == 1, what="first question")
        assert llm.calls[0]["image"][0, 0, 0] == 1 and shot.grabs == 1
        sink.until(lambda: "end" in sink.types(), what="the reply")
        session.playback_finished(voice_id(session._turn))
        session.prepare()
        assert _wait_for(lambda: session._seen)
        monkeypatch.setattr(voice_module, "PICTURE_MAX_AGE_S", 0.0)
        time.sleep(0.02)
        assert session.submit_text("two")
        sink.until(lambda: len(llm.calls) == 2, what="second question")
        assert llm.calls[1]["image"][0, 0, 0] == 3
    finally:
        session.stop()


def test_typing_never_reads_the_screen_and_a_new_source_forgets(monkeypatch):
    shot = NumberedCapture(source="desktop")
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        session.prepare()
        assert _wait_for(lambda: llm.looked)
        time.sleep(0.2)
        assert shot.grabs == 0 and llm.looked == [(None, "")]
        session._seen = (np.zeros((2, 2, 3), np.uint8), "desktop", 0.0)
        session.set_vision({"source": "webcam"})
        assert session._seen is None
    finally:
        session.stop()


def test_a_dropped_image_stops_the_pictures_until_the_next_turn(monkeypatch):
    monkeypatch.setattr(voice_module, "PICTURE_EVERY_S", 0.01)
    monkeypatch.setattr(voice_module, "PREPARE_EVERY_S", 0.01)
    dropped = np.full((4, 4, 3), 200, np.uint8)

    class Capture(NumberedCapture):
        def grab(self):   # dropped while the third picture is being taken
            image = super().grab()
            if self.grabs == 3:
                session.attach_image(dropped)
            return image

    shot = Capture(source="webcam")
    session, sink, engine, mic, llm, vad = make_session(
        probs=[0.9] * 8 + [0.0] * 30 + [0.9] * 400, capture=shot)
    session.start()
    try:
        for chunk in speech_chunks(8, 0):
            mic.q.put(chunk)
        assert _wait_for(lambda: sum(s == "attached"
                                     for _, s in llm.looked) >= 3)
        assert shot.grabs == 3, "no more pictures"
        assert [s for _, s in llm.looked if s][:3] == [
            "webcam", "webcam", "attached"], "the third was not sent"
        for chunk in speech_chunks(0, 30):
            mic.q.put(chunk)
        sink.until(lambda: "end" in sink.types(), what="the reply")
        assert np.array_equal(llm.calls[0]["image"], dropped)
        assert shot.grabs == 3
        # the next turn: the camera again
        session.playback_finished(voice_id(session._turn))
        for chunk in speech_chunks(8, 0):
            mic.q.put(chunk)
        assert _wait_for(lambda: shot.grabs > 3)
        assert _wait_for(lambda: llm.looked[-1][1] == "webcam")
    finally:
        session.stop()


def test_a_dropped_image_is_read_at_once_and_shrunk():
    shot = FakeCapture(source="webcam")
    shot.max_px = 100
    session, sink, engine, mic, llm, vad = make_session(capture=shot)
    session.start(mic=False)
    try:
        big = np.random.default_rng(0).integers(0, 255, (40, 40, 3), np.uint8)
        session.attach_image(big)
        assert _wait_for(lambda: len(llm.looked) == 2)
        image, source = llm.looked[1]
        assert source == "attached" and image.shape == (10, 10, 3)
        time.sleep(0.8)
        assert len(llm.looked) == 2, "once is enough"
        # the client sends the file again with a typed message: same picture
        assert session.submit_text("what is it?", image=big)
        sink.until(lambda: llm.calls, what="the question")
        assert np.array_equal(llm.calls[0]["image"], image)
        assert shot.grabs == 0
    finally:
        session.stop()


def test_a_failed_preparation_is_logged_once_and_harmless(monkeypatch, caplog):
    monkeypatch.setattr(voice_module, "PREPARE_EVERY_S", 0.01)
    session, sink, engine, mic, llm, vad = make_session()
    llm.prime_error = OSError("LLM is down")
    session.start(mic=False)
    try:
        for i in range(3):
            session.prepare()
            assert _wait_for(lambda: len(llm.primed) > i)
        assert caplog.text.count("could not prepare") == 1
        session.submit_text("hi")
        sink.until(lambda: "end" in sink.types(), what="the reply")
        assert "voice_error" not in sink.types()
    finally:
        session.stop()


def test_context_settings_reach_a_running_conversation():
    """R-39: more turns and older pictures, from the next turn on."""
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    picture = np.zeros((90, 120, 3), np.uint8)
    try:
        session.apply_options(context={"history": "turns", "turns": 8,
                                       "pictures": 0})
        for i in range(9):
            session.submit_text(f"question {i}", image=picture)
            sink.until(lambda: sink.types().count("end") == i + 1,
                       what=f"end of turn {i}")
            session.playback_finished(voice_id(i + 1))
        history = llm.calls[8]["history"]
        assert len(history) == 8
        assert all(h["image"].startswith("data:image/") for h in history)
        assert all(llm_module.KEPT_PICTURES in p for p in llm.prompts)
        session.apply_options(context={"history": "turns", "turns": 2})
        session.submit_text("last")
        sink.until(lambda: sink.types().count("end") == 10, what="end")
        assert len(session._history) == 2
        assert not any("image" in h for h in session._history)
    finally:
        session.stop()


def test_a_request_that_is_too_long_is_repeated_shorter():
    session, sink, engine, mic, llm, vad = make_session()
    ask = llm.ask

    def strict(url, text, history=None, **kw):
        if len(history) > 1:
            raise llm_module.ContextFull("too long")
        return ask(url, text, history, **kw)

    llm.ask = strict
    session._history = [{"transcript": str(i), "reply": "r"} for i in range(6)]
    session.start(mic=False)
    try:
        session.submit_text("hello")
        sink.until(lambda: "end" in sink.types(), what="end of the reply")
        assert "voice_error" not in sink.types()
        assert [h["transcript"] for h in llm.calls[0]["history"]] == ["5"]
    finally:
        session.stop()


def test_what_was_dropped_is_read_again_before_the_next_turn(monkeypatch):
    """R-39: during the reply, not when the user waits for the next one."""
    session, sink, engine, mic, llm, vad = make_session()
    session.apply_options(context={"history": "turns"})
    session._history = [{"transcript": str(i), "reply": "r"} for i in range(6)]
    session.start(mic=False)
    try:
        session.submit_text("hello")
        sink.until(lambda: "end" in sink.types(), what="end of the reply")
        assert _wait_for(lambda: llm.primed)
        assert [h["transcript"] for h in llm.primed[-1]] == [
            "1", "2", "3", "4", "5", "hello"]
        time.sleep(0.4)
        assert len(llm.primed) == 1, "once"
    finally:
        session.stop()


def test_history_keeps_all_turns_that_fit():
    session, sink, engine, mic, llm, vad = make_session()
    session.start(mic=False)
    try:
        for i in range(8):
            session.submit_text(f"question {i}")
            sink.until(lambda: sink.types().count("end") == i + 1,
                       what=f"end of turn {i}")
            session.playback_finished(voice_id(i + 1))
        assert [h["transcript"] for h in llm.calls[7]["history"]] == [
            f"question {i}" for i in range(7)]
        assert all(h["reply"] for h in llm.calls[7]["history"])
    finally:
        session.stop()
