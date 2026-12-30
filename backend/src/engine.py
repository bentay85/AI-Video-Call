"""Kokoro ONNX engine wrapper: loads the model and streams timed segments.

Each streamed segment carries its audio plus per-phoneme timings expressed
relative to the start of that segment's audio, so the client only needs to
line segments up in play order.

Depends on kokoro-onnx 0.6.x internals (_prepare/_create_batch) exactly as
its own public create_stream() does; tests/backend/test_engine.py pins the shape of
what we use so an upgrade that breaks it fails loudly.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np
import onnxruntime as rt
from kokoro_onnx import Kokoro
from kokoro_onnx.config import SAMPLE_RATE
from kokoro_onnx.sliding import Timing

from . import g2p
from .languages import SOUNDS
from .cuda import use_packages

log = logging.getLogger("backend.engine")

# Default voice: am_adam, a clear warm male voice matching the male avatar.
# (am_michael sounds very deep and is one of the voices that trigger the
# fp16 export's NaN bug most often.)
DEFAULT_VOICE = "am_adam"

SENTENCE_PAUSE = 0.25
CLAUSE_PAUSE = 0.1

# Kokoro voice ids carry their language in the FIRST letter of the
# 2-letter prefix (af_heart, bf_emma, jf_alpha, zf_xiaobei, ...; the
# second letter is the gender, and voices-v0.x bare single letters use
# the same alphabet). Synthesizing with en-us G2P for a non-English
# voice yields wrong phonemes (B-12), so callers that do
# not pin a lang get it from the voice at synth time - a mid-session
# voice switch (R-16 picker) then stays consistent.
VOICE_LANGS = {
    "a": "en-us", "b": "en-gb", "e": "es", "f": "fr-fr", "h": "hi",
    "i": "it", "j": "ja", "p": "pt-br",
    "z": "cmn",  # espeak has no "zh": that code raised on every sentence
}


def lang_for_voice(voice: str) -> str:
    """espeak language code for a kokoro voice id (unknown -> en-us)."""
    return VOICE_LANGS.get(str(voice)[:1], "en-us")


def lang_in(code: str, voice: str) -> str:
    """How a voice reads the language `code` (R-33): an English one with its
    own accent."""
    own = lang_for_voice(voice)
    return own if code == "en" and own.startswith("en") else SOUNDS[code]


# Where espeak changes the language by itself it says so in the sounds
_ESPEAK_FLAG = re.compile(
    r"\((?:en|cmn|" + "|".join(map(re.escape, SOUNDS.values())) + r")\)")
_LOOSE_MARK = re.compile(r"\s+([,.;:!?…])")


@dataclass(frozen=True)
class Segment:
    audio: np.ndarray  # float32 mono at SAMPLE_RATE
    sample_rate: int
    timings: list[Timing]  # relative to this segment's audio start

    @property
    def duration(self) -> float:
        return len(self.audio) / self.sample_rate

    def pcm16(self) -> bytes:
        """Encode as little-endian PCM16 for the wire."""
        clipped = np.clip(self.audio, -1.0, 1.0)
        return (clipped * 32767.0).astype("<i2").tobytes()


# Kokoro's sound comes this much before the durations it reports. Its own
# package moves the timings forward too (by 3 frames of 25 ms, "is -3 an
# appropriate offset?"); kokoro-onnx does not. Measured against the audio: 42
# to 70 ms over two voices at speeds 0.8 to 1.25, about 55 ms at speed 1.
TIMING_LATE_S = 0.055


def edges_on_sound(edges: np.ndarray, sample_rate: int) -> np.ndarray:
    """Phoneme edges (samples) moved to where the sound is heard (R-6).

    Edges at the very end stay: the trimmed silence cut them off there, so
    how far they reached beyond it is unknown.
    """
    late = round(TIMING_LATE_S * sample_rate)
    return np.where(edges >= edges[-1], edges, np.maximum(edges - late, 0))


def open_session(path: Path, model: str, effect: str,
                 options: rt.SessionOptions | None = None,
                 ) -> tuple[rt.InferenceSession, str, bool]:
    """Load an ONNX model on the best provider this install can actually use
    -> (session, "gpu" or "cpu", on the CPU without being asked to).
    `model` and `effect` (what the CPU means for the user) are for the log.

    R-3: CUDA/cuDNN out of the venv when they work, CPU otherwise. An
    EP that throws during session init aborts the whole InferenceSession
    creation, so a failing EP must not drag the healthy ones down with
    it: on failure we drop the front provider and retry with the rest
    (ONNX_PROVIDER=TensorrtExecutionProvider then still lands on CUDA,
    not CPU, see tests/backend/test_providers.py).
    ONNX_PROVIDER env var forces one provider.
    """
    providers = Engine._resolve_providers()
    log.info("%s: requesting providers: %s", model, providers)
    if providers != ["CPUExecutionProvider"]:
        use_packages()
    attempts = [providers[i:] for i in range(len(providers))]
    if attempts[-1] != ["CPUExecutionProvider"]:
        attempts.append(["CPUExecutionProvider"])  # always end on the safe path
    more = {} if options is None else {"sess_options": options}
    session = None
    for index, attempt in enumerate(attempts):
        try:
            session = rt.InferenceSession(str(path), providers=attempt, **more)
            if index:
                log.info("session created after fallback: %s", attempt)
            break
        except Exception as exc:
            if index == len(attempts) - 1:
                log.exception("session creation failed with every provider set")
                raise
            log.warning(
                "session creation with %s failed (%s); retrying without %s",
                attempt, exc, attempt[0],
            )
    active = session.get_providers()
    device = "cpu" if active == ["CPUExecutionProvider"] else "gpu"
    fell_back = device == "cpu" \
        and os.getenv("ONNX_PROVIDER") != "CPUExecutionProvider"
    log.info("%s: session providers: %s", model, active)
    # onnxruntime drops to the CPU without an exception when its build or
    # the CUDA/cuDNN packages are missing.
    if fell_back:
        log.warning("%s runs on the CPU, not the GPU (this "
                    "onnxruntime offers %s): %s. Check the "
                    "graphics driver and `uv sync --project backend`",
                    model, rt.get_available_providers(), effect)
    return session, device, fell_back


# Kokoro makes a pause of a tone mark now and then: "ni ... hao" (R-33)
_TONES = "↓↗↘→"
BREAK_S = 0.07        # a silence longer than this inside a word is one ...
BREAK_LEFT_S = 0.045  # ... of which this much stays
_FRAME = 120          # samples, 5 ms


def close_breaks(audio: np.ndarray, edges: np.ndarray, phonemes: str,
                 ) -> tuple[np.ndarray, np.ndarray]:
    """Shorten the silences at tone marks inside Chinese words. The marks stay
    in what Kokoro reads: without them the tones went, too. `edges` (see
    edges_on_sound) move along. Pauses at punctuation and between words stay."""
    count = len(audio) // _FRAME
    if not count or not any(tone in phonemes for tone in _TONES):
        return audio, edges
    frames = audio[:count * _FRAME].reshape(count, _FRAME)
    quiet = np.sqrt((frames ** 2).mean(axis=1)) \
        < 0.03 * np.percentile(np.abs(audio), 99)
    # where a silence begins and where it ends, in turn
    turns = np.flatnonzero(np.diff(np.concatenate(([0], quiet, [0])))) * _FRAME
    keep, fade = round(BREAK_LEFT_S * SAMPLE_RATE / 2), 48
    for start, end in reversed(turns.reshape(-1, 2)):
        if end - start <= BREAK_S * SAMPLE_RATE:
            continue
        first = max(int(np.searchsorted(edges, start, "right")) - 2, 0)
        last = int(np.searchsorted(edges, end, "left"))
        inside = phonemes[first:last + 1]
        if not re.search(rf"[{_TONES}]\w", inside) \
                or re.search(rf"[^\w\s{_TONES}]", inside):
            continue
        a, b = start + keep, end - keep
        rise = np.linspace(0, 1, fade, dtype=audio.dtype)
        audio = np.concatenate((
            audio[:a - fade],
            audio[a - fade:a] * (1 - rise) + audio[b - fade:b] * rise,
            audio[b:]))
        edges = np.where(edges <= a, edges, np.maximum(edges - (b - a), a))
        log.debug("a break of %d ms in a Chinese word closed",
                  (end - start) * 1000 // SAMPLE_RATE)
    return audio, edges


class Engine:
    def __init__(self, model_path: Path, voices_path: Path) -> None:
        self.model_path = model_path
        self.voices_path = voices_path
        self.kokoro = self._load()
        self.sample_rate = SAMPLE_RATE
        log.info(
            "model loaded: has_timings=%s, voices=%d",
            self.kokoro.has_timings,
            len(self.kokoro.get_voices()),
        )

    def _load(self) -> Kokoro:
        """We build the session ourselves instead of letting kokoro-onnx
        request every provider."""
        session, self.device, self.fell_back = open_session(
            self.model_path, "Kokoro", "replies start later")
        session._model_path = str(self.model_path)
        return Kokoro.from_session(session, str(self.voices_path))

    @staticmethod
    def _resolve_providers() -> list[str]:
        """Pick providers this onnxruntime build can load, CUDA-first.

        Order: CUDA -> CPU, filtered to what the onnxruntime build exposes.
        ONNX_PROVIDER forces a single provider when set (used by the CPU
        test runs and to pin a specific EP).

        TensorRT is deliberately NOT in the default order: the Kokoro ONNX
        export runs its vocoder STFT through sequence ops (SplitToSequence,
        SequenceAt, SequenceInsert) whose outputs TensorRT cannot represent
        at all ("Unsupported ONNX data type" + SequenceAt/SequenceInsert
        import assertions), and the failed TRT subgraph build throws during
        session init - which used to take CUDA down with it and leave the
        backend silently on CPU. ONNX_PROVIDER=TensorrtExecutionProvider
        still opts it in for experiments; the staged retry in open_session keeps
        CUDA reachable in that case.
        """
        available = rt.get_available_providers()
        forced = os.getenv("ONNX_PROVIDER")
        if forced:
            if forced not in available:
                log.warning(
                    "ONNX_PROVIDER=%s is not available in this onnxruntime build "
                    "(available: %s); using CPU", forced, available,
                )
                return ["CPUExecutionProvider"]
            # Pin the forced EP first, but keep CUDA/CPU behind it so a
            # forced EP that cannot load still degrades to the best
            # remaining one (via open_session's staged retry) instead of CPU.
            # Forcing CPU stays strict: it is how the CPU-only test runs
            # pin the provider.
            if forced == "CPUExecutionProvider":
                return [forced]
            order = [forced, "CUDAExecutionProvider", "CPUExecutionProvider"]
            return [p for p in dict.fromkeys(order) if p in available]
        order = ("CUDAExecutionProvider", "CPUExecutionProvider")
        chosen = [p for p in order if p in available]
        return chosen or ["CPUExecutionProvider"]

    def stream(
        self,
        text: str | list[tuple[str, str]],
        voice: str,
        speed: float = 1.0,
        lang: str | None = None,
    ) -> Iterator[Segment]:
        """Yield each synthesized batch as soon as it is ready (R-4).

        Mirrors kokoro_onnx.Kokoro.create_stream, but keeps the per-batch
        token edges so phoneme timings survive streaming (R-5).

        `text` may be the parts of a sentence, each with its language (R-33,
        languages.Reader): they are spoken in one go, by the one voice.
        `lang` (an espeak code, e.g. "en-us") pins the phonemizer; when
        omitted it is derived from the voice id at synth time
        (`lang_for_voice`, B-12) so a mid-session voice
        switch never synthesizes with a stale language.
        """
        if lang is None:
            lang = lang_for_voice(voice)
        if not self.kokoro.has_timings:
            log.warning(
                "model exposes no duration output; segments will have no "
                "phoneme timings (export one with kokoro-onnx scripts/export.py)"
            )
        start_t = time.time()
        kokoro = self.kokoro
        parts = [(text, lang)] if isinstance(text, str) else \
            [(words, lang_in(code, voice)) for words, code in text]
        sounds = " ".join(self._sounds(*part) for part in parts)
        voice_style, phonemes, batches = kokoro._prepare(
            _LOOSE_MARK.sub(r"\1", sounds),
            voice, speed, lang, True, SENTENCE_PAUSE, CLAUSE_PAUSE
        )
        log.info(
            "utterance: %d chars, %d phonemes, %d batches (voice=%s lang=%s)",
            sum(len(words) for words, _ in parts), len(phonemes), len(batches),
            voice, "+".join(dict.fromkeys(lang for _, lang in parts)),
        )
        total_audio = 0.0
        for index, (batch_phonemes, pause) in enumerate(batches):
            audio, edges = kokoro._create_batch(
                batch_phonemes, voice_style, speed, True, pause
            )
            self._check_audio(index, len(batches), audio)
            timings_list: list[Timing] = []
            if edges is not None:
                from kokoro_onnx.sliding import timings as make_timings

                known = kokoro.tokenizer.known(batch_phonemes)
                edges = edges_on_sound(edges, SAMPLE_RATE)
                if lang_for_voice(voice).startswith("en"):
                    audio, edges = close_breaks(audio, edges, known)
                timings_list = make_timings(known, edges, SAMPLE_RATE)
            total_audio += len(audio) / SAMPLE_RATE
            log.debug(
                "segment %d/%d: %.2fs audio, %d phoneme timings, peak=%.3f "
                "(synth: %.2fs)",
                index + 1, len(batches), len(audio) / SAMPLE_RATE,
                len(timings_list),
                float(np.max(np.abs(audio))) if audio.size else 0.0,
                time.time() - start_t,
            )
            yield Segment(audio=audio, sample_rate=SAMPLE_RATE, timings=timings_list)
        log.info(
            "utterance done: %.2fs audio, %.2fs wall time",
            total_audio, time.time() - start_t,
        )

    def _sounds(self, words: str, lang: str) -> str:
        if lang in g2p.LANGS:   # espeak does not read those well (R-33)
            return g2p.sounds(words, lang, self._english)
        return _ESPEAK_FLAG.sub(
            "", self.kokoro.tokenizer.phonemize(words, lang))

    def _english(self, words: str) -> str:
        return self.kokoro.tokenizer.phonemize(words, "en-us")

    @staticmethod
    def _check_audio(index: int, total: int, audio: np.ndarray) -> None:
        """Fail loudly on NaN/inf audio instead of streaming silence.

        The fp16 Kokoro export has a known 0/0 in the vocoder's atan phase
        that poisons the whole batch; librosa-based trimming then discards
        the entire batch, which used to reach the client as 0-byte segments.
        """
        if audio.size and not np.isfinite(audio).all():
            bad = int(np.count_nonzero(~np.isfinite(audio)))
            log.error(
                "segment %d/%d: %d/%d non-finite audio samples "
                "(model precision bug?)", index + 1, total, bad, audio.size,
            )
            raise RuntimeError(
                f"model produced {bad} non-finite audio samples in segment "
                f"{index + 1}/{total}; try the fp32 model (TTS_MODEL env var)"
            )

    def first_voice(self, preferred: str) -> str:
        voices = self.kokoro.get_voices()
        if preferred in voices:
            return preferred
        log.warning("voice %r unavailable, using %r", preferred, voices[0])
        return voices[0]
