"""Speech-to-text (R-22) with the real Cohere model and runtime: Kokoro
speaks, Cohere writes it down. Failure paths need no model."""
from __future__ import annotations

import functools
import logging
import threading
from types import SimpleNamespace

import numpy as np
import pytest

from src import _load_stt
from src.engine import Engine
from src.languages import Reader
from src.paths import (DEFAULT_MODEL_PATH, DEFAULT_STT_MODEL_PATH,
                       DEFAULT_VOICES_PATH)
from src.stt import SpeechToText, SttError, _native_log
from src.wake import called, goodbye

installed = DEFAULT_STT_MODEL_PATH.is_file()
needs_model = pytest.mark.skipif(not installed,
                                 reason="speech-to-text is not installed")


@functools.lru_cache(maxsize=1)
def engine():
    return Engine(DEFAULT_MODEL_PATH, DEFAULT_VOICES_PATH)


def spoken(text, voice):
    pcm = np.concatenate([s.audio for s in engine().stream(text, voice)])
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
def test_names_are_written_so_that_they_wake(stt):
    """R-35: it decides on the spelling; two voices, and no false alarm."""
    for name in ("Jane", "John", "Ada", "Max Power"):
        for voice in ("af_heart", "bm_daniel"):
            said = stt.transcribe(spoken(f"{name}, are you there?", voice))
            assert called(said, name), (name, voice, said)
            said = stt.transcribe(spoken(f"Goodbye, {name}.", voice))
            assert goodbye(said, name), (name, voice, said)
    said = stt.transcribe(spoken("Did you see the game last night?", "bm_daniel"))
    assert not any(called(said, n) for n in ("Jane", "John", "Ada"))


@needs_model
def test_runs_on_the_gpu_and_writes_punctuated_text(stt, question):
    assert stt.device == "gpu" and not stt.fell_back
    assert stt.transcribe(question) == "What is the capital city of France?"


@needs_model
def test_no_words_give_an_empty_transcript(stt):
    noise = np.random.default_rng(0).normal(0, 0.03, 32000)
    assert stt.transcribe(noise) == ""
    assert stt.transcribe(np.zeros(32000, np.float32)) == ""
    assert stt.transcribe(np.zeros(300, np.float32)) == ""   # under 20 ms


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
    """R-32: another device without a new object: the conversation holds
    this one."""
    monkeypatch.delenv("STT_DEVICE", raising=False)
    recognizer = SpeechToText()
    loads = []
    opened = recognizer._open
    monkeypatch.setattr(recognizer, "_open",
                        lambda wanted: loads.append(wanted) or opened(wanted))
    recognizer.configure(device="gpu")
    assert loads == []      # it is there already
    recognizer.configure(device="cpu")
    assert (loads, recognizer.device) == (["cpu"], "cpu")
    assert recognizer.transcribe(question).endswith("France?")
    recognizer.close()
    recognizer.configure(device="gpu")
    with pytest.raises(SttError, match="closed"):
        recognizer.transcribe(question)


@needs_model
def test_falling_back_to_the_cpu_is_known(monkeypatch, caplog):
    """R-24: the Setup page warns about it."""
    def broken():
        raise RuntimeError("no graphics card today")

    monkeypatch.delenv("STT_DEVICE", raising=False)
    create = SpeechToText._create
    monkeypatch.setattr(
        SpeechToText, "_create", lambda self, device: create(self, device)
        if device == "cpu" else broken())
    recognizer = SpeechToText()
    assert (recognizer.device, recognizer.fell_back) == ("cpu", True)
    assert "no graphics card today" in caplog.text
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

    def gone():
        raise SttError("speech-to-text runtime does not load: no DLL")

    with monkeypatch.context() as patch:
        patch.setattr("src.stt._runtime", gone)
        with pytest.raises(SttError, match="runtime does not load"):
            SpeechToText(model_path=model)

    def fail(*a, **kw):
        raise SttError("no GPU today")

    monkeypatch.setattr("src.stt.SpeechToText", fail)
    with caplog.at_level(logging.ERROR):
        assert _load_stt(logging.getLogger("backend"), {}) is None
    assert "no GPU today" in caplog.text


def test_a_reply_that_got_stuck_keeps_what_it_wrote(caplog):
    class Stuck(Exception):
        partial_result = SimpleNamespace(text=" so far ")

    def run(*args, **kwargs):
        raise Stuck("too long")

    recognizer = SpeechToText.__new__(SpeechToText)
    recognizer._lib = SimpleNamespace(OutputTruncated=Stuck)
    audio = np.zeros(16000, np.float32)
    assert recognizer._recognize(SimpleNamespace(run=run), audio) == "so far"
    assert "too long" in caplog.text


def test_only_warnings_of_the_library_reach_the_log(caplog):
    with caplog.at_level(logging.DEBUG):
        for level, text in ((1, "loading"), (2, "odd"), (3, "bad"), (4, "x")):
            _native_log(level, text + "\n")
    assert [r.getMessage() for r in caplog.records] == \
        ["transcribe.cpp: odd", "transcribe.cpp: bad"]


@needs_model
def test_a_chinese_word_marked_as_japanese_sounds_chinese(stt):
    """R-33: 你好 was spoken as "jikō"."""
    reply = "[ja]中国語では「hello」は<ja>你好</ja>です。"
    parts = Reader(heard="What is hello in Chinese?").divide(reply)
    said = stt.transcribe(spoken(parts, "jf_alpha")).lower()
    assert any(word in said for word in ("ニーハ", "ニイハ", "nihao", "ni hao", "你好")), said
