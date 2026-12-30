"""Synthesis language selection (B-12).

Pure mapping plus an Engine.stream probe with a stubbed kokoro object:
the phonemizer language must follow the voice id (kokoro voices carry
it in the first letter of the 2-letter prefix) unless a caller pins an
explicit lang. No model files needed, so these always run.
"""

from __future__ import annotations

from kokoro_onnx.tokenizer import Tokenizer

from src.engine import VOICE_LANGS, Engine, lang_for_voice


def test_lang_for_voice_covers_every_prefix_letter():
    table = {
        "af_heart": "en-us", "am_adam": "en-us",
        "bf_emma": "en-gb", "bm_george": "en-gb",
        "ef_dora": "es", "em_alex": "es",
        "ff_siwis": "fr-fr",
        "hf_alpha": "hi", "hm_omega": "hi",
        "if_sara": "it", "im_nicola": "it",
        "jf_alpha": "ja", "jm_kumo": "ja",
        "pf_dora": "pt-br", "pm_alex": "pt-br",
        "zf_xiaobei": "cmn", "zm_yunyang": "cmn",
        # bare single letters (older voices.bin naming) work too
        "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi", "i": "it",
        "j": "ja", "p": "pt-br", "z": "cmn",
    }
    for voice, want in table.items():
        assert lang_for_voice(voice) == want, voice


def test_lang_for_voice_defaults_unknown_to_en_us():
    assert lang_for_voice("nope") == "en-us"
    assert lang_for_voice("") == "en-us"


def test_every_language_is_known_to_the_phonemizer():
    """The mapping used "zh", which espeak rejects, so every Mandarin voice
    was silent. Ask the real phonemizer instead of trusting the table."""
    tokenizer = Tokenizer()
    for lang in VOICE_LANGS.values():
        assert tokenizer.phonemize("hello", lang), lang


def test_stream_derives_lang_from_voice_unless_pinned():
    """Engine.stream(lang=None) must pass the derived code to _prepare;
    an explicit lang still overrides the voice's own language."""
    seen: list[str] = []

    class DummyKokoro:
        has_timings = True

        class tokenizer:
            phonemize = staticmethod(lambda text, lang: text)

        def _prepare(self, text, voice, speed, lang, *args):
            seen.append(lang)
            return (None, "", [])  # no batches: stream yields nothing

    engine = Engine.__new__(Engine)  # skip the model load: _prepare is stubbed
    engine.kokoro = DummyKokoro()
    assert list(engine.stream("こんにちは。", "jf_alpha")) == []
    assert seen == ["ja"]
    assert list(engine.stream("Hi.", "jf_alpha", lang="en-us")) == []
    assert seen == ["ja", "en-us"]
