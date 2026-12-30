"""Face movement from the voice (R-7): brows, eyes, cheeks, nose and head.

callable-lipsync ("tiny", on the processor) listens to the speech Kokoro made
and moves the face. It never moves the mouth: the lips follow Kokoro's own
timings (R-6). The work runs in a thread of its own after the audio went out,
so the first sound never waits for it; the client blends the movement in when
it arrives.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from typing import Callable, Optional

import numpy as np

log = logging.getLogger("backend.face")

FPS = 25
RATE = 16000                 # what the model listens to
AHEAD_S = 0.64               # speech it hears before a frame is due
EXPRESSIVENESS = 3.0         # 1 to 3
PIECE = RATE                 # samples per step: a long sentence arrives bit by bit
SHAPES = ("brow", "eye", "noseSneer", "cheekSquint")   # never the mouth

# The head turns with a Gaussian of 0.12 s ("Smooth"): the raw one jitters.
HEAD_SIGMA = 0.12 * FPS      # frames
HEAD_REACH = 8               # frames to each side
# Where the model's head rests on average (radians); the avatar looks straight.
HEAD_REST = np.radians([-0.61, 1.08, -0.62])

# The model's blinks peak at 0.7 to 0.8, which leaves the eyes a little open.
# Up to the first number nothing changes, from the second they are shut.
LID_KEEP, LID_SHUT = 0.3, 0.65


def close_blinks(lid: np.ndarray) -> np.ndarray:
    return np.interp(lid, [0.0, LID_KEEP, LID_SHUT], [0.0, LID_KEEP, 1.0])


def to_model_rate(audio: np.ndarray, rate: int) -> np.ndarray:
    audio = np.asarray(audio, np.float32).reshape(-1)
    if rate == RATE or not len(audio):
        return audio
    # A windowed-sinc low-pass read at the new sample times.
    ratio = min(1.0, RATE / rate)
    half = int(np.ceil(12 / ratio))
    step = np.gcd(int(rate), RATE)
    up, down = RATE // step, int(rate) // step
    count = int(round(len(audio) * RATE / rate))
    out = np.zeros(count, np.float32)
    padded = np.pad(audio, (half, half + down + 1))
    taps = np.arange(-half, half + 1)
    for phase in range(up):          # few phases: 24 kHz to 16 kHz has two
        at = np.arange(phase, count, up)
        if not len(at):
            break
        whole, part = divmod(phase * down, up)
        x = taps - part / up
        kernel = ratio * np.sinc(ratio * x) * (
            0.5 + 0.5 * np.cos(np.pi * np.clip(x / (half + 1), -1, 1)))
        first = whole + np.arange(len(at)) * down
        out[at] = np.lib.stride_tricks.sliding_window_view(
            padded, len(taps))[first] @ (kernel / kernel.sum())
    return out


class HeadSmoother:
    """Gaussian over a stream: a frame comes out once HEAD_REACH more are in."""

    def __init__(self) -> None:
        reach = np.arange(-HEAD_REACH, HEAD_REACH + 1)
        weights = np.exp(-0.5 * (reach / HEAD_SIGMA) ** 2)
        self._weights = weights / weights.sum()
        self._kept: Optional[np.ndarray] = None

    def __call__(self, head: np.ndarray, last: bool = False) -> np.ndarray:
        if self._kept is None:
            if not len(head):
                return np.zeros((0, 3))
            self._kept = np.repeat(head[:1], HEAD_REACH, axis=0)
        kept = np.concatenate([self._kept, head])
        if last:
            kept = np.concatenate([kept, np.repeat(kept[-1:], HEAD_REACH, 0)])
        ready = len(kept) - 2 * HEAD_REACH
        if ready <= 0:
            self._kept = kept
            return np.zeros((0, 3))
        self._kept = kept[ready:]
        return np.stack([self._weights @ kept[i:i + 2 * HEAD_REACH + 1]
                         for i in range(ready)])


class Face:
    """One worker for all utterances; each is one continuous run of the model."""

    def __init__(self, model=None, arkit=None) -> None:
        if model is None:
            from callable_lipsync import Arkit, LipSync
            started = time.perf_counter()
            model = LipSync("tiny", ahead=AHEAD_S,
                            expressiveness=EXPRESSIVENESS)
            arkit = Arkit("tiny")
            arkit(model(np.zeros(RATE, np.float32)))   # the first run is slow
            log.info("face model loaded in %.0f ms",
                     (time.perf_counter() - started) * 1000)
        self._model = model
        self._arkit = arkit
        self._columns = [i for i, name in enumerate(arkit.names)
                         if name.startswith(SHAPES)]
        self.names = [arkit.names[i] for i in self._columns]
        self._lids = [self.names.index(n)
                      for n in ("eyeBlinkLeft", "eyeBlinkRight")]
        self._wide = [self.names.index(n)
                      for n in ("eyeWideLeft", "eyeWideRight")]
        self._jobs: queue.Queue = queue.Queue()
        self._key = None             # the utterance the model is in
        self._thread = threading.Thread(target=self._work, name="face",
                                        daemon=True)
        self._thread.start()

    def feed(self, send_json: Callable[[dict], None], utterance_id: str,
             audio: np.ndarray, rate: int, first: bool,
             cancelled: Optional[Callable[[], bool]] = None) -> None:
        """The next segment of an utterance. Returns at once."""
        self._jobs.put((send_json, utterance_id, audio, rate, first, cancelled))

    def finish(self, send_json: Callable[[dict], None],
               utterance_id: str) -> None:
        """No more segments: the last second of movement can go out."""
        self._jobs.put((send_json, utterance_id, None, 0, False, None))

    def close(self) -> None:
        self._jobs.put(None)
        self._thread.join(timeout=5)

    def _work(self) -> None:
        while (job := self._jobs.get()) is not None:
            try:
                self._run(*job)
            except Exception:
                # The face rests until the next utterance; speech goes on.
                log.exception("face movement failed id=%s", job[1])
                self._key = None

    def _run(self, send_json, utterance_id, audio, rate, first,
             cancelled) -> None:
        # Equal ids can come from two clients; their senders differ.
        key = (send_json, utterance_id)
        if first:
            self._model.reset()      # without a seed: another movement each time
            self._smooth = HeadSmoother()
            self._waiting = np.zeros((0, len(self.names)))
            self._sent = 0
            self._took = 0.0
            self._heard = 0
            self._key = key
        elif key != self._key:
            return                   # another utterance took over
        if audio is None:
            started = time.perf_counter()
            self._emit(send_json, utterance_id, self._model.flush(), True)
            self._took += time.perf_counter() - started
            self._key = None
            log.info("face id=%s: %d frames for %.2fs speech in %.0f ms",
                     utterance_id, self._sent, self._heard / RATE,
                     self._took * 1000)
            return
        started = time.perf_counter()
        sound = to_model_rate(audio, rate)
        for at in range(0, len(sound), PIECE):
            if cancelled is not None and cancelled():
                self._key = None
                log.info("face id=%s cancelled after %d frames",
                         utterance_id, self._sent)
                return
            self._emit(send_json, utterance_id,
                       self._model(sound[at:at + PIECE]), False)
        self._heard += len(sound)
        self._took += time.perf_counter() - started

    def _emit(self, send_json, utterance_id, frames, last) -> None:
        if len(frames):
            shapes = self._arkit(frames)[:, self._columns].astype(np.float64)
            shapes[:, self._lids] = close_blinks(shapes[:, self._lids])
            shapes[:, self._wide] *= 1.0 - shapes[:, self._lids]
            self._waiting = np.concatenate([self._waiting, shapes])
        head = self._smooth(np.asarray(frames)[:, 106:109] - HEAD_REST, last)
        count = len(head)
        if not count:
            return
        ready, self._waiting = self._waiting[:count], self._waiting[count:]
        send_json({
            "type": "face", "id": utterance_id, "fps": FPS,
            # A frame stands for the middle of its 40 ms.
            "start": round((self._sent + 0.5) / FPS, 4),
            "names": self.names,
            "weights": np.round(ready, 3).tolist(),
            "head": np.round(head, 5).tolist(),
        })
        self._sent += count


def load() -> Optional[Face]:
    """None when it cannot run: the avatar then keeps its idle movement."""
    try:
        return Face()
    except Exception:
        log.exception("face model failed to load; the face stays idle "
                      "while speaking")
        return None
