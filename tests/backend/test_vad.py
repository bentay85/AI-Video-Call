"""Tests for the torch-free Silero VAD stack (R-12): the streaming
VADIterator gating (fake probability scripts, fully deterministic), the
UtteranceTracker state machine (preroll, barge-in, silence filters,
max-length cap) and a small real-model smoke test (graphics card and CPU, tiny audio)."""
from __future__ import annotations

import time

import numpy as np
import pytest

from src.vad import (
    DEFAULT_VAD_MODEL,
    MIC_BLOCK,
    MIC_SR,
    OnnxVad,
    UtteranceTracker,
    VADIterator,
)


class FakeModel:
    """Scripts per-window speech probabilities (VADIterator's model port)."""

    def __init__(self, probs):
        self.probs = list(probs)
        self.calls = 0

    def reset_states(self, batch_size: int = 1) -> None:
        pass

    def __call__(self, chunk, sr=MIC_SR) -> float:
        p = self.probs[self.calls]
        self.calls += 1
        return p


def make_tracker(probs, initial_state="idle", **kw):
    vad = VADIterator(FakeModel(probs), threshold=0.5,
                      min_silence_duration_ms=500, speech_pad_ms=100)
    rec = {"utterances": [], "barge": 0, "levels": [], "states": []}
    tr = UtteranceTracker(
        vad,
        on_utterance=lambda a: rec["utterances"].append(a),
        on_barge_in=lambda: rec.update(barge=rec["barge"] + 1),
        on_level=lambda lv: rec["levels"].append(lv),
        on_state=lambda s: rec["states"].append(s),
        initial_state=initial_state, **kw)
    return tr, rec


def loud_chunks(n):
    return [np.full(MIC_BLOCK, 0.3, np.float32) for _ in range(n)]


def quiet_chunks(n):
    return [np.full(MIC_BLOCK, 0.001, np.float32) for _ in range(n)]


def test_pausing_is_silence_within_an_utterance():
    tr, rec = make_tracker([0.9] * 8 + [0.0] * 2 + [0.9] + [0.0] * 20)
    seen = []
    for chunk in loud_chunks(8) + quiet_chunks(2) + loud_chunks(1) \
            + quiet_chunks(20):
        tr.feed(chunk)
        seen.append(tr.pausing)
    assert seen[:11] == [False] * 8 + [True] * 2 + [False]
    assert seen[11] and not seen[-1], "over once the utterance is"
    assert len(rec["utterances"]) == 1


# ---------------------------------------------------------------- Iterator

def test_iterator_start_end_and_padding():
    # start at window 0; 1 loud window; then 20 silent windows -> end after
    # min_silence (500 ms = 15.6 windows) is exceeded.
    probs = [0.9] + [0.0] * 20
    it = VADIterator(FakeModel(probs), threshold=0.5,
                     min_silence_duration_ms=500, speech_pad_ms=100)
    events = []
    for _ in probs:
        ev = it(np.zeros(MIC_BLOCK, np.float32))
        if ev:
            events.append(ev)
    assert events[0] == {"start": 0}  # first ever segment: pad not clamped
    # temp_end at sample 2*512; pad 1600 - window 512 -> end at 2048
    assert events[1] == {"end": 2 * MIC_BLOCK + 1600 - MIC_BLOCK}
    assert len(events) == 2


def test_iterator_hysteresis_neg_threshold():
    # 0.45 sits between neg_threshold (0.35) and threshold: must NOT close.
    probs = [0.9, 0.45, 0.4] + [0.05] * 17
    it = VADIterator(FakeModel(probs), threshold=0.5,
                     min_silence_duration_ms=500, speech_pad_ms=100)
    events = [it(np.zeros(MIC_BLOCK, np.float32)) for _ in probs]
    ends = [i for i, e in enumerate(events) if e and "end" in e]
    # silence effectively starts at window 3 (first < neg_threshold):
    # temp_end=2048; the end fires once current_sample-temp_end > 8000,
    # i.e. at call 19 -> end = 2048 + 1600 - 512
    assert ends == [19]
    assert events[19] == {"end": 3136}
    assert not any(e and "start" in e for e in events[1:])


# ---------------------------------------------------------------- Tracker

def test_preroll_included_and_state_listening():
    probs = [0.1] * 3 + [0.9] * 6 + [0.0] * 20
    tr, rec = make_tracker(probs)
    for c in quiet_chunks(3) + loud_chunks(6):
        tr.feed(c)
    assert rec["states"] == ["listening"]
    assert tr.state == "listening"  # still in speech, no end event yet
    assert rec["utterances"] == []
    # feed silence until the VADIterator closes the segment
    for _ in range(20):
        tr.feed(np.zeros(MIC_BLOCK, np.float32))
    (audio,) = rec["utterances"]
    # 3 preroll + 6 loud + the trailing silence windows up to the end event
    assert audio.size >= (3 + 6) * MIC_BLOCK
    assert tr.state == "thinking"
    assert rec["barge"] == 0


def test_silent_channel_rejected_and_vad_reset():
    probs = [0.9] * 4
    tr, rec = make_tracker(probs)
    for c in quiet_chunks(4):  # VAD says speech, channel is silent
        tr.feed(c)
    assert rec["utterances"] == []
    assert rec["barge"] == 0
    assert rec["states"] == []  # no state churn for silent rejections
    assert not tr._in_speech
    assert tr.vad.triggered is False  # reset_states keeps it from re-firing


def test_a_quiet_rest_of_the_avatars_voice_does_not_interrupt_it():
    """R-34: after a turn of the user, what the echo canceller left of the
    first reply (28 times quieter) was taken for them."""
    def chunks(n, level):
        return [np.full(MIC_BLOCK, level, np.float32) for _ in range(n)]
    tr, rec = make_tracker([0.9] * 8 + [0.0] * 20 + [0.9] * 20)
    for c in chunks(8, 0.3) + chunks(20, 0.0):
        tr.feed(c)
    assert len(rec["utterances"]) == 1
    tr.set_state("speaking")
    for c in chunks(10, 0.02):
        tr.feed(c)
    assert rec["barge"] == 0 and not tr.in_speech
    for c in chunks(2, 0.1):     # the user, over the avatar's voice
        tr.feed(c)
    assert rec["barge"] == 1 and tr.in_speech


@pytest.mark.parametrize("level", [0.02, 0.3])
def test_nothing_interrupts_while_the_room_is_learnt(level):
    """R-34: the user has typed so far, so their loudness is not known."""
    learning = [True]
    tr, rec = make_tracker([0.9] * 20, initial_state="speaking",
                           learning=lambda: learning[0])
    for _ in range(10):
        tr.feed(np.full(MIC_BLOCK, level, np.float32))
    assert rec["barge"] == 0
    learning[0] = False
    tr.feed(np.full(MIC_BLOCK, level, np.float32))
    assert rec["barge"] == 1


def test_a_reply_plays_before_all_of_it_is_made():
    """The state is still "thinking" then."""
    tr, rec = make_tracker([0.9] * 20, initial_state="thinking",
                           learning=lambda: True, audible=lambda: True)
    for c in loud_chunks(10):
        tr.feed(c)
    assert rec["barge"] == 0


def test_the_users_first_words_need_no_level():
    tr, rec = make_tracker([0.9] * 8, initial_state="listening",
                           learning=lambda: True)
    for _ in range(8):
        tr.feed(np.full(MIC_BLOCK, 0.02, np.float32))
    assert tr.in_speech


def test_barge_in_during_thinking():
    probs = [0.9] * 8
    tr, rec = make_tracker(probs, initial_state="thinking")
    for c in loud_chunks(5):
        tr.feed(c)
    assert rec["barge"] == 0 and not tr.in_speech, "may still be a noise"
    for c in loud_chunks(3):
        tr.feed(c)
    assert tr.in_speech
    assert rec["barge"] == 1
    assert rec["states"] == ["listening"]


def test_end_finalizes_and_thinks():
    probs = [0.9] * 6 + [0.0] * 20
    tr, rec = make_tracker(probs)
    for c in loud_chunks(6):
        tr.feed(c)
    for _ in range(20):
        tr.feed(np.zeros(MIC_BLOCK, np.float32))
    assert len(rec["utterances"]) == 1
    assert rec["utterances"][0].size >= 6 * MIC_BLOCK
    assert tr.state == "thinking"
    # wall-clock stamp of the "end" event, used by the latency trace (A.2)
    assert tr.end_detected_at > 0.0


def test_quiet_capture_rejected_at_start():
    # VAD fires but the channel itself is near-silent (misconfigured mic):
    # the start is rejected, the VAD reset so it does not re-fire forever.
    probs = [0.9] * 4
    tr, rec = make_tracker(probs)
    for c in quiet_chunks(4):
        tr.feed(c)
    assert rec["utterances"] == []
    assert rec["states"] == []  # no state churn for silent rejections
    assert not tr._in_speech
    assert tr.vad.triggered is False  # reset_states keeps it from re-firing


def test_too_short_utterance_ignored():
    # Buffer long enough to hold speech but shorter than min_utterance_s:
    # the finalizer rejects it and leaves the tracker listening.
    probs = [0.9] + [0.0] * 20
    tr, rec = make_tracker(probs, preroll_chunks=1, min_utterance_s=1.0,
                           min_speech_windows=1)
    tr.feed(np.full(MIC_BLOCK, 0.3, np.float32))
    for _ in range(20):
        tr.feed(np.zeros(MIC_BLOCK, np.float32))
    assert rec["utterances"] == []
    assert rec["states"] == ["listening"]  # opened, then quietly ignored
    assert tr.state == "listening"


def test_typing_on_the_keyboard_changes_nothing():
    """Each key press fired the VAD for a window or two: it interrupted the
    avatar and left "You: (no transcript)" lines."""
    key = [0.9, 0.7] + [0.05] * 5
    probs = key * 100 + [0.0] * 20    # 22 s without a pause of 0.5 s
    tr, rec = make_tracker(probs, initial_state="speaking")
    longest = 0
    for c in loud_chunks(len(probs)):
        tr.feed(c)
        longest = max(longest, len(tr._utterance))
    assert rec["utterances"] == [] and rec["states"] == []
    assert rec["barge"] == 0 and tr.state == "speaking"
    assert longest < 20, "noise must not pile up in front of the next words"


def test_words_right_after_a_key_press_are_heard():
    probs = [0.9, 0.05, 0.05] + [0.9] * 11 + [0.0] * 20   # click, "stop"
    tr, rec = make_tracker(probs, initial_state="speaking")
    for c in loud_chunks(14) + quiet_chunks(20):
        tr.feed(c)
    assert rec["barge"] == 1
    assert rec["utterances"][0].size >= 14 * MIC_BLOCK


def test_max_length_cap():
    from src import vad as vad_mod
    cap = int(vad_mod.MAX_UTTERANCE_S * MIC_SR / MIC_BLOCK)  # 469 windows
    # talk past the cap, then stop: silence closes the post-cap segment
    probs = [0.9] * (cap + 10) + [0.0] * 20
    tr, rec = make_tracker(probs)
    for c in loud_chunks(cap + 10) + [np.zeros(MIC_BLOCK, np.float32)] * 20:
        tr.feed(c)
    # segment 1 force-closed by the cap, segment 2 (speech continues after
    # the cap - correct behaviour) closed by the trailing silence
    assert len(rec["utterances"]) == 2
    dur = rec["utterances"][0].size / MIC_SR
    assert vad_mod.MAX_UTTERANCE_S < dur < vad_mod.MAX_UTTERANCE_S + 1.0
    assert tr.state == "thinking"


def test_shortest_and_longest_speech_can_be_set():
    """R-32: the settings change a tracker that is listening."""
    tr, rec = make_tracker([0.9] * 3 + [0.0] * 20 + [0.9] * 200)
    tr.configure(min_speech_windows=3, max_utterance_s=5)
    for c in loud_chunks(3) + [np.zeros(MIC_BLOCK, np.float32)] * 20:
        tr.feed(c)
    assert len(rec["utterances"]) == 1      # 3 windows are enough now
    for c in loud_chunks(200):              # 6.4 s without a pause
        tr.feed(c)
    assert len(rec["utterances"]) == 2
    assert 5 < rec["utterances"][1].size / MIC_SR < 5.5


def test_level_callback_present():
    probs = [0.1]
    tr, rec = make_tracker(probs)
    tr.feed(np.full(MIC_BLOCK, 0.5, np.float32))
    assert rec["levels"] == [pytest.approx(1.0)]  # 0.5 rms * 8 clipped


# ------------------------------------------------------------- Real model

@pytest.mark.parametrize("device", ["gpu", "cpu"])
def test_real_model_smoke(device, monkeypatch):
    """R-24: on the graphics card unless the CPU is asked for."""
    if device == "cpu":
        monkeypatch.setenv("ONNX_PROVIDER", "CPUExecutionProvider")
    else:
        monkeypatch.delenv("ONNX_PROVIDER", raising=False)
    vad = OnnxVad(DEFAULT_VAD_MODEL)
    assert (vad.device, vad.fell_back) == (device, False)
    # digital silence: probability must stay low
    probs = [vad(np.zeros(MIC_BLOCK, np.float32)) for _ in range(20)]
    assert max(probs) < 0.3

    # synthetic harmonic-stack "speech": must clearly trigger
    n = 3 * MIC_SR
    t = np.arange(n) / MIC_SR
    sig = np.zeros(n, np.float32)
    for k in (1, 2, 3, 4):
        sig += (0.5 ** k) * np.sin(2 * np.pi * 180.0 * k * t + k)
    am = 0.55 + 0.45 * np.maximum(0.0, np.sin(2 * np.pi * 3.1 * t))
    sig = (sig * am).astype(np.float32)
    sig /= float(np.abs(sig).max())
    sig *= 0.8
    probs = [vad(sig[i:i + MIC_BLOCK])
             for i in range(0, n - MIC_BLOCK + 1, MIC_BLOCK)]
    assert max(probs) > 0.7


def test_conversations_share_the_model_but_not_the_audio_state():
    vad = OnnxVad(DEFAULT_VAD_MODEL)
    noise = np.random.default_rng(0).normal(0, 0.2, MIC_BLOCK)
    fresh = vad.fork()(noise)
    for _ in range(20):
        vad(noise)
    other = vad.fork()
    assert other.session is vad.session
    assert other(noise) == pytest.approx(fresh, abs=1e-4)


def test_keeps_up_with_the_microphone_on_the_graphics_card(monkeypatch):
    """A window is 32 ms long; the first one must not be a slow one either."""
    monkeypatch.delenv("ONNX_PROVIDER", raising=False)
    vad = OnnxVad(DEFAULT_VAD_MODEL)
    took = []
    for _ in range(200):
        t0 = time.perf_counter()
        vad(np.zeros(MIC_BLOCK, np.float32))
        took.append(1000 * (time.perf_counter() - t0))
    assert took[0] < 32 and np.median(took) < 8, (took[0], np.median(took))


def test_real_model_rejects_bad_window():
    vad = OnnxVad(DEFAULT_VAD_MODEL)
    with pytest.raises(ValueError):
        vad(np.zeros(300, np.float32))
