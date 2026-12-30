"""Engine integration tests: real Kokoro inference on tiny inputs.

Forced to the CPU execution provider so these stay within resource limits;
the user verifies GPU runs. Skipped automatically when the model files are
not present.
"""

from __future__ import annotations

import os

import numpy as np
import pytest

os.environ["ONNX_PROVIDER"] = "CPUExecutionProvider"

from src.engine import Engine, Segment, close_breaks, edges_on_sound  # noqa: E402
from src.paths import DEFAULT_MODEL_PATH as MODEL  # noqa: E402
from src.paths import DEFAULT_VOICES_PATH as VOICES  # noqa: E402
from src.stream import segment_header  # noqa: E402
from src.visemes import visemes_from_timings  # noqa: E402

pytestmark = pytest.mark.skipif(
    not (MODEL.exists() and VOICES.exists()),
    reason="model files not downloaded",
)


@pytest.fixture(scope="module")
def engine() -> Engine:
    return Engine(MODEL, VOICES)


def test_model_reports_phoneme_durations(engine: Engine):
    assert engine.kokoro.has_timings, (
        "model has no duration output; use the model-files-v1.1 release export"
    )


def test_stream_yields_audio_with_timed_visemes(engine: Engine):
    segments = list(engine.stream("Hello there.", engine.first_voice("am_adam")))
    assert len(segments) >= 1
    for segment in segments:
        assert isinstance(segment, Segment)
        assert segment.sample_rate == 24000
        assert len(segment.audio) > 0
        duration = segment.duration
        assert segment.timings, "expected phoneme timings from this export"
        assert segment.timings[0].start >= 0.0
        assert segment.timings[-1].end <= duration + 1e-3
        for a, b in zip(segment.timings, segment.timings[1:]):
            assert a.end <= b.start + 1e-6  # monotonic
        visemes = visemes_from_timings(segment.timings)
        assert visemes
        for a, b in zip(visemes, visemes[1:]):
            assert a["t1"] <= b["t0"] + 1e-6


def test_edges_move_forward_but_the_end_stays():
    edges = edges_on_sound(np.array([0, 240, 4800, 9600, 24000, 24000]), 24000)
    assert edges.tolist() == [0, 0, 3480, 8280, 24000, 24000]


def _tone_and_silence(silence_ms: int):
    """n i, a silence at the mark, x a: each sound 100 ms, and their edges."""
    tone = 0.5 * np.sin(np.arange(4800) / 10).astype(np.float32)
    gap = 24 * silence_ms
    audio = np.concatenate((tone, np.zeros(gap, np.float32), tone))
    edges = np.array([0, 2400, 4800, 4800 + gap, 7200 + gap, 9600 + gap])
    return audio, edges


def test_a_break_inside_a_chinese_word_is_closed():
    """R-33: "ni ... hao". The sounds after it move along."""
    audio, edges = _tone_and_silence(200)
    closed, moved = close_breaks(audio, edges, "ni↓xa")
    assert len(audio) - len(closed) == 24 * 155
    assert moved.tolist()[:3] == [0, 2400, 4800]
    assert (edges - moved).tolist()[3:] == [24 * 155] * 3
    for sounds in ("ni↓,a", "ni, xa", "ni↓ a", "nixau"):   # a pause belongs there
        assert close_breaks(audio, edges, sounds)[0] is audio, sounds
    audio, edges = _tone_and_silence(60)
    assert close_breaks(audio, edges, "ni↓xa")[0] is audio, "too short to hear"


@pytest.mark.parametrize("voice", ["am_adam", "af_heart"])
def test_chinese_words_are_spoken_without_a_break(engine: Engine, voice: str):
    """"ni" and "hao" were 165 and 175 ms apart."""
    segment = next(engine.stream(
        [("Hello in Chinese is", "en"), ("你好", "zh"), (".", "zh")], voice))
    sounds = "".join(t.phoneme for t in segment.timings)
    at = sounds.index("ni↓xa")
    start, end = segment.timings[at].start, segment.timings[at + 4].start
    word = segment.audio[int(start * 24000):int(end * 24000)]
    frames = word[:len(word) // 120 * 120].reshape(-1, 120)
    quiet = np.sqrt((frames ** 2).mean(1)) \
        < 0.03 * np.percentile(np.abs(segment.audio), 99)
    longest = max(map(len, "".join(".#"[int(q)] for q in quiet).split(".")))
    assert longest * 5 <= 70
    assert segment.timings[-1].end <= segment.duration + 0.01


def test_only_english_voices_are_changed(engine: Engine, monkeypatch):
    """R-33: a Chinese voice speaks as Kokoro does."""
    seen = []
    monkeypatch.setattr("src.engine.close_breaks", lambda audio, edges, sounds:
                        seen.append(sounds) or (audio, edges))
    for voice in ("zm_yunxi", "zf_xiaoni", "ff_siwis", "jf_alpha"):
        list(engine.stream([("你好", "zh")], voice))
    assert not seen
    list(engine.stream([("你好", "zh")], "bf_emma"))
    assert len(seen) == 1


@pytest.mark.parametrize("voice", ["am_adam", "af_heart"])
def test_timings_match_the_sound(engine: Engine, voice: str):
    """The hiss of s and sh is heard while the timings say so (R-6)."""
    segment = next(engine.stream(
        "She sells sea shells, and he sees six ships passing the shore.",
        engine.first_voice(voice)))
    hop = segment.sample_rate // 200  # 5 ms
    padded = np.pad(segment.audio, (2 * hop, 4 * hop))
    count = len(segment.audio) // hop
    frames = np.stack([padded[i * hop:(i + 4) * hop] for i in range(count)])
    power = np.abs(np.fft.rfft(frames * np.hanning(4 * hop), axis=1)) ** 2
    split = round(4500 / (segment.sample_rate / (4 * hop)))
    hiss = np.log10(power[:, split:].sum(1) + 1e-6) \
        - np.log10(power[:, 1:split].sum(1) + 1e-6)
    said = np.zeros(count)
    for t in segment.timings:
        if t.phoneme in "sʃ":
            said[round(t.start * 200):round(t.end * 200)] = 1
    hiss, said = hiss - hiss.mean(), said - said.mean()
    late = max(range(-20, 21), key=lambda d: float(np.dot(
        hiss[max(0, -d):count - max(0, d)],
        said[max(0, d):count - max(0, -d)])) / (count - abs(d))) * 5
    assert abs(late) <= 25, f"timings are {late} ms late"


def test_mouth_is_closed_once_the_voice_is_silent(engine: Engine):
    """af_nova holds the last phoneme for half a second after the sound."""
    segment = next(engine.stream("Hello, how are you today?",
                                 engine.first_voice("af_nova")))
    step = segment.sample_rate // 100
    loud = [i for i in range(0, len(segment.audio), step)
            if abs(segment.audio[i:i + step]).max() > 0.02]
    silent_from = (loud[-1] + step) / segment.sample_rate
    assert segment.duration - silent_from > 0.3
    for key in ("visemes", "oculus"):
        spans = segment_header("u", 0, segment)[key]
        mouth = [s for s in spans if s["v"] != "sil"]
        assert mouth[-1]["t1"] < silent_from + 0.06


def test_pcm16_payload_matches_audio_length(engine: Engine):
    segment = next(engine.stream("Hi.", engine.first_voice("am_adam")))
    pcm = segment.pcm16()
    assert len(pcm) == 2 * len(segment.audio)


def test_non_finite_audio_fails_loudly(engine: Engine, monkeypatch):
    """Regression: NaN audio (fp16 export bug) must raise, not stream silence."""
    import numpy as np

    def poisoned_batch(*args, **kwargs):
        audio = np.zeros(4800, dtype=np.float32)
        audio[10] = np.nan
        return audio, None

    monkeypatch.setattr(engine.kokoro, "_create_batch", poisoned_batch)
    with pytest.raises(RuntimeError, match="non-finite"):
        list(engine.stream("Hello there.", engine.first_voice("am_adam")))
