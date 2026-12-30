"""Tests for echo cancellation (R-34), with a simulated room and clock. Real
speakers and microphones are for the user to try."""
import logging
import types

import numpy as np
import pytest

from src import echo as echo_module
from src.echo import EchoCanceller, SpeakerLine, ToMicRate
from src.mic import Microphone

import test_voice
from test_voice import FakeMic, make_session

SR = 16000


@pytest.mark.parametrize("rate, channels", [(48000, 2), (44100, 2),
                                            (16000, 1), (96000, 6)])
def test_any_format_becomes_16_khz_mono(rate, channels):
    def convert(hz):
        t = np.arange(rate) / rate
        tone = np.repeat(np.sin(2 * np.pi * hz * t)[:, None], channels, 1)
        block, to_mic = rate // 100, ToMicRate(rate, channels)
        return np.concatenate([
            to_mic(tone[i:i + block].astype(np.float32).tobytes())
            for i in range(0, rate, block)])
    out = convert(1000)
    assert abs(len(out) - SR) <= 2
    spectrum = np.abs(np.fft.rfft(out[1000:9000] * np.hanning(8000)))
    assert np.argmax(spectrum) == 500     # 1 kHz, no clicks between blocks
    assert np.sort(spectrum)[-4] < 0.01 * spectrum.max()
    assert 0.9 < np.abs(out[1000:]).max() < 1.05
    if rate > 40000:
        assert np.abs(convert(12000)[1000:]).max() < 0.02, "no aliasing"


def test_the_line_answers_by_time():
    line = SpeakerLine()
    assert not line.read(512, 5.0).any(), "nothing recorded yet"
    ramp = np.arange(1, SR + 1, dtype=np.float32)
    rng = np.random.default_rng(0)
    for i in range(100):    # each up to 8 ms late
        line.write(ramp[i * 160:(i + 1) * 160],
                   10 + (i + 1) * 0.01 + rng.uniform(0, 0.008))
    got = line.read(512, 11.0)
    end = SR - echo_module.LAG_S * SR
    assert got.all() and abs(got[-1] - end) < 0.01 * SR
    assert np.all(np.diff(got) == 1)
    again = line.read(512, 11.032)     # goes on where it was
    assert again[0] == got[-1] + 1 or not again.all()
    assert not line.read(512, 30.0).any(), "long over"
    line.write(ramp[:160], 40.0)       # nothing was recorded for a while
    assert line.read(160, 40.0 + echo_module.LAG_S).any()
    assert not line.read(512, 39.0).any()


class Room:
    """Speakers and a microphone on a simulated clock."""

    def __init__(self, monkeypatch, seconds=12, drift=1.0):
        self.now = 100.0
        monkeypatch.setattr(echo_module, "time", types.SimpleNamespace(
            monotonic=lambda: self.now))
        rng = np.random.default_rng(1)
        n = seconds * SR
        loud = np.repeat(rng.uniform(0, 1, n // 1600 + 1) > 0.3, 1600)[:n]
        voice = np.convolve(rng.standard_normal(n), np.ones(4) / 4, "same")
        self.played = (0.2 * voice * loud).astype(np.float32)
        room = rng.standard_normal(3200) * np.exp(-np.arange(3200) / 600)
        room[0] = 5
        echo = np.convolve(self.played, room / np.linalg.norm(room))[:n]
        self.echo = 0.5 * np.concatenate([np.zeros(960), echo])[:n]
        self.rng, self.drift, self.opened = rng, drift, []

    def open(self, speaker, on_audio):
        self.opened.append(speaker)
        self.on_audio = on_audio
        return speaker or "default", lambda: self.opened.append("closed")

    def run(self, canceller, user=None):
        heard = self.echo + (0 if user is None else user)
        events = [((i + 160) / SR * self.drift + self.rng.uniform(0, 0.01), 0, i)
                  for i in range(0, len(self.played) - 159, 160)]
        events += [((i + 512) / SR, 1, i)
                   for i in range(0, len(heard) - 511, 512)]
        out = []
        for t, kind, i in sorted(events):
            self.now = 100 + t
            if kind == 0:
                self.on_audio(self.played[i:i + 160])
            else:
                out.append(canceller.clean(heard[i:i + 512].astype(np.float32)))
        return heard[:len(out) * 512], np.concatenate(out)


def level(x):
    return 20 * np.log10(np.sqrt(np.mean(x ** 2)) + 1e-9)


# 1.0002 is as far apart as two real sound cards get
@pytest.mark.parametrize("drift, less", [(1.0, 15), (1.0002, 15), (1.001, 6)])
def test_the_echo_goes_and_the_user_stays(monkeypatch, caplog, drift, less):
    room = Room(monkeypatch, drift=drift)
    canceller = EchoCanceller("Speakers (X)", room.open, lambda: ())
    canceller.start()
    assert canceller.learning
    try:
        t = np.arange(len(room.echo)) / SR
        user = np.where((t > 8) & (t < 10), 0.2 * np.sin(2 * np.pi * 440 * t), 0)
        with caplog.at_level(logging.INFO, "backend.echo"):
            heard, clean = room.run(canceller, user)
            assert not canceller.learning, "12 s with sound"
            canceller.stop()
    finally:
        canceller.stop()
    before = slice(4 * SR, int(7.9 * SR))
    assert level(clean[before]) < level(heard[before]) - less
    during = slice(int(8.5 * SR), int(9.5 * SR))
    tone = np.abs(np.fft.rfft(clean[during]))
    assert np.argmax(tone) == 440 and tone[440] > 0.3 * 0.2 * SR / 2
    assert room.opened == ["Speakers (X)", "closed"]
    assert "went down by" in caplog.text


def test_this_pcs_speakers_can_be_recorded():
    """Only listens; plays nothing."""
    if not echo_module.windows_outputs()[0]:
        pytest.skip("no speakers")
    canceller = EchoCanceller()
    canceller.start()
    try:
        assert test_voice._wait_for(
            lambda: canceller._line._end_t is not None), "no blocks came"
        block = np.full(512, 0.01, np.float32)
        assert canceller.clean(block).shape == (512,)
    finally:
        canceller.stop()


def test_new_default_speakers_are_followed(monkeypatch):
    monkeypatch.setattr(echo_module, "CHECK_EVERY_S", 0.02)
    names, opened = [("A",)], []

    def opener(speaker, on_audio):
        opened.append(names[0])
        if names[0] == ("broken",):
            raise OSError("no")
        return "x", lambda: None

    canceller = EchoCanceller("", opener, lambda: names[0])
    canceller.start()
    try:
        for name in (("B",), ("broken",), ("C",)):
            names[0] = name
            assert test_voice._wait_for(lambda: opened[-1] == name)
    finally:
        canceller.stop()
    assert opened == [("A",), ("B",), ("broken",), ("C",)]


def test_the_microphone_gives_out_the_clean_sound(caplog):
    mic = Microphone(stream_factory=lambda callback: None)
    block = np.ones((512, 1), np.float32)
    mic.echo = types.SimpleNamespace(clean=lambda b: b * 0.5)
    mic._callback(block, 512, None, None)
    assert mic.q.get()[0] == 0.5

    def broken(_):
        raise ValueError("no")
    mic.echo = types.SimpleNamespace(clean=broken)
    for _ in range(3):
        mic._callback(block, 512, None, None)
        assert mic.q.get()[0] == 1.0
    assert caplog.text.count("goes on without it") == 1


def test_it_runs_with_the_microphone_and_can_be_switched(monkeypatch):
    made = []

    class Fake:
        def __init__(self, speaker):
            self.speaker, self.on = speaker, False
            made.append(self)

        def start(self):
            if self.speaker == "broken":
                raise OSError("no loopback")
            self.on = True

        def stop(self):
            self.on = False

    monkeypatch.setattr("src.voice.EchoCanceller", Fake)
    session, sink, engine, mic, llm, vad = make_session()
    assert isinstance(mic, FakeMic)
    session.apply_options(echo={"on": True, "speaker": "S"})
    session.start(mic=False)
    try:
        assert not made, "not while muted"
        session.start_mic()
        assert mic.echo is made[0] and made[0].on and made[0].speaker == "S"
        session.apply_options(echo={"on": True, "speaker": "S"})
        assert len(made) == 1, "nothing changed"
        session.apply_options(echo={"on": False, "speaker": "S"})
        assert mic.echo is None and not made[0].on
        session.apply_options(echo={"on": True, "speaker": "broken"})
        assert mic.echo is None and session.mic_on
        warning = [m for m in sink.frames()[0] if m["type"] == "voice_warning"]
        assert "no loopback" in warning[0]["message"]
        session.apply_options(echo={"on": True, "speaker": "T"})
        session.stop_mic()
        assert mic.echo is None and not made[-1].on
    finally:
        session.stop()


def test_the_microphone_tells_when_it_delivers_sound():
    """R-18: a Bluetooth one sends pure zeros while it is being connected."""
    from src.mic import Microphone
    mic = Microphone(stream_factory=lambda callback: None)
    mic._callback(np.zeros((512, 1), np.float32), 512, None, None)
    assert not mic.heard.is_set()
    mic._callback(np.full((512, 1), 1e-5, np.float32), 512, None, None)
    assert mic.heard.is_set()
