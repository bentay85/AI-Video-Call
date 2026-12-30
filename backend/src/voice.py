"""Voice conversation pipeline (R-12): microphone -> Silero VAD ->
Cohere speech-to-text -> Qwen4 (llama-server) -> Kokoro fragments streamed to the game client.

Three background threads per session (mirrors the reference app's
voice_loop.py, adapted to this split: the backend owns mic/VAD/LLM/TTS,
the Godot client owns playback):

  * VAD thread   - drains the microphone queue, gates utterances, fires
                   barge-in when the user speaks while the assistant is
                   thinking or speaking.
  * pipeline     - transcribes the utterance, streams the LLM reply, splits
                   it into speakable fragments as tokens arrive, queues them
                   for synthesis.
  * synth        - synthesizes queued fragments (Kokoro) and pushes audio
                   + viseme frames to the client while the LLM still runs.

Protocol (server -> client), on top of the existing segment/binary/end
frames which carry voice turns under id "voice-<turn>":

    {"type":"voice_state","state":"idle|listening|thinking|speaking"}
    {"type":"mic_state","on":true|false,"hears":true|false}  (microphone
        open / closed; open, but no sound comes from it yet)
    {"type":"voice_level","level":0..1}          (throttled)
    {"type":"voice_user_pending"}   (a mic turn just started; its transcript
        follows as soon as speech-to-text is done, before the reply)
    {"type":"voice_user","turn":N,"text":"..."} (heard transcript)
    {"type":"voice_reply_part","turn":N,"text":"..."} (one reply sentence,
        streamed live as the LLM produces it - before its audio is done)
    {"type":"voice_reply","turn":N,"text":"..."} (assistant reply, full)
    {"type":"voice_sources","turn":N,"sources":[{"title","url"}]}  (pages
        behind that reply, after a web search, R-42)
    {"type":"voice_interrupted","turn":N}
    {"type":"cancel","id":"voice-N"}    (drop that turn's audio now)
    {"type":"voice_error","message":"..."}
    {"type":"voice_warning","message":"..."}  (non-fatal problem noticed
        while running, e.g. a capture failed)
    {"type":"voice_attached","image":[w,h]}   (the image the user dropped is
        queued for the next turn, overriding the automatic capture, R-18)
    {"type":"voice_image_used"}               (its turn is being answered;
        until then an interrupted or failed turn gives the image back)
    {"type":"voice_captured","turn":N,"source":"attached|desktop|webcam",
        "image":[w,h]}                        (the picture this turn used)

The microphone is optional (R-18): the pipeline + synth threads run for the
whole lifetime of a connection, so typed turns are model turns even with the
mic closed. `start(mic=True)` / `start_mic()` / `stop_mic()` only gate the
VAD side; when the mic is closed the session's resting state is "idle"
instead of "listening".

While the user speaks, capture.py grabs the configured desktop region or
webcam frame every second and the LLM reads it ahead; the latest one counts for
the turn (_prepare_loop). A typed turn gets a webcam frame, never the desktop. A dropped image
(`attach_image`) wins over the automatic capture for exactly one turn.

Client -> server: voice_start / voice_stop / voice_cancel / voice_text /
voice_played / voice_attach / vision (handled in server.py). `voice_cancel`
(B-9) drops the queued/thinking/speaking turn now - the Stop
button and the end of a call send it, so a superseded turn can never still
produce speech.
"""
from __future__ import annotations

import datetime
import itertools
import json
import logging
import queue
import threading
import time
from typing import Optional

import numpy as np

from . import g2p
from . import llm as llm_module
from . import reading
from . import tools as tools_module
from . import wake as wake_word
from . import world_clock
from .capture import FrameCapture, downscale
from .echo import EchoCanceller
from .engine import DEFAULT_VOICE
from .languages import Reader, language as find_language, of_voice, untagged
from .memory import Memory, picture_tokens, text_tokens, turn_tokens
from .mic import Microphone
from .sentences import SentenceSplitter, speakable
from .stream import INFERENCE_LOCK, stream_utterance
from .trace import TurnTrace
from .vad import (MAX_UTTERANCE_S, MIC_SR, MIN_SILENCE_MS,
                  MIN_SPEECH_WINDOWS, WINDOW_MS,
                  DEFAULT_VAD_MODEL, OnnxVad, UtteranceTracker, VADIterator)

logger = logging.getLogger("backend.voice")

# A microphone that is switched off never delivers a sound: then the user is
# not asked to wait any longer (R-18).
MIC_WAIT_S = 5.0

SPEAK_TIMEOUT_S = 300.0      # max wall time waiting for playback to finish
LEVEL_INTERVAL_S = 0.1       # mic level meter throttle
PREPARE_EVERY_S = 0.6        # keeps the GPU awake while the user talks
PICTURE_EVERY_S = 1.0        # a new picture while the user talks (R-18)
PICTURE_MAX_AGE_S = 3.0      # an older one is taken again for the turn
MAX_TOOL_ROUNDS = 6          # requests with tool calls in one turn (R-36)
ENOUGH_TOOLS = ("Error: that is enough for one question. Answer with what you "
                "have")
NOT_LOOKED_UP = ("Error: nothing was looked up. Say that it did not work, and do "
                 "not guess the answer")
ASK_FIRST = (
    "Not done yet: this changes something, so the user has to agree first. "
    "Ask in one short sentence whether you should do it, and say what exactly. "
    "If the answer is yes, use the tool again with the same arguments.")
PLAYBACK_GRACE_S = 3.0       # fallback: client never reported playback done


def voice_id(turn: int) -> str:
    """Utterance id a voice turn streams its audio under."""
    return f"voice-{turn}"


class VoiceSession:
    """One voice conversation bound to a single client connection.

    Every collaborator is injectable (engine, sink, mic, vad model, llm
    module) so the whole pipeline is testable without GPU, audio hardware
    or a running llama-server.
    """

    def __init__(self, engine, sink, *, llm_url: str = "http://127.0.0.1:8080",
                 voice: Optional[str] = None, device=None,
                 vad_model=None, mic=None, llm=None, stt=None,
                 system_prompt: Optional[str] = None,
                 avatar_name: Optional[str] = None,
                 sampling: Optional[dict] = None,
                 vad_opts: Optional[dict] = None,
                 vision: Optional[dict] = None, capture=None,
                 speed: float = 1.0, lang: Optional[str] = None,
                 face=None, context: Optional[dict] = None,
                 user_language: str = "", avatar_language: str = "",
                 wake: bool = False,
                 echo: Optional[dict] = None, tools=None) -> None:
        self.engine = engine
        self._face = face   # a face.Face; None: the face stays idle (R-7)
        self.sink = sink
        self.llm_url = llm_url
        self.voice = voice
        self.speed = float(speed)
        self.lang = lang
        # R-33; "" = automatic
        self._user_language = user_language or ""
        self._avatar_language = avatar_language or ""
        self._wake = bool(wake)   # answers after its name was said (R-35)
        self._awake = False       # it was, and no goodbye since
        self._told_asleep = False
        self._echo_opts = echo    # {"on", "speaker"} (R-34); None: off
        self._echo: Optional[EchoCanceller] = None
        self.system_prompt = system_prompt
        self.avatar_name = avatar_name
        self.sampling = llm_module.clean_sampling(sampling)
        self.vad_opts = dict(vad_opts or {})
        self.state = "idle"
        self._llm = llm or llm_module
        self._stt = stt   # shared SpeechToText; None = failed to load
        self._mic_device = device
        # True when we built the Microphone ourselves: apply_options may
        # then rebuild it for a new device (an injected test mic stays).
        self._owns_mic = mic is None
        self._mic = mic if mic is not None else Microphone(device)
        self._vad_model = vad_model
        self._utt_q: queue.Queue = queue.Queue()
        self._frag_q: queue.Queue = queue.Queue()
        self._synth_cv = threading.Condition()
        self._synths: dict[int, dict] = {}
        self._stop = threading.Event()
        self._mic_stop = threading.Event()  # closes the VAD loop only
        self._turn = 1
        self._started_turn = 0   # last turn the pipeline began (_begin_turn)
        # The mic turn whose "You: (...)" UI placeholder is still open
        # (voice_user_pending sent, voice_user not yet): a barge-in or an
        # explicit cancel closes it instead of leaving it hanging (B-8).
        self._user_pending_turn: Optional[int] = None
        self._memory = Memory()   # what the LLM still knows (R-39)
        self._memory.configure(context)
        self._tools = tools       # a tools.ToolBox (R-36), None: no tools
        # Calls that the user was asked about: allowed in the next turn
        self._pending: set = set()
        self._reread = False      # it dropped something: the LLM reads again
        self._threads: list[threading.Thread] = []
        self._vad_thread: Optional[threading.Thread] = None
        self._running = False   # turn pipeline (LLM + synth) threads alive
        self._mic_on = False    # microphone + VAD gate open
        self._level_t = 0.0
        self._playback_deadline: Optional[float] = None
        self._turn_lock = threading.Lock()
        # Cancels the in-flight LLM request on barge-in/cancel/stop (B-14).
        self._llm_cancel: Optional[llm_module.CancelToken] = None
        self._asking = False    # a request is running, the LLM is awake
        self._prepare = threading.Event()   # the user is typing
        # turn -> [segments, audio_seconds] accumulated by the synth thread
        self._synth_stats: dict[int, list] = {}
        self._synth_failed_turn = 0   # last turn reported as unspeakable
        self._tracker: Optional[UtteranceTracker] = None
        # Per-turn latency traces: turn -> TurnTrace, reported
        # when the client's voice_timing frame arrives (or on cleanup).
        self._traces: dict[int, TurnTrace] = {}
        self._min_silence_s = int(
            self.vad_opts.get("min_silence_ms", MIN_SILENCE_MS)) / 1000.0
        # Vision attachment (R-18): the desktop/webcam frames grabbed
        # while the user speaks, plus the image the user dropped in the text box,
        # which overrides the automatic capture for exactly one turn.
        self.capture = capture if capture is not None else FrameCapture()
        if vision:
            # Same path as a mid-conversation change, so a shared capture
            # (server-owned, R-21) and a session-owned one behave alike.
            self.capture.set_options(vision)
        self._pending_image: Optional[np.ndarray] = None
        # The latest picture the LLM got ahead of the turn: (image, source,
        # when it was taken), and the dropped image it got.
        self._seen: Optional[tuple] = None
        self._seen_lock = threading.Lock()
        self._read_attachment: Optional[np.ndarray] = None
        # The dropped image of the turn under way, until that is answered.
        self._lent: Optional[np.ndarray] = None

    # ------------------------------------------------------------- control

    def start(self, mic: bool = True) -> None:
        """Start this connection's turn pipeline (LLM + synth threads).

        `mic=True` also opens the microphone and the VAD gate; that path
        fails fast (before anything is started) when the LLM server is not
        usable, because the user is about to talk. With `mic=False` the session only serves typed turns, and a
        dead LLM shows up as an error on the turn itself instead of at
        connect time (llama-server is still loading in the normal startup
        order).
        """
        if self._running:
            if mic:
                self.start_mic()
            return
        if mic:
            self._require_llm()
        self._stop.clear()
        for target in (self._pipeline_loop, self._synth_worker,
                       self._prepare_loop):
            t = threading.Thread(target=target, daemon=True)
            t.start()
            self._threads.append(t)
        self._running = True
        self._tell_asleep()
        logger.info("conversation pipeline started (llm=%s voice=%s, mostly "
                    "%s%s)", self.llm_url, self.voice, self.language.replies,
                    ", no other" if self._avatar_language else "")
        # takes 1 s: not in a reply
        threading.Thread(target=self._prepare_readers, daemon=True).start()
        if self.capture.source != "off":
            # Opening a webcam costs ~1 s: pay it now, not in the
            # first turn (R-18). Desktop needs no warm-up.
            threading.Thread(target=self.capture.warm, daemon=True).start()
        if mic:
            self.start_mic()

    @property
    def asleep(self) -> bool:
        """Spoken words are not answered before the avatar's name (R-35)."""
        return self._wake and not self._awake

    def _set_awake(self, awake: bool) -> None:
        self._awake = awake
        self._tell_asleep()

    def _tell_asleep(self) -> None:
        if self.asleep != self._told_asleep:
            self._told_asleep = self.asleep
            logger.info("the avatar %s", "waits for its name" if self.asleep
                        else "is awake")
            self.sink.send_json({"type": "voice_asleep",
                                 "asleep": self.asleep})

    @staticmethod
    def _prepare_readers() -> None:
        for lang in g2p.LANGS:
            try:
                g2p.prepare(lang)
            except Exception:
                logger.exception("%s cannot be read aloud", lang)

    @property
    def _history(self) -> list[dict]:
        return self._memory.turns

    @_history.setter
    def _history(self, turns: list[dict]) -> None:
        self._memory.turns = turns

    @property
    def mic_on(self) -> bool:
        return self._mic_on

    def start_mic(self) -> None:
        """Open the microphone + VAD gate (R-18: the mute button controls
        only this; turns keep working without it)."""
        if self._mic_on:
            return
        if not self._running:
            raise RuntimeError("conversation pipeline is not running")
        self._require_llm()
        if self._stt is None:
            raise RuntimeError("speech-to-text is not loaded, see the newest "
                               "logs/tts-*.log (typing still works)")
        if self.voice:
            self.voice = self.engine.first_voice(self.voice)
        if self._vad_model is None:
            self._vad_model = OnnxVad(DEFAULT_VAD_MODEL)
        self._tracker = self._make_tracker()
        # Before the microphone: while Windows starts a Bluetooth one, opening
        # the recording of the speakers takes 3 s
        self._start_echo()
        try:
            self._mic.start()
        except BaseException:
            self._stop_echo()
            raise
        self._mic_on = True
        self._mic_stop.clear()
        self._set_state("listening")
        heard = getattr(self._mic, "heard", None)
        hears = heard is None or heard.is_set()
        self.sink.send_json({"type": "mic_state", "on": True, "hears": hears})
        self._vad_thread = threading.Thread(
            target=self._vad_loop, args=(None if hears else heard,),
            daemon=True)
        self._vad_thread.start()
        logger.info("microphone/VAD open (device=%r -> %r)",
                    self._mic.device,
                    getattr(self._mic, "active_device_name", None))

    def stop_mic(self) -> None:
        """Close the microphone/VAD only: the session, its conversation
        history and a reply under way go on (R-18)."""
        if not self._mic_on:
            return
        self._mic_on = False
        self._mic_stop.set()
        self._mic.stop()
        self._stop_echo()
        if self._vad_thread is not None:
            self._vad_thread.join(timeout=3.0)
            if self._vad_thread.is_alive():
                logger.warning("VAD thread did not stop in 3s")
            self._vad_thread = None
        self.sink.send_json({"type": "mic_state", "on": False,
                             "hears": False})
        if self.state == "listening":
            self._set_state(self._idle_state())
        logger.info("microphone/VAD closed (conversation stays open)")

    def _start_echo(self) -> None:
        """R-34. The conversation goes on without it, with a warning."""
        opts = self._echo_opts or {}
        if not opts.get("on"):
            return
        echo = EchoCanceller(str(opts.get("speaker") or ""))
        try:
            echo.start()
        except Exception as exc:
            logger.exception("no echo cancellation")
            echo.stop()
            self.sink.send_json({
                "type": "voice_warning",
                "message": f"echo cancellation does not work: {exc}. Use "
                           "headphones, or the avatar hears itself"})
            return
        self._echo = self._mic.echo = echo

    def _stop_echo(self) -> None:
        echo, self._echo, self._mic.echo = self._echo, None, None
        if echo is not None:
            echo.stop()

    @property
    def _home(self) -> str:
        """The language to fall back on (R-33)."""
        return self._avatar_language or self._user_language \
            or of_voice(self.voice)

    @property
    def language(self):
        return find_language(self._home)

    def apply_options(self, *, voice: Optional[str] = None,
                      device: Optional[str] = None,
                      system_prompt: Optional[str] = None,
                      avatar_name: Optional[str] = None,
                      sampling: Optional[dict] = None,
                      vad_opts: Optional[dict] = None,
                      vision: Optional[dict] = None,
                      speed: Optional[float] = None,
                      context: Optional[dict] = None,
                      user_language: Optional[str] = None,
                      avatar_language: Optional[str] = None,
                      wake: Optional[bool] = None,
                      echo: Optional[dict] = None) -> None:
        """Re-apply the settings UI's options to a live session (a second
        voice_start re-uses the session instead of dropping the
        conversation history)."""
        if voice:
            self.voice = voice
        if system_prompt is not None:
            self.system_prompt = system_prompt
        if avatar_name is not None:
            self.avatar_name = avatar_name
        if sampling is not None:
            self.sampling = llm_module.clean_sampling(sampling)
        if vad_opts is not None:
            self.vad_opts = dict(vad_opts)
            self._min_silence_s = int(
                self.vad_opts.get("min_silence_ms", MIN_SILENCE_MS)) / 1000.0
            if self._tracker is not None:
                # the microphone is open: tune it without reopening
                self._tracker.vad.configure(**self._vad_config())
                self._tracker.configure(**self._tracker_config())
        if vision is not None:
            self.set_vision(vision)
        if speed is not None:
            self.speed = float(speed)
        if context is not None:
            self._memory.configure(context)
        before = self._user_language, self._avatar_language
        if user_language is not None:
            self._user_language = user_language
        if avatar_language is not None:
            self._avatar_language = avatar_language
        if before != (self._user_language, self._avatar_language):
            logger.info("languages: user %s, avatar %s",
                        self._user_language or "automatic",
                        self._avatar_language or "automatic")
        if wake is not None and bool(wake) != self._wake:
            self._wake, self._awake = bool(wake), False
            if self._running:
                self._tell_asleep()
        if echo is not None and echo != self._echo_opts:
            self._echo_opts = echo
            if self._mic_on:
                self._stop_echo()
                self._start_echo()
        # B-5: `device` distinguishes "not sent" (None: leave alone) from
        # the settings UI's explicit "system default" choice (""): the old
        # `cmd.get("device") or None` collapsed both, so after picking a
        # specific mic there was no way back to the default except an app
        # restart. A stream is tied to its device, so an open microphone is
        # closed here; the start() that follows opens the new one.
        if device is not None:
            want = device or None
            if want != self._mic_device and self._owns_mic:
                self.stop_mic()
                self._mic_device = want
                self._mic = Microphone(want)
                logger.info("microphone device option -> %r", want)

    def set_vision(self, opts: dict) -> None:
        """Vision settings changed mid-conversation (R-18): they take effect
        on the next picture."""
        self.capture.set_options(opts)
        with self._seen_lock:
            self._seen = None   # of another source or size
        if self.capture.source != "off":
            threading.Thread(target=self.capture.warm, daemon=True).start()

    def attach_image(self, image) -> None:
        """The user dropped an image: it overrides the automatic
        desktop/webcam capture for the next turn, then capture resumes
        (R-18). None takes a not yet used image back."""
        if image is None:
            if self._pending_image is not None:
                logger.info("vision: attached image removed by the user")
            self._pending_image = self._lent = None
            return
        image = downscale(image, self.capture.max_px)
        self._pending_image = image   # _prepare_loop has the LLM read it
        self.sink.send_json({"type": "voice_attached",
                             "image": [int(image.shape[1]),
                                       int(image.shape[0])]})
        logger.info("vision: attached image %dx%d queued for the next turn",
                    image.shape[1], image.shape[0])

    def _require_llm(self) -> None:
        if not self._llm.health(self.llm_url):
            raise RuntimeError(
                f"llama-server not reachable at {self.llm_url}")
        if not self._llm.has_vision(self.llm_url):
            logger.warning(
                "llama-server at %s does not advertise image input: the "
                "mmproj may be missing, turns with a picture will fail",
                self.llm_url)

    def stop(self) -> None:
        """Stop everything; safe to call twice."""
        self._stop.set()
        token = self._llm_cancel
        if token is not None:
            token.cancel()
        with self._synth_cv:
            self._synth_cv.notify_all()
        self._mic_on = False
        self._mic.stop()
        for t in self._threads + ([self._vad_thread] if self._vad_thread else []):
            t.join(timeout=3.0)
            if t.is_alive():
                logger.warning("voice thread %s did not stop in 3s", t.name)
        self._threads = []
        self._vad_thread = None
        self._running = False
        self.capture.close()   # release the webcam for other apps (R-18)
        self._pending_image = self._lent = None
        self._seen = self._read_attachment = None
        # Log partial timing for every turn the client never completed.
        for key in list(self._traces):
            self._traces.pop(key).report("session stopped")
        self._set_state("idle")
        logger.info("conversation session stopped")

    def cancel(self) -> None:
        """Explicit UI cancel (B-9): the user
        ended the call while a turn was queued, thinking or speaking.
        Reuses the spoken barge-in machinery (turn counter advances, the
        pipeline drops the LLM stream, synths are dropped, the client gets
        its cancel/voice_interrupted frames and the interrupted turn stays
        in history) and additionally drops utterances still waiting in the
        queue, then returns the session to its resting state."""
        if self._stop.is_set() or not self._running:
            logger.info("voice_cancel: no running session, nothing to cancel")
            return
        dropped = 0
        while True:
            try:
                self._utt_q.get_nowait()
                dropped += 1
            except queue.Empty:
                break
        if dropped:
            logger.info("voice_cancel: dropped %d queued utterance(s)", dropped)
            if self._user_pending_turn is not None:
                # its transcript will never come: close the "You: (...)" line
                self._send_user(self._user_pending_turn, "")
        if self.state not in ("thinking", "speaking") and not dropped:
            logger.info("voice_cancel: nothing in flight (state=%s)", self.state)
            return
        self._barge_in()
        self._set_state(self._idle_state())
        logger.info("voice_cancel: turn %d cancelled by the UI", self._turn - 1)

    def submit_text(self, text: str, image=None) -> bool:
        """Typed turn: skips VAD and the microphone, reuses the rest of the
        flow (R-18: the conversation box is always a model turn). `image` is
        an optional RGB array attached to the message (R-20). Without one the
        camera, while on, gives a picture, as for a spoken turn; not the
        screen: there is no text box while it is shared (R-27). Reading the
        camera blocks, so call this off the event loop."""
        if self._stop.is_set() or not self._running:
            return False
        if self.state in ("thinking", "speaking"):
            self._barge_in()   # may give back an unanswered image
        if image is None:
            # A dropped image also covers a typed turn, and is then used up
            # (R-18: it overrides the automatic capture for one turn only).
            image, self._pending_image = self._pending_image, None
        else:
            # B-4: the client sends a dropped image twice - once at drop
            # time (voice_attach) and once with the typed turn (voice_text).
            # The explicit copy wins, and the pending one must go too or it
            # silently rides into the NEXT turn.
            if self._pending_image is not None:
                logger.info("typed turn carries its own image: releasing "
                            "the pending voice_attach copy")
            self._pending_image = None
            image = downscale(image, self.capture.max_px)
        self._lent = image
        now = time.time()
        source = "" if image is None else "attached"
        if image is None and self.capture.source == "webcam":
            image, source = self._take_turn_image(self._next_turn())
        trace = TurnTrace("typed")
        trace.mark("speech_end", now)
        trace.mark("vad_detected", now)
        self._utt_q.put((None, image, source, text or "", trace))
        self._set_state("thinking")
        return True

    def playback_finished(self, utterance_id: str) -> None:
        """Client says it finished playing that turn: resume listening."""
        turn = self._turn_of(utterance_id)
        if turn is None:
            return
        if turn == self._turn and self.state == "speaking":
            self._playback_deadline = None
            self._set_state(self._idle_state())

    @staticmethod
    def _turn_of(utterance_id: str) -> Optional[int]:
        if not str(utterance_id).startswith("voice-"):
            return None
        try:
            return int(str(utterance_id).split("-", 1)[1])
        except ValueError:
            return None

    # ------------------------------------------------------------- state

    def _idle_state(self) -> str:
        """Resting state between turns: the mic's listening gate only exists
        while the microphone is open (R-18)."""
        return "listening" if self._mic_on else "idle"

    def _send_user(self, turn: int, text: str) -> None:
        """Echo the user line for a turn; closes the UI's "You: (...)"
        placeholder bookkeeping (B-8 keeps every path - including cancel
        and barge-in - from leaving that stand-in hanging)."""
        if self._user_pending_turn == turn:
            self._user_pending_turn = None
        self.sink.send_json({"type": "voice_user", "turn": turn,
                             "text": text})

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            # keep the tracker's view in sync: it only fires barge-in when
            # the assistant is thinking or speaking. Its own set_state calls
            # come back through on_state and land on the equal-state no-op.
            if self._tracker is not None:
                self._tracker.set_state(state)
            self.sink.send_json({"type": "voice_state", "state": state})

    # ------------------------------------------------------------- VAD

    def _persona(self) -> str:
        """The system prompt with the avatar's name (R-16)."""
        persona = llm_module.with_name(self.system_prompt, self.avatar_name)
        if self._memory.keeps_pictures:
            persona += "\n\n" + llm_module.KEPT_PICTURES
        return persona

    def _vad_config(self) -> dict:
        return {
            "threshold": float(self.vad_opts.get("threshold", 0.5)),
            "min_silence_duration_ms": int(
                self.vad_opts.get("min_silence_ms", MIN_SILENCE_MS)),
            "speech_pad_ms": int(self.vad_opts.get("speech_pad_ms", 100)),
        }

    def _tracker_config(self) -> dict:
        speech_ms = float(self.vad_opts.get(
            "min_speech_ms", MIN_SPEECH_WINDOWS * WINDOW_MS))
        return {
            "min_speech_windows": round(speech_ms / WINDOW_MS),
            "max_utterance_s": float(
                self.vad_opts.get("max_utterance_s", MAX_UTTERANCE_S)),
        }

    def _audible(self) -> bool:
        """Some of the current reply has gone out to be played."""
        return self._synth_stats.get(self._turn, (0, 0.0))[1] > 0

    def _make_tracker(self) -> UtteranceTracker:
        vad = VADIterator(self._vad_model, sampling_rate=MIC_SR,
                          **self._vad_config())
        return UtteranceTracker(
            vad,
            on_utterance=self._on_utterance,
            on_barge_in=self._barge_in,
            learning=lambda: getattr(self._echo, "learning", False),
            audible=self._audible,
            on_level=self._on_level,
            on_state=self._set_state,
            initial_state="listening",
            **self._tracker_config())

    def _on_level(self, level: float) -> None:
        now = time.monotonic()
        if now - self._level_t >= LEVEL_INTERVAL_S:
            self._level_t = now
            self.sink.send_json({"type": "voice_level",
                                 "level": round(level, 3)})

    def _on_utterance(self, audio: np.ndarray) -> None:
        # Latency trace for this turn: the VADIterator only
        # fires "end" after min_silence of quiet, so the speaker stopped
        # ~min_silence_s before the event (accurate to ~50 ms).
        trace = TurnTrace("voice")
        t_det = self._tracker.end_detected_at or time.time()
        trace.mark("vad_detected", t_det)
        trace.mark("speech_end", t_det - self._min_silence_s)
        turn = self._next_turn()
        if self.asleep:   # nothing is shown or looked at before its name
            self._utt_q.put((audio, None, "", None, trace))
            return
        image, source = self._take_turn_image(turn)
        # The turn may have to wait for the one before it: show the user
        # line placeholder until it is transcribed.
        self._user_pending_turn = turn
        self.sink.send_json({"type": "voice_user_pending"})
        self._utt_q.put((audio, image, source, None, trace))

    def _take_turn_image(self, turn: int) -> tuple:
        """The image for a turn and what it shows (R-18), None and ""
        without one: the dropped image wins for
        one turn, otherwise it is the latest one the LLM has read while the user
        was speaking or typing. Without a recent one the desktop/webcam frame
        is grabbed right here. A capture failure is non-fatal."""
        with self._seen_lock:
            seen, self._seen = self._seen, None
        if self._pending_image is not None:
            image, self._pending_image = self._pending_image, None
            self._lent = image
            logger.info("turn %d vision: the image the user attached "
                        "%dx%d", turn, image.shape[1], image.shape[0])
            self.sink.send_json({"type": "voice_captured", "turn": turn,
                                 "source": "attached",
                                 "image": [int(image.shape[1]),
                                           int(image.shape[0])]})
            return image, "attached"
        source = self.capture.source
        if source == "off":
            return None, ""
        if seen is not None and seen[1] == source:
            age = time.monotonic() - seen[2]
            if age <= PICTURE_MAX_AGE_S:
                image = seen[0]
                logger.info("turn %d vision: %s frame %dx%d read ahead, taken "
                            "%.1f s ago", turn, source, image.shape[1],
                            image.shape[0], age)
                self.sink.send_json({"type": "voice_captured", "turn": turn,
                                     "source": source,
                                     "image": [int(image.shape[1]),
                                               int(image.shape[0])]})
                return image, source
        t0 = time.perf_counter()
        try:
            image = self.capture.grab()
        except Exception as exc:
            logger.exception("turn %d vision: %s capture failed",
                             turn, self.capture.source)
            self.sink.send_json({
                "type": "voice_warning",
                "message": f"{self.capture.source} capture failed: {exc} "
                           "- answering without the image"})
            return None, ""
        if image is None:
            return None, ""
        took = time.perf_counter() - t0
        logger.info("turn %d vision: %s frame %dx%d in %.0f ms [%s]", turn,
                    self.capture.source, image.shape[1], image.shape[0],
                    took * 1000, self.capture.describe())
        if took > 0.3:
            logger.warning("turn %d vision: capture took %.0f ms - the "
                           "picture may lag what the user was doing",
                           turn, took * 1000)
        self.sink.send_json({"type": "voice_captured", "turn": turn,
                             "source": self.capture.source,
                             "image": [int(image.shape[1]),
                                       int(image.shape[0])]})
        return image, source

    def _image_used(self, turn: int) -> None:
        """The turn is being answered: its dropped image is used up."""
        with self._turn_lock:
            if turn != self._turn or self._lent is None:
                return
            self._lent = None
            another = self._pending_image is not None
        if not another:   # or the client would drop the newer one
            self.sink.send_json({"type": "voice_image_used"})

    def _give_image_back(self) -> None:
        """The turn ends without an answer: its dropped image goes with the
        next one, unless the user dropped another meanwhile (R-18)."""
        with self._turn_lock:
            image, self._lent = self._lent, None
            if image is None or self._pending_image is not None:
                return
            self._pending_image = image
        logger.info("vision: no answer yet, the attached image stays for the "
                    "next turn")

    def _barge_in(self) -> None:
        """User interrupted: drop the current turn's audio and LLM stream."""
        old = self._turn
        with self._turn_lock:
            self._turn += 1
            turn = self._turn
        self._give_image_back()
        self._drain(self._frag_q)
        token = self._llm_cancel
        if token is not None:
            token.cancel()   # B-14: abort prefill/streaming right now
        # _synths is shared with the pipeline and synth threads.
        with self._synth_cv:
            for key in [k for k in self._synths if k != turn]:
                self._synths.pop(key, None)
                self._synth_stats.pop(key, None)
        interrupted = self._traces.pop(old, None)
        if interrupted is not None:
            interrupted.report("interrupted")
        self._playback_deadline = None
        if self._user_pending_turn == old:
            # B-8: an interrupted mic turn's transcript never arrives, so
            # close its "You: (...)" stand-in ourselves (empty text - the
            # UI takes the line back).
            self._send_user(old, "")
        self.sink.send_json({"type": "cancel", "id": voice_id(old)})
        self.sink.send_json({"type": "voice_interrupted", "turn": turn})
        logger.info("barge-in: turn %d interrupted, now turn %d", old, turn)

    def _vad_loop(self, heard: Optional[threading.Event] = None) -> None:
        """`heard`: set once the microphone delivers sound; until then the
        user is asked to wait (R-18)."""
        give_up = time.monotonic() + MIC_WAIT_S
        # Stops with the microphone (R-18): closing the mic must not leave a
        # thread polling an empty queue.
        while not self._stop.is_set() and not self._mic_stop.is_set():
            if heard is not None and (heard.is_set()
                                      or time.monotonic() > give_up):
                if not heard.is_set():
                    logger.info("no sound from the microphone in %.0f s: is "
                                "it switched off?", MIC_WAIT_S)
                heard = None
                self.sink.send_json({"type": "mic_state", "on": True,
                                     "hears": True})
            try:
                chunk = self._mic.q.get(timeout=0.1)
            except queue.Empty:
                continue
            try:
                self._tracker.feed(chunk)
            except Exception as exc:
                logger.exception("VAD loop failed")
                self._fail(str(exc))
                return

    # ------------------------------------------------------------- pipeline

    def _pipeline_loop(self) -> None:
        while not self._stop.is_set():
            self._watchdog()
            try:
                audio, image, source, text, trace = \
                    self._utt_q.get(timeout=0.1)
            except queue.Empty:
                continue
            turn = self._begin_turn()
            self._register_trace(turn, trace)
            asleep = self.asleep and audio is not None
            if not asleep:
                self._set_state("thinking")
            try:
                heard = self._hear(turn, audio, text, trace)
                if audio is not None and self._wake:
                    name = self.avatar_name or ""
                    ears = self._user_language or self._home
                    if asleep and not wake_word.called(heard, name, ears):
                        logger.info("turn %d: not for the avatar", turn)
                        self._traces.pop(turn, None)
                        continue
                    if asleep:
                        self._set_state("thinking")
                        image, source = self._take_turn_image(turn)
                    self._set_awake(not wake_word.goodbye(heard, name, ears))
            except Exception as exc:
                logger.exception("speech-to-text failed (turn %d)", turn)
                self._give_image_back()
                self._send_user(turn, "")   # or "You: (...)" hangs (B-8)
                self._fail(str(exc))
                self._set_state(self._idle_state())
                continue
            if turn != self._turn:
                # Interrupted; the barge-in closed the user line.
                if heard:
                    self._remember(heard, "", source)
                continue
            self._send_user(turn, heard)
            if not heard and (image is None or audio is not None):
                logger.info("turn %d: no words in the audio, nothing to "
                            "answer", turn)
                self._give_image_back()
                self._set_state(self._idle_state())
                continue
            self._answer(turn, heard, image, source, trace)

    def _hear(self, turn: int, audio, text: Optional[str], trace) -> str:
        """The user's words: typed ones as they are, spoken ones through
        speech-to-text."""
        if audio is None:
            return (text or "").strip()
        t0 = time.perf_counter()
        heard = self._stt.transcribe(
            audio, find_language(self._user_language).heard
            if self._user_language else None).strip()
        trace.mark("stt_done")
        logger.info("turn %d: %.1fs of speech -> %d chars in %.0f ms", turn,
                    len(audio) / MIC_SR, len(heard),
                    (time.perf_counter() - t0) * 1000)
        return heard

    def _answer(self, turn: int, heard: str, image, source: str,
                trace) -> None:
        """Ask the model and speak its reply while it is being written."""
        t0 = time.perf_counter()
        with self._synth_cv:
            self._synth_stats.pop(turn, None)
            self._synths[turn] = {"queued": 0, "done": 0}
        self._drain(self._frag_q)
        # Every complete sentence goes to Kokoro the moment it is
        # confirmed: sentence N+1 synthesizes while N plays and the LLM
        # still generates.
        splitter = SentenceSplitter()
        reader = Reader(self._home, bool(self._avatar_language), heard)
        # sentences emitted, with their tags (history on barge-in)
        shown: list[str] = []

        def emit(sentence: str) -> None:
            if not shown:
                trace.mark("sentence1_queued")
                logger.info("turn %d: first sentence after %.2fs: %r",
                            turn, time.perf_counter() - t0, sentence[:40])
            shown.append(sentence)
            self.sink.send_json({"type": "voice_reply_part",
                                 "turn": turn, "text": untagged(sentence)})
            parts = reading.parts_aloud(
                reader.divide(reading.unmarked(speakable(sentence))))
            if parts:
                self._queue_synth(turn, parts)

        tools = self._tool_specs()
        steps: list[dict] = []   # what tools did in this turn (R-36)
        # After "Let me look that up" the model sometimes makes the answer up.
        # What follows such words waits in `held` until there is a call.
        lookups = [name for name in (t["function"]["name"] for t in tools)
                   if name != world_clock.NAME
                   and not self._tools.must_ask(name)]
        now = datetime.datetime.now().astimezone()
        # "And in London?", after the time in Paris
        follows = bool(self._history) and world_clock.was_called(
            self._history[-1].get("steps"))
        promised = forced = False
        held: list[str] = []

        def say(sentence: str) -> None:
            nonlocal promised
            if not untagged(sentence).strip():
                return   # only the tag, then a call
            words = untagged(sentence)
            if not steps and (follows and world_clock.says_a_time(words)
                              or world_clock.made_up(words, heard, now)):
                promised = True   # from the place before, or made up (R-41)
            if promised and not steps:
                held.append(sentence)
                return
            emit(sentence)
            promised = promised or bool(lookups) and not steps \
                and tools_module.promises_to_look(untagged(sentence))

        def on_text(piece: str):
            if turn != self._turn or self._stop.is_set():
                return False
            trace.mark("llm_first_token")
            for sentence in splitter.feed(piece):
                say(sentence)
            return None

        said: list[str] = []     # the words before each of them
        allowed, self._pending = self._pending, set()
        counted = [0]

        def on_tokens(n: int) -> None:
            counted[0] = n

        token = llm_module.CancelToken()
        self._llm_cancel = token
        # one for the turn, tools or not
        clock = "\n".join((llm_module.clock_note(now), world_clock.AGAIN_NOTE
                           if follows else llm_module.ONLY_NOTE))
        self._asking = True
        if turn != self._turn:
            token.cancel()   # superseded while we were setting up
        try:
            for uses in itertools.count(1):
                calls: list[dict] = []
                while True:
                    try:
                        reply = self._llm.ask(
                            self.llm_url, heard, self._history, image=image,
                            source=source,
                            system_prompt=self._persona(), on_text=on_text,
                            trace=trace, cancel=token, on_tokens=on_tokens,
                            language=self.language.replies,
                            several=not self._avatar_language, clock=clock,
                            **({"tools": tools, "steps": steps,
                                "on_calls": calls.extend} if tools else {}),
                            **({"must_call": True} if forced and not steps
                               else {}),
                            **({"asked": self._memory.asked}
                               if self._memory.asked else {}),
                            **self.sampling)
                        break
                    except llm_module.ContextFull:
                        if not self._memory.shrink():
                            raise
                if reply is None or turn != self._turn:
                    break
                for sentence in splitter.flush():
                    say(sentence)   # "Let me look that up."
                if promised and not steps:
                    if not calls and not forced:
                        logger.info("turn %d: promised to look something up "
                                    "or said a time, but called no tool: %d sentences dropped, "
                                    "asked again", turn, len(held))
                        forced = True
                        held.clear()
                        continue
                    if forced:
                        reply = " ".join(shown)   # what the user has heard
                        held.clear()
                    if not calls:
                        logger.warning("turn %d: no call, although required",
                                       turn)
                        steps += llm_module.call_steps(reply, [{
                            "id": "none", "name": (lookups or [world_clock.NAME])[0],
                            "arguments": "{}"}], [NOT_LOOKED_UP])
                        said.append(reply)
                        continue
                    for sentence in held:
                        emit(sentence)
                    held.clear()
                if not calls or uses > MAX_TOOL_ROUNDS + 1:
                    break
                results = [self._use_tool(turn, call, heard, steps, allowed,
                                          token) if uses <= MAX_TOOL_ROUNDS
                           else ENOUGH_TOOLS for call in calls]
                if None in results:
                    reply = None     # the user went on
                    break
                steps += llm_module.call_steps(reply, calls, results)
                said.append(reply)
        except Exception as exc:
            logger.exception("LLM request failed (turn %d)", turn)
            self._give_image_back()
            self._finish_synth(turn)
            self._fail(str(exc))
            self._set_state(self._idle_state())
            return
        finally:
            self._asking = False
        if reply is None or turn != self._turn:
            logger.info("turn %d superseded by a newer utterance", turn)
            # The model must still remember what it heard and already said.
            # Often it only answered half a sentence: the user paused, then
            # went on. That half then belongs to the next turn.
            # So does what a tool has done.
            self._remember(heard, " ".join(shown) or (
                "(interrupted)" if steps else ""), source, steps=steps,
                clock=clock)
            self._pending |= allowed
            self._finish_synth(turn)
            return
        logger.info("turn %d: LLM stream done in %.2fs",
                    turn, time.perf_counter() - t0)
        if not (reply or any(said)):
            logger.warning("turn %d: the model gave an empty reply", turn)
            self._give_image_back()
            self._finish_synth(turn)
            self._set_state(self._idle_state())
            return
        for sentence in splitter.flush():
            emit(sentence)
        self.sink.send_json({"type": "voice_reply", "turn": turn,
                             "text": untagged(
                                 " ".join(filter(None, [*said, reply])))})
        pages = tools_module.sources(steps, untagged(reply))
        if pages:
            logger.info("turn %d: %d sources shown", turn, len(pages))
            self.sink.send_json({"type": "voice_sources", "turn": turn,
                                 "sources": pages})
        self._remember(heard, reply or said[-1] or "(done)", source, image,
                       counted[0], steps, clock)
        self._finish_synth(turn)
        self._await_synth(turn)

    def _tool_specs(self) -> list[dict]:
        """The app's own clock (R-41) and those of the servers (R-36)."""
        return [world_clock.SPEC, *(
            [] if self._tools is None
            else self._tools.specs(self._memory.length // 3))]

    def _use_tool(self, turn: int, call: dict, heard: str, steps: list,
                  allowed: set, token) -> Optional[str]:
        """One call that the model wants -> what it reads as the result, None
        when the user went on. The user sees every call to a server in the
        transcript."""
        name = call["name"]
        try:
            arguments = json.loads(call["arguments"] or "{}")
            assert isinstance(arguments, dict)
        except (ValueError, AssertionError):
            call["arguments"] = "{}"   # or the server refuses the next request
            return "Error: the arguments are not valid JSON"
        if name == world_clock.NAME:
            return world_clock.call(arguments)
        key = (name, json.dumps(arguments, sort_keys=True))
        written = "\n".join([heard, *(
            text for t in [*self._history, {"steps": steps}] for text in (
                t.get("transcript", ""), *(s["content"] for s in
                                           t.get("steps", ())
                                           if s["role"] == "tool")))])
        if not tools_module.may_open(name, arguments, written):
            return ("Error: only addresses from search results or from the "
                    "user can be opened. Search for it first")
        ask = self._tools.must_ask(name) and key not in allowed
        self.sink.send_json({
            "type": "voice_tool", "turn": turn, "tool": name,
            "server": self._tools.server_of(name), "asks": ask,
            "arguments": json.dumps(arguments, ensure_ascii=False)[:300]})
        if ask:
            logger.info("turn %d: tool %s waits for the user's yes", turn, name)
            self._pending.add(key)
            return ASK_FIRST
        allowed.discard(key)
        result = self._tools.call(name, arguments, lambda: token.cancelled)
        if result is None:
            return None
        # A page can be longer than all that the model can hold.
        room = min(self._memory.length, 16000)
        used = sum(len(s["content"]) for s in steps if s["role"] == "tool")
        room = max(1500, min(room, 2 * room - used))
        if len(result) > room:
            result = result[:room] + "\n(cut off here, it was longer)"
        return result

    def prepare(self) -> None:
        """The client says the user is typing: a turn is about to come."""
        self._prepare.set()

    def _user_speaks(self) -> bool:
        tracker = self._tracker
        return self._mic_on and tracker is not None and tracker.in_speech

    def _prepare_loop(self) -> None:
        """Keep the LLM ready while the user speaks or types (R-12): it
        reads the conversation so far and the latest picture, and the GPU
        stays awake, so only the new words are left to do when the turn
        comes. A dropped image is read right away."""
        last, failed = 0.0, False
        known = None   # the conversation the LLM has read
        while not self._stop.is_set():
            typing = self._prepare.wait(0.1)
            self._prepare.clear()
            speaking = self._user_speaks() and not self.asleep
            dropped = self._pending_image
            unread = dropped is not None \
                and dropped is not self._read_attachment
            # What was dropped from the conversation makes the LLM read the
            # rest again: now, while the reply is being heard (R-39).
            reread = self._reread and self.state in ("speaking", "listening",
                                                     "idle")
            if not (typing or speaking or unread or reread) or self._asking \
                    or self._stop.is_set():
                continue
            self._reread = False
            if speaking and self._tracker.pausing:
                continue   # the turn may come now: do not keep the LLM busy
            began = time.monotonic()
            # the first of a burst; the rest only keep the GPU awake
            log = began - last > 3.0
            why = "is speaking" if speaking else \
                "is typing" if typing else "dropped an image" if unread \
                else "listens"
            image, source = None, ""
            try:
                now = (self._persona(), list(self._history),
                       self._tool_specs())
                fresh = now != known
                if fresh:
                    self._prime(now, None, "", why, log)
                    known = now
                image, source = self._look_ahead(typing)
                if image is not None or not fresh:
                    self._prime(now, image, source, why, log)
                failed = False
            except Exception as exc:
                known = None
                if not failed:   # the turn itself reports a dead LLM
                    logger.warning("could not prepare the LLM: %r", exc)
                failed = True
            last = time.monotonic()
            if image is not None and source != "attached":
                self._stop.wait(max(0.0, PICTURE_EVERY_S - (last - began)))
            else:
                self._stop.wait(PREPARE_EVERY_S)

    def _prime(self, conversation: tuple, image, source: str, why: str,
               log: bool) -> None:
        persona, history, tools = conversation
        t = self._llm.prime(self.llm_url, history, persona, image=image,
                            source=source, language=self.language.replies,
                            several=not self._avatar_language,
                            **({"tools": tools} if tools else {}))
        if log:
            logger.info("LLM prepared while the user %s%s: %d tokens read in "
                        "%.0f ms", why, f" ({source} picture)" if source
                        else "", t.get("prompt_n", 0), t.get("prompt_ms", 0))

    def _look_ahead(self, typing: bool) -> tuple:
        """The picture the LLM should read now and what it shows, None and ""
        without one. The turn then uses the same one (_take_turn_image)."""
        dropped = self._pending_image
        if dropped is not None:
            self._read_attachment = dropped
            return dropped, "attached"
        source = self.capture.source
        what = self.capture.describe()   # another window or camera is another

        def wanted() -> bool:
            # a typed message never carries the screen (R-27)
            return self._pending_image is None \
                and not self._asking and self.state != "thinking" \
                and self.capture.source == source \
                and self.capture.describe() == what \
                and (self._user_speaks() or typing and source == "webcam")

        if source == "off" or not wanted():
            return None, ""
        try:
            image = self.capture.grab()
        except Exception as exc:
            # the turn tries again, and tells the user
            logger.debug("no picture ahead of the turn: %r", exc)
            return None, ""
        with self._seen_lock:
            # The turn may have come meanwhile, with the picture before this
            # one, or an image was dropped: the LLM must not read this one.
            if image is None or not wanted():
                return None, ""
            self._seen = (image, source, time.monotonic())
        return image, source

    def _remember(self, heard: str, reply: str, source: str, image=None,
                  counted: int = 0, steps: Optional[list] = None,
                  clock: str = "") -> None:
        """Keep the turn and drop what the settings or a full context say
        (R-39). `counted`: tokens of the conversation with this turn."""
        memory = self._memory
        fixed = text_tokens(self._persona() + llm_module.PICTURE_RULES
                            + llm_module.CLOCK_RULES
                            + llm_module.speech_rules(
                                self.language.replies, not self._avatar_language))
        tools = self._tool_specs()
        fixed += text_tokens(llm_module.tool_rules(tools)) \
            + sum(map(tools_module.spec_tokens, tools))
        pixels = 0 if image is None else image.shape[0] * image.shape[1]
        url = None
        if image is not None and reply and memory.keeps_pictures:
            url = llm_module.image_data_url(image)
        before = memory.asked
        memory.add(heard, reply, source, url, pixels, steps, self._home,
                   clock)
        if memory.asked != before:
            logger.info("the user asked for the language %r (before: %r)",
                        memory.asked, before)
        if counted:
            # the server also had the picture that is not kept
            memory.learn(counted, fixed + sum(map(turn_tokens, memory.turns))
                         + (0 if url else picture_tokens(pixels)))
            memory.length = self._llm.context_length(self.llm_url) \
                or memory.length
        reserve = int(self.sampling.get(
            "max_tokens", llm_module.DEFAULT_SAMPLING["max_tokens"]))
        if self.capture.source != "off" or image is not None:
            reserve += picture_tokens(self.capture.max_px)
        if memory.trim(fixed, reserve):
            self._reread = True

    def _next_turn(self) -> int:
        """The number the next queued utterance will run under."""
        return self._turn + (1 if self._turn == self._started_turn else 0)

    def _begin_turn(self) -> int:
        """Give every turn its own number. A barge-in already advances it;
        without this an uninterrupted conversation ran entirely as turn 1,
        so its log lines, traces and playback reports were ambiguous."""
        with self._turn_lock:
            self._turn = self._next_turn()
            self._started_turn = self._turn
            return self._turn

    def _register_trace(self, turn: int, trace: TurnTrace) -> None:
        trace.turn = turn
        self._traces[turn] = trace
        # Traces whose voice_timing report never arrived are logged late so
        # the timing line is still in the log.
        for old in [k for k in list(self._traces) if k < turn - 8]:
            self._traces.pop(old).report("never reported by client")

    def record_client_timing(self, cmd: dict) -> None:
        """Godot reports when it received the turn's first PCM and when it
        started playing it; complete and log the trace."""
        turn = self._turn_of(str(cmd.get("id", "")))
        trace = self._traces.get(turn) if turn is not None else None
        if trace is None:
            return
        rx, play = cmd.get("pcm_rx_ms") or 0, cmd.get("play_ms") or 0
        lat = float(cmd.get("output_latency_ms", 0.0)) / 1000.0
        if rx:
            trace.mark("godot_pcm_rx", rx / 1000.0)
        if play:
            trace.mark("godot_play", play / 1000.0)
            trace.mark("audible_est", play / 1000.0 + lat)
        trace.report("" if play else "audio queued behind still-playing audio")
        self._traces.pop(turn, None)

    def _watchdog(self) -> None:
        """If the client never reports playback finished, resume listening
        after the estimated audio duration plus grace."""
        deadline = self._playback_deadline
        if deadline is not None and time.monotonic() > deadline:
            self._playback_deadline = None
            logger.warning("voice: client did not report playback finished; "
                           "resuming listening")
            if self.state == "speaking" and not self._stop.is_set():
                self._set_state(self._idle_state())

    # ------------------------------------------------------------- synth

    def _queue_synth(self, turn: int, frag: list) -> None:
        with self._synth_cv:
            state = self._synths.get(turn)
            if state is None:
                return
            state["queued"] += 1
        self._frag_q.put((turn, frag))

    def _finish_synth(self, turn: int) -> None:
        self._frag_q.put((turn, None))

    def _await_synth(self, turn: int) -> None:
        """Wait until every queued fragment of this turn was synthesized."""
        deadline = time.perf_counter() + SPEAK_TIMEOUT_S
        with self._synth_cv:
            while not self._stop.is_set() and turn == self._turn:
                state = self._synths.get(turn)
                if state is None or state["done"] >= state["queued"]:
                    break
                if time.perf_counter() > deadline:
                    logger.warning("turn %d: synth stalled for %.0fs",
                                   turn, SPEAK_TIMEOUT_S)
                    break
                self._synth_cv.wait(0.2)
        if self._stop.is_set() or turn != self._turn:
            return
        with self._synth_cv:
            self._synths.pop(turn, None)
            stats = self._synth_stats.pop(turn, (0, 0.0))
        self.sink.send_json({"type": "end", "id": voice_id(turn),
                             "segments": stats[0],
                             "audio_seconds": round(stats[1], 3)})
        if self._face is not None:
            self._face.finish(self.sink.send_json, voice_id(turn))
        self._image_used(turn)   # also when nothing could be spoken
        if stats[1] <= 0:
            logger.warning("turn %d: nothing was synthesized; no speech played",
                           turn)
            self._set_state(self._idle_state())
            return
        # Playback happens on the client: mark speaking and set a fallback
        # deadline in case it never reports completion.
        self._playback_deadline = time.monotonic() + stats[1] + PLAYBACK_GRACE_S
        self._set_state("speaking")
        logger.info("turn %d: streamed %d segments, %.2fs audio",
                    turn, stats[0], stats[1])

    def _synth_worker(self) -> None:
        while not self._stop.is_set():
            try:
                turn, frag = self._frag_q.get(timeout=0.1)
            except queue.Empty:
                continue
            if turn != self._turn:
                with self._synth_cv:
                    self._synths.pop(turn, None)
                    self._synth_stats.pop(turn, None)
                continue
            if frag is None:
                with self._synth_cv:
                    state = self._synths.get(turn)
                    if state is not None:
                        state["done"] += 1
                    self._synth_cv.notify_all()
                continue
            try:
                t_synth = time.perf_counter()
                with self._synth_cv:
                    stats = self._synth_stats.setdefault(turn, [0, 0.0])
                trace = self._traces.get(turn)

                def cancelled() -> bool:
                    return turn != self._turn or self._stop.is_set()

                def on_audio(index: int, seconds: float) -> None:
                    if index == 0 and trace is not None:
                        trace.mark("tts_audio_sent")
                    self._image_used(turn)

                with INFERENCE_LOCK:
                    if trace is not None:
                        trace.mark("tts_start")
                    words = " ".join(part for part, _ in frag)
                    t_syn = time.perf_counter()
                    n, seconds = stream_utterance(
                        self.sink.send_json, self.sink.send_bytes,
                        self.engine, voice_id(turn),
                        words if self.lang else frag,
                        self.engine.first_voice(self.voice or DEFAULT_VOICE),
                        self.speed, self.lang, cancelled,
                        start_index=stats[0], on_audio=on_audio,
                        face=self._face)
                stats[0] += n
                stats[1] += seconds
                took = time.perf_counter() - t_syn
                if n == 0:
                    logger.info("turn %d: fragment cancelled mid-synthesis: %r",
                                turn, words[:40])
                else:
                    # RTF > ~0.5 means Kokoro is on CPU or the GPU is
                    # contended.
                    logger.info("turn %d sentence: synth %.0f ms for %.2fs "
                                "audio (RTF %.2f): %r",
                                turn, took * 1000, seconds,
                                took / max(seconds, 1e-6), words[:250])
            except Exception as exc:
                logger.exception("turn %d: TTS fragment failed: %r",
                                 turn, str(frag)[:60])
                # Say so once per turn (R-3): the reply used to be silent
                # with the reason only in the log.
                if turn == self._turn and turn != self._synth_failed_turn:
                    self._synth_failed_turn = turn
                    self._fail(f"speech synthesis failed: {exc}")
            with self._synth_cv:
                state = self._synths.get(turn)
                if state is not None:
                    state["done"] += 1
                    self._synth_cv.notify_all()

    # ------------------------------------------------------------- misc

    def _fail(self, message: str) -> None:
        self.sink.send_json({"type": "voice_error", "message": message})

    @staticmethod
    def _drain(q: queue.Queue) -> None:
        while True:
            try:
                q.get_nowait()
            except queue.Empty:
                return
