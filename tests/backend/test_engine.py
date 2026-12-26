"""Engine integration tests: real Kokoro inference on tiny inputs.

Forced to the CPU execution provider so these stay within resource limits;
the user verifies GPU runs. Skipped automatically when the model files are
not present.
"""

from __future__ import annotations

import os

import pytest

os.environ["ONNX_PROVIDER"] = "CPUExecutionProvider"

from src.engine import Engine, Segment  # noqa: E402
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
