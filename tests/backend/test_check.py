"""Tests for trying out new versions (R-38, src/check.py). With the real models:
test_voice_live.py."""
from types import SimpleNamespace

import numpy as np
import pytest

from src import check

ENGINE = SimpleNamespace(stream=lambda text, voice: [
    SimpleNamespace(audio=np.zeros(24000, np.float32))])


def hears(text):
    def transcribe(audio, language):
        assert len(audio) == 16000 and audio.dtype == np.float32
        return text
    return SimpleNamespace(transcribe=transcribe)


def test_speech_has_to_be_understood():
    assert check.speech(ENGINE, hears("The quick brown fox jumped over the "
                                      "lazy dog"), object()) == ""
    assert "understood" in check.speech(ENGINE, hears("mumble"), object())
    assert "Silero" in check.speech(ENGINE, hears(""), None)
    assert "speech-to-text" in check.speech(ENGINE, None, object())

    def broken(*a):
        raise RuntimeError("no kernel")
    assert check.speech(SimpleNamespace(stream=broken), hears(""),
                        object()) == "no kernel"


@pytest.mark.parametrize("reply, problem", [
    ("It is red.", ""), ("Blue", "it does not see what is in a picture"),
    (None, "it does not see what is in a picture"),
    (ConnectionError("gone"), "gone")])
def test_the_language_model_has_to_see(monkeypatch, reply, problem):
    def ask(url, text, **kw):
        assert kw["image"][0, 0].tolist() == [220, 0, 0]
        if isinstance(reply, Exception):
            raise reply
        return reply
    monkeypatch.setattr(check.llm_module, "ask", ask)
    assert check.language_model("http://x") == problem
