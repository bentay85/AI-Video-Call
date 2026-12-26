"""Speech-to-text (R-22) with the real Nemotron model and runtime: Kokoro
speaks, Nemotron writes it down. Failure paths need no model."""
from __future__ import annotations

import logging
import threading

import numpy as np
import pytest

from src import _load_stt
from src.engine import Engine
from src.paths import (DEFAULT_MODEL_PATH, DEFAULT_STT_MODEL_PATH,
                               DEFAULT_STT_RUNTIME, DEFAULT_VOICES_PATH)
from src.stt import SpeechToText, SttError

installed = (DEFAULT_STT_MODEL_PATH.is_file()
             and (DEFAULT_STT_RUNTIME / "build.txt").is_file())
needs_model = pytest.mark.skipif(not installed,
                                 reason="speech-to-text is not installed")


def spoken(text, voice):
    engine = Engine(DEFAULT_MODEL_PATH, DEFAULT_VOICES_PATH)
    pcm = np.concatenate([s.audio for s in engine.stream(text, voice)])
    n = int(len(pcm) * 16000 / 24000)
    return np.interp(np.arange(n) * 1.5, np.arange(len(pcm)),
                     pcm).astype(np.float32)


@pytest.fixture(scope="module")
def stt():
    recognizer = SpeechToText()
    yield recognizer
    recognizer.close()


@pytest.fixture(scope="module")
def question():
    return spoken("What is the capital city of France?", "af_heart")


@needs_model
def test_runs_on_the_gpu_and_writes_punctuated_text(stt, question):
    assert stt.device == "gpu" and not stt.fell_back
    assert stt.transcribe(question) == "What is the capital city of France?"


@needs_model
def test_no_words_give_an_empty_transcript(stt):
    noise = np.random.default_rng(0).normal(0, 0.03, 32000)
    assert stt.transcribe(noise) == ""
    assert stt.transcribe(np.zeros(1600, np.float32)) == ""


@needs_model
def test_calls_from_several_threads_do_not_mix(stt, question):
    heard = []
    threads = [threading.Thread(
        target=lambda: heard.append(stt.transcribe(question)))
        for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(30)
    assert heard == ["What is the capital city of France?"] * 4


@needs_model
def test_cpu_can_be_forced_and_close_is_final(monkeypatch, question):
    monkeypatch.setenv("STT_DEVICE", "cpu")
    recognizer = SpeechToText()
    assert recognizer.device == "cpu" and not recognizer.fell_back
    assert "France" in recognizer.transcribe(question)
    recognizer.close()
    recognizer.close()
    with pytest.raises(SttError, match="closed"):
        recognizer.transcribe(question)


@needs_model
def test_settings_change_a_loaded_model(monkeypatch, question):
    """R-32: another device and no punctuation, without a new object: the
    conversation holds this one."""
    monkeypatch.delenv("STT_DEVICE", raising=False)
    recognizer = SpeechToText()
    loads = []
    opened = recognizer._open
    monkeypatch.setattr(recognizer, "_open",
                        lambda wanted: loads.append(wanted) or opened(wanted))
    recognizer.configure(device="gpu", punctuation=False)
    assert loads == []      # nothing to load for that
    assert recognizer.transcribe(question) == \
        "what is the capital city of france"
    recognizer.configure(device="cpu")
    assert (loads, recognizer.device) == (["cpu"], "cpu")
    assert recognizer.transcribe(question).endswith("France?")
    recognizer.close()
    recognizer.configure(device="gpu")
    with pytest.raises(SttError, match="closed"):
        recognizer.transcribe(question)


@needs_model
def test_falling_back_to_the_cpu_is_known(monkeypatch):
    """R-24: the Setup page warns about it."""
    monkeypatch.delenv("STT_DEVICE", raising=False)
    create = SpeechToText._create
    monkeypatch.setattr(
        SpeechToText, "_create", lambda self, gpu: create(self, gpu)
        if gpu < 0 else (None, "no graphics card today"))
    recognizer = SpeechToText()
    assert (recognizer.device, recognizer.fell_back) == ("cpu", True)
    recognizer.close()


@needs_model
def test_broken_model_file_raises_with_the_reason(tmp_path):
    broken = tmp_path / "broken.gguf"
    broken.write_bytes(b"not a model")
    with pytest.raises(SttError, match="failed to load: .+"):
        SpeechToText(model_path=broken)


def test_missing_files_leave_the_backend_running(monkeypatch, tmp_path,
                                                 caplog):
    with pytest.raises(SttError, match="model is missing"):
        SpeechToText(model_path=tmp_path / "none.gguf")
    model = tmp_path / "some.gguf"
    model.write_bytes(b"")
    with pytest.raises(SttError, match="runtime is missing"):
        SpeechToText(model_path=model, runtime=tmp_path)

    def fail(*a, **kw):
        raise SttError("no GPU today")

    monkeypatch.setattr("src.stt.SpeechToText", fail)
    with caplog.at_level(logging.ERROR):
        assert _load_stt(logging.getLogger("backend"), {}) is None
    assert "no GPU today" in caplog.text
