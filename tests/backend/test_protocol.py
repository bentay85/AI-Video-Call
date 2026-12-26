"""Wire-format unit tests that do not need the model."""

import json

import numpy as np

from src.engine import Segment
from src.server import segment_header, voices_message


def make_segment() -> Segment:
    audio = np.full(4800, 0.1, dtype=np.float32)  # 0.2 s of sound
    timings = [
        type("T", (), {"phoneme": "h", "start": 0.02, "end": 0.06})(),
        type("T", (), {"phoneme": "ə", "start": 0.06, "end": 0.12})(),
        type("T", (), {"phoneme": "l", "start": 0.12, "end": 0.18})(),
    ]
    return Segment(audio=audio, sample_rate=24000, timings=timings)


def test_segment_header_shape():
    header = segment_header("u1", 3, make_segment())
    assert header["type"] == "segment"
    assert header["id"] == "u1"
    assert header["segment"] == 3
    assert header["sample_rate"] == 24000
    assert abs(header["duration"] - 0.2) < 1e-6
    assert header["visemes"] == [
        {"v": "aa", "t0": 0.02, "t1": 0.12},
        {"v": "ee", "t0": 0.12, "t1": 0.18},
    ]
    assert header["oculus"] == [
        {"v": "aa", "t0": 0.02, "t1": 0.12},
        {"v": "RR", "t0": 0.12, "t1": 0.18},
    ]
    assert json.dumps(header)  # wire-serializable


def test_pcm16_is_little_endian_int16():
    segment = Segment(audio=np.array([0.0, 1.0, -1.0], dtype=np.float32),
                      sample_rate=24000, timings=[])
    assert segment.pcm16() == np.array([0, 32767, -32767], dtype="<i2").tobytes()


def test_voices_message_sorted_and_serializable():
    msg = voices_message(["am_adam", "af_heart", "bf_emma"])
    assert msg["type"] == "voices"
    assert msg["list"] == ["af_heart", "am_adam", "bf_emma"]
    assert json.dumps(msg)
