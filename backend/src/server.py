"""WebSocket streaming server (localhost).

Protocol (JSON control frames + binary audio frames):

Client -> Server:
    {"type": "speak", "id": "<utterance id>", "text": "...",
     "voice": "optional", "speed": 1.0,
     "lang": "optional espeak code; absent = derived from the voice"}

Server -> Client, per synthesized batch (R-4), in order:
    1. text frame  {"type": "segment", "id": ..., "segment": 0,
                    "sample_rate": 24000, "duration": <seconds>,
                    "visemes": [{"v": "aa", "t0": 0.12, "t1": 0.30}, ...],
                    "oculus": [same shape, RPM/Oculus-15 ids:
                               aa E I O U PP FF TH DD kk CH SS nn RR sil]}
    2. binary frame: little-endian PCM16 mono, exactly
                     round(duration * sample_rate) samples
       (viseme t0/t1 are seconds from the start of THIS segment's audio)
    3. ... next segment pair ...
    4. text frame  {"type": "end", "id": ..., "segments": n,
                    "audio_seconds": <total>}
    Beside these, each after the audio it belongs to and up to a second
    after "end" (R-7; none when the face model did not load):
       text frame  {"type": "face", "id": ..., "fps": 25,
                    "start": <seconds from the start of the UTTERANCE's audio
                              to the first frame here>,
                    "names": [ARKit blend shapes: brows, eyes, cheeks, nose],
                    "weights": [[0..1 per name], ... per frame],
                    "head": [[x, y, z], ... per frame, axis * angle, radians]}

Client -> Server:
    {"type": "voices"}        -> {"type": "voices", "list": [voice ids]}
    (voice picker catalog, R-16; also before the models are loaded)
    {"type": "mics"}          -> {"type": "mics", "list": [{"index": 0,
                                  "name": "...", "default": true}, ...]}
    (microphone catalog for the settings UI, R-12; also sent unasked when a
    microphone was connected, removed or made the Windows default)
    {"type": "cameras"}       -> {"type": "cameras", "list": [{"index": 0,
                                  "name": "..."}, ...]}
    (camera picker, R-28; "index" goes into the vision settings as "camera".
    Also sent unasked when a camera was connected or removed)

    {"type": "windows", "skip_pid": 1234} -> {"type": "windows", "list": [
        {"id": 1, "name": "...", "app": "chrome", "minimised": false}, ...]}
    (what can be shared instead of the whole screen, R-27; "id" goes into the
    vision settings as "window", 0 = the whole screen. skip_pid: the app's own)

    {"type": "load"}          -> {"type": "models", "state": "loading"},
    then "ready" or "failed" with a "message". A backend started with
    --wait has no models before that (R-24): the lists above, camera and
    screen work, everything that talks is answered with an error.

    {"type": "places", "llm_port": 8080} -> {"type": "places",
        "kokoro": {"device": "gpu|cpu", "fell_back": false},
        "stt": {"device": "gpu|cpu|none", "fell_back": false},
        "vad": {"device": "gpu|cpu|none", "fell_back": false},
        "llm_bytes": <graphics memory of the program on that port, -1 = unknown>}
        where the models run (R-24); the models only once they are
        loaded. Also sent unasked, without "llm_bytes", after "stt".

    {"type": "stt", "device": "gpu|cpu"}
        how speech-to-text runs (R-32), for the whole backend. Before "load"
        it counts for the load; later, another device loads that one model
        again beside the conversation. A failure is a voice_warning.

Voice conversation (R-12) - Client -> Server:
    {"type": "voice_start", "voice": "optional", "device": "optional",
     "llm_url": "http://127.0.0.1:8080", "system_prompt": "optional",
     "avatar_name": "optional, added to the system prompt",
     "sampling": {...}, "vad": {"threshold": 0.5, "min_silence_ms": 200,
                                "speech_pad_ms": 100, "min_speech_ms": 192,
                                "max_utterance_s": 15},
     "speed": 1.0, "mic": true}
        keeps one conversation session (LLM + TTS turn pipeline) alive for
        this connection and, with `mic` true (default), also opens the
        microphone/VAD. Sent on every connection; `mic: false` is how typed
        turns work with the microphone closed (R-18).
    {"type": "voice_stop"}    closes the microphone (the conversation, its
        history and typed turns stay alive - R-18)
    {"type": "voice_cancel"}  drops the queued/thinking/speaking assistant
        turn now (barge-in machinery, then resting state) - sent by the
        client when the call ends mid-turn (B-9)
    {"type": "voice_text", "text": "...", "image": "optional base64 image
        file (png/jpg/...) attached for the model, R-20"}   typed turn (skips
        VAD, and works with the microphone closed - R-18)
    {"type": "voice_prepare"}  the user is typing: get the LLM ready
    {"type": "voice_attach", "image": "<base64 image file>"}
        the image the user dropped: it overrides the automatic
        desktop/webcam capture for exactly the next turn (R-18);
        "image": "" takes it back (the user pressed Remove)
    {"type": "vision", "vision": {"source": "off|desktop|webcam",
                                  "x": 0, "y": 0, "width": 0, "height": 0,
                                  "camera": 0, "megapixels": 0.5}}
        vision settings changed while the conversation runs; they apply to
        the next picture (R-18). They also travel inside
        `voice_start`.
    {"type": "preview", "on": true, "fps": 30}
        start/stop the live picture of the user's camera (R-21); see
        preview.py. Frames go back as {"type":"preview","source":"webcam",
        "image":"<base64 JPEG>","w":W,"h":H}.
    `voice_start` also has "context": {"history": "full|turns", "turns": 6,
        "pictures": 1}: what Qwen4 remembers (R-39, memory.py); 0 pictures =
        as many as fit; and "user_language", "avatar_language": a
        code of languages.py, "" = automatic: the only one heard, the only one
        spoken (R-33); "wake": true = answer
        spoken words only after the avatar's name (R-35). Whether it waits
        for that comes back as {"type": "voice_asleep", "asleep": true};
        "echo": {"on": true, "speaker": ""}: echo cancellation (R-34) for the
        speakers of that name, "" = the default ones.
    {"type": "tools", "search": true, "servers": [{"name": "Home",
        "target": "http://.../mcp" or a command, "token": "", "ask": true}]}
        the MCP servers whose tools the avatar has (R-36, tools.py), web
        search (R-37) among them. Answer, and again at every change:
        {"type": "tools", "servers": [{"name", "state": "connecting|ready|
        failed", "message", "tools": [names]}]}. A turn that calls a tool
        says so: {"type": "voice_tool", "turn", "tool", "server",
        "arguments", "asks": waits for the user's yes}.
    {"type": "check", "llm_port": 8080}   have every model do something
        (R-38, check.py) -> {"type": "checked", "speech", "llm"}: what is
        wrong, "" = nothing
    {"type": "voice_played", "id": "voice-3"}
        client finished playing that turn -> resume listening
    {"type": "voice_timing", "id": "voice-3", "pcm_rx_ms": <wallclock ms>,
        "play_ms": <wallclock ms, 0 if queued behind playing audio>,
        "output_latency_ms": <float>}
        when Godot received the turn's first PCM frame and when it called
        play(); completes that turn's latency trace (one TIMING log line)

Voice conversation - Server -> Client (see voice.py for details):
    voice_state / mic_state / voice_attached / voice_image_used /
    voice_captured / voice_level /
    voice_user_pending / voice_user /
    voice_reply_part (one reply sentence streamed live) / voice_reply /
    voice_interrupted / voice_error / voice_warning frames, the turn's
    audio as ordinary segment + binary frames under id "voice-<turn>"
    (then its `end` frame), and {"type": "cancel", "id": "voice-<turn>"}
    on barge-in, meaning: stop and drop everything queued for that id
    right now.

On failure: {"type": "error", "id": ..., "message": "..."}
Utterances on one connection are handled in order; the queue is per connection.

Security (B-2): the handshake refuses connections that carry a browser
Origin header (serve origins=[None]) - Godot and test clients send none -
and a `voice_start` `llm_url` is only honoured when it points at a
loopback host, so no remote page can make the backend post the user's
microphone audio or screenshots to its own server.
"""

from __future__ import annotations

import asyncio
import json
import logging
import threading
import urllib.parse

from websockets.asyncio.server import serve
from websockets.exceptions import ConnectionClosed

from .engine import DEFAULT_VOICE, Engine
from .gpu_memory import held_by_port
from .models import FAILED, LOADING, READY, Models
# segment_header/voices_message stay importable from here (existing tests
# and callers); they live in stream.py now.
from . import check
from . import llm as llm_module
from . import mic as mic_module
from .capture import WEBCAM, FrameCapture, list_cameras
from .preview import PREVIEW_FPS, PreviewStreamer
from .shared_window import list_windows
from .tools import read_config
from .stream import (INFERENCE_LOCK, camera_list_message, mic_list_message,
                     segment_header, stream_utterance, voices_message)
from .voice import VoiceSession

log = logging.getLogger("backend.server")

# How often to look for microphones (R-12) and cameras (R-28) that were
# plugged in or out.
MIC_POLL_S = 1.0

# Commands that need the models; answered with an error while there are none.
TALKING = {"speak", "voice_start", "voice_text", "voice_attach"}

# Kokoro's usable speaking-speed range (B-26).
SPEED_MIN, SPEED_MAX = 0.5, 2.0


def parse_speed(value, default: float = 1.0) -> float | None:
    """Client speed -> float clamped to Kokoro's range; None for garbage
    (non-numeric, NaN/inf) so the caller can report it (B-26: a bad value
    used to raise inside the synthesis worker with no error frame)."""
    if value is None:
        return default
    try:
        speed = float(value)
    except (TypeError, ValueError):
        return None
    if speed != speed or speed in (float("inf"), float("-inf")):
        return None
    clamped = min(SPEED_MAX, max(SPEED_MIN, speed))
    if clamped != speed:
        log.warning("speed %.2f clamped to %.2f", speed, clamped)
    return clamped


class FrameSink:
    """Single ordered writer for one connection.

    All frames (control JSON and binary audio) go through one queue so a
    worker thread's voice frames can never interleave badly with the async
    handler's replies; `send_json`/`send_bytes` are thread-safe.
    """

    def __init__(self, websocket) -> None:
        self._ws = websocket
        self._loop = asyncio.get_running_loop()
        self._q: asyncio.Queue = asyncio.Queue()

    def send_json(self, payload: dict) -> None:
        self._emit(json.dumps(payload))

    def send_bytes(self, data: bytes) -> None:
        self._emit(data)

    def _emit(self, frame) -> None:
        try:
            self._loop.call_soon_threadsafe(self._q.put_nowait, frame)
        except RuntimeError:  # loop already closed (client gone)
            pass

    async def run(self) -> None:
        while True:
            frame = await self._q.get()
            if frame is None:
                return
            await self._ws.send(frame)

    def close(self) -> None:
        self._emit(None)

    def pending(self) -> int:
        """Frames waiting to go out (backpressure for the preview stream)."""
        return self._q.qsize()


async def speak(sink: FrameSink, cmd: dict, engine: Engine,
                face=None) -> None:
    utterance_id = str(cmd.get("id", ""))
    text = cmd.get("text", "").strip()
    if not text:
        sink.send_json({"type": "error", "id": utterance_id,
                        "message": "empty text"})
        return
    voice = engine.first_voice(str(cmd.get("voice", DEFAULT_VOICE)))
    speed = parse_speed(cmd.get("speed"))
    if speed is None:
        log.warning("speak id=%s: invalid speed %r", utterance_id,
                    cmd.get("speed"))
        sink.send_json({"type": "error", "id": utterance_id,
                        "message": f"invalid speed {cmd.get('speed')!r}"})
        return
    # lang absent -> engine.stream derives it from the voice id (B-12);
    # an explicit value still pins the phonemizer.
    lang = cmd.get("lang")
    lang = str(lang) if lang is not None else None
    loop = asyncio.get_running_loop()
    log.info("speak id=%s voice=%s speed=%.2f lang=%s text=%r",
             utterance_id, voice, speed, lang or "auto", text[:120])

    def synthesize() -> tuple[int, float]:
        with INFERENCE_LOCK:
            return stream_utterance(sink.send_json, sink.send_bytes, engine,
                                    utterance_id, text, voice, speed, lang,
                                    face=face)

    try:
        segments, audio_seconds = await loop.run_in_executor(None, synthesize)
    except Exception as exc:  # keep full details in the log
        log.exception("synthesis failed id=%s", utterance_id)
        sink.send_json({"type": "error", "id": utterance_id,
                        "message": f"synthesis failed: {exc}"})
        return
    sink.send_json({"type": "end", "id": utterance_id, "segments": segments,
                    "audio_seconds": round(audio_seconds, 3)})
    if face is not None:
        face.finish(sink.send_json, utterance_id)
    log.info("utterance %s streamed: %d segments, %.2fs audio",
             utterance_id, segments, audio_seconds)


def _safe_llm_url(value) -> str:
    """Validate a client-supplied llm_url (B-2). The backend posts microphone
    audio and screenshots to it, so only a loopback llama-server is accepted;
    a hostile client (a web page can reach the localhost port) must not be
    able to redirect the user's audio/screenshots to its own server. Junk or
    a non-loopback host falls back to the default with a loud log line."""
    default = "http://127.0.0.1:8080"
    url = str(value or "").strip()
    if not url:
        return default
    parsed = urllib.parse.urlsplit(url)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in ("http", "https") or host not in (
            "127.0.0.1", "localhost", "::1"):
        log.warning("refusing client llm_url %r: only a loopback "
                    "llama-server is allowed; using %s", url, default)
        return default
    return url


def _dict(cmd: dict, key: str) -> dict | None:
    return cmd[key] if isinstance(cmd.get(key), dict) else None


def start_voice(sink: FrameSink, cmd: dict, engine: Engine,
                session: VoiceSession | None = None,
                capture=None, stt=None, vad=None, face=None,
                tools=None) -> VoiceSession:
    """Create or re-use this connection's conversation session.

    `voice_start` carries the settings-UI options and, since R-18, a `mic`
    flag: `mic: true` (the default, sent while the user is not muted) also opens the microphone/VAD, `mic: false` only keeps the turn
    pipeline alive so typed conversation turns work with the mic closed. A
    live session is re-used (its conversation history survives toggling the
    mic); failures are reported to the client as a voice_error frame and the
    session is returned for whatever it can still do.

    `capture` is the connection's shared FrameCapture (R-21): the session and
    the live-preview stream must use ONE camera handle and one DPI-aware
    desktop path, so the server owns the object and hands it to both.
    """
    want_mic = bool(cmd.get("mic", True))
    vision = _dict(cmd, "vision")
    speed = parse_speed(cmd.get("speed"))
    if speed is None:
        # Never fail the whole conversation over one bad option (B-26).
        log.warning("voice_start: invalid speed %r, using 1.0", cmd.get("speed"))
        sink.send_json({"type": "voice_warning",
                        "message": f"invalid speed {cmd.get('speed')!r}, using 1.0"})
        speed = 1.0
    if session is None:
        session = VoiceSession(
            engine, sink,
            llm_url=_safe_llm_url(cmd.get("llm_url",
                                          "http://127.0.0.1:8080")),
            # empty strings from the settings UI mean "use the default"
            voice=cmd.get("voice") or None, device=cmd.get("device") or None,
            system_prompt=cmd.get("system_prompt") or None,
            avatar_name=cmd.get("avatar_name"),
            sampling=cmd.get("sampling"), vad_opts=cmd.get("vad"),
            vision=vision, capture=capture, speed=speed, stt=stt,
            context=_dict(cmd, "context"),
            user_language=cmd.get("user_language") or "",
            avatar_language=cmd.get("avatar_language") or "",
            wake=cmd.get("wake") is True, echo=_dict(cmd, "echo"),
            vad_model=vad.fork() if vad is not None else None, face=face,
            tools=tools)
    else:
        session.apply_options(
            voice=cmd.get("voice") or None, device=cmd.get("device"),
            system_prompt=cmd.get("system_prompt"),
            avatar_name=cmd.get("avatar_name"),
            sampling=cmd.get("sampling"), vad_opts=cmd.get("vad"),
            vision=vision, speed=speed, context=_dict(cmd, "context"),
            user_language=cmd.get("user_language"),
            avatar_language=cmd.get("avatar_language"), wake=cmd.get("wake"),
            echo=_dict(cmd, "echo"))
    try:
        session.start(mic=want_mic)
    except Exception as exc:
        log.exception("voice_start failed (mic=%s)", want_mic)
        sink.send_json({"type": "voice_error", "message": str(exc)})
        if want_mic:
            # Typed turns do not need the microphone (R-18): one that does
            # not open must not leave the text box dead.
            session.start(mic=False)
    return session


def reload_mics(sink: FrameSink, session: VoiceSession | None) -> bool:
    """Look at the microphones again after one was connected, removed or made
    the default (R-12), and move an open microphone along. True when the list
    was reloaded."""
    if not mic_module.devices_changed():
        return False
    reopen = session is not None and session.mic_on
    if mic_module.streams_open() > (1 if reopen else 0):
        return False   # another connection is listening: try again later
    if reopen:
        session.stop_mic()
    try:
        return mic_module.reload_devices()
    finally:
        if reopen:
            try:
                session.start_mic()
            except Exception as exc:
                log.exception("the microphone did not open again")
                sink.send_json({"type": "voice_error", "message": str(exc)})


def decode_attachment(cmd: dict, sink: FrameSink):
    """Decode an optional base64 "image" field (R-20 dropped files, R-18
    attachments). Returns (image_or_None, ok) and reports failures."""
    b64 = cmd.get("image")
    if not b64:
        return None, True
    try:
        image = llm_module.image_from_b64(str(b64))
    except Exception as exc:
        log.exception("attached image decode failed")
        sink.send_json({"type": "voice_error",
                        "message": f"could not decode attached image: {exc}"})
        return None, False
    log.info("attached image %dx%d", image.shape[1], image.shape[0])
    return image, True


async def handler(websocket, models: Models) -> None:
    peer = getattr(websocket, "remote_address", None)
    log.info("client connected: %s", peer)
    sink = FrameSink(websocket)
    writer = asyncio.create_task(sink.run())
    session: VoiceSession | None = None
    # Utterances are synthesized in a dedicated worker fed by a per-connection
    # queue: awaiting `speak` inside the read loop blocked
    # voice_stop / voice_played / voice_timing / ping until synthesis ended,
    # so the latency trace could not be completed mid-turn. The queue keeps
    # utterances in order.
    speak_q: asyncio.Queue = asyncio.Queue()

    async def speak_worker() -> None:
        while True:
            cmd = await speak_q.get()
            try:
                await speak(sink, cmd, models.engine, models.face)
            except Exception:  # never kill the worker on one bad utterance
                log.exception("speak worker: synthesis failed id=%s",
                              cmd.get("id"))

    speak_task = asyncio.create_task(speak_worker())
    loop = asyncio.get_running_loop()

    async def off_loop(fn, *args):
        """B-15: run a blocking call (PortAudio enumeration, session
        start/stop with its llama /health probes and VAD model load, image
        decode) on a worker thread. Awaiting it keeps this connection's
        commands in order while the event loop stays free to flush queued
        audio/preview frames and answer websocket pings."""
        return await loop.run_in_executor(None, fn, *args)

    # The device watch runs beside the commands: one of them at a time
    # touches the microphone.
    mic_gate = threading.Lock()

    async def with_mic(fn, *args):
        def gated():
            with mic_gate:
                return fn(*args)
        return await off_loop(gated)

    async def watch_mics() -> None:
        """Tell the client when a microphone was plugged in or out (R-12).
        Acts once the list held still for a poll: a connecting Bluetooth
        headset changes it several times."""
        before = None
        while True:
            await asyncio.sleep(MIC_POLL_S)
            try:
                now = await off_loop(mic_module.windows_inputs)
                settled, before = now == before, now
                if settled and await with_mic(
                        lambda: reload_mics(sink, session)):
                    sink.send_json(mic_list_message(
                        await off_loop(mic_module.list_input_devices)))
            except Exception:
                log.exception("microphone watch failed")

    async def send_cameras() -> None:
        try:
            cameras = await off_loop(list_cameras)
        except Exception:
            log.exception("the cameras cannot be listed")
            cameras = []
        log.info("cameras: %s", cameras)
        sink.send_json(camera_list_message(cameras))

    async def watch_cameras() -> None:
        """The same for cameras (R-28)."""
        try:
            before = await off_loop(list_cameras)
            while True:
                await asyncio.sleep(MIC_POLL_S)
                now = await off_loop(list_cameras)
                if now != before:
                    before = now
                    await send_cameras()
        except Exception:   # it would fail again at every poll
            log.exception("camera watch stopped")

    mic_watch = asyncio.create_task(watch_mics())
    camera_watch = asyncio.create_task(watch_cameras())
    # Vision settings seen before a session exists (R-18): kept so the next
    # voice_start creates the session with them.
    vision_opts: dict = {}
    # One capture object per connection (R-21): the turn capture and the live
    # preview share it, so a webcam handle is never opened twice and the
    # desktop region stays described in one place.
    frame_capture = FrameCapture()
    preview: PreviewStreamer | None = None   # of the camera
    preview_fps = PREVIEW_FPS

    def set_preview(on: bool, fps=None) -> None:
        nonlocal preview, preview_fps
        if on:
            if fps is not None:
                preview_fps = fps
            if preview is None:
                preview = PreviewStreamer(
                    frame_capture, sink.send_json, WEBCAM,
                    pending=sink.pending, fps=preview_fps)
            preview.set_fps(preview_fps)
            preview.start()
        elif preview is not None:
            preview.stop()
            preview = None

    async def load_models() -> None:
        if models.state != READY:
            sink.send_json({"type": "models", "state": LOADING})
        try:
            await off_loop(models.load)
        except Exception as exc:
            log.exception("loading the models failed")
            sink.send_json({"type": "models", "state": FAILED,
                            "message": str(exc)})
        else:
            sink.send_json({"type": "models", "state": READY})

    async def set_stt(opts: dict) -> None:
        try:
            await off_loop(models.set_stt, opts)
        except Exception as exc:
            log.exception("speech-to-text settings failed: %s", opts)
            sink.send_json({"type": "voice_warning", "message":
                            f"speech-to-text could not be changed: {exc}"})
        if models.state == READY:
            send_places()

    def send_places(**more) -> None:
        places = models.places()
        log.info("models run on: %s %s", places, more)
        sink.send_json({"type": "places", **places, **more})

    async def find_places(port) -> None:
        """Beside the commands: reading the counters takes a moment."""
        send_places(llm_bytes=await off_loop(held_by_port, port))

    async def check_models(port) -> None:
        speech = "the models are not loaded"
        if models.state == READY:
            speech = await off_loop(check.speech, models.engine, models.stt,
                                    models.vad)
        llm = await off_loop(check.language_model,
                             f"http://127.0.0.1:{int(port or 8080)}")
        sink.send_json({"type": "checked", "speech": speech, "llm": llm})

    async def set_stt_after(before: asyncio.Task | None, opts: dict) -> None:
        if before is not None:
            await before   # the last one sent wins
        await set_stt(opts)

    def send_tools() -> None:
        sink.send_json({"type": "tools", "servers": models.tools.status()})

    unlisten = models.tools.listen(send_tools)
    loading: asyncio.Task | None = None
    changing: asyncio.Task | None = None   # speech-to-text
    checking: asyncio.Task | None = None   # R-38
    finding: asyncio.Task | None = None    # where the models run

    def close_all() -> None:
        # Preview first: it must stop grabbing before the session releases
        # the shared camera (R-21). Joins threads (up to 3 s each).
        set_preview(False)
        frame_capture.hand_over()   # the app's next page goes on with it
        if session is not None:
            session.stop()

    try:
        async for message in websocket:
            if isinstance(message, (bytes, bytearray)):
                sink.send_json({"type": "error", "id": "",
                                "message": "control frames must be text"})
                continue
            try:
                cmd = json.loads(message)
            except json.JSONDecodeError as exc:
                sink.send_json({"type": "error", "id": "",
                                "message": f"bad json: {exc}"})
                continue
            if not isinstance(cmd, dict):
                sink.send_json({"type": "error", "id": "",
                                "message": "control frames must be objects"})
                continue
            cmd_type = cmd.get("type")
            if cmd_type in TALKING and models.state != READY:
                # voice_start comes with every connection, the Setup page's
                # too: no error then.
                if cmd_type != "voice_start":
                    sink.send_json({
                        "type": "error" if cmd_type == "speak"
                        else "voice_error", "id": str(cmd.get("id", "")),
                        "message": "the models are not loaded"})
            elif cmd_type == "load":
                if loading is None or loading.done():
                    loading = asyncio.create_task(load_models())
            elif cmd_type == "stt":
                if models.state in (LOADING, READY):
                    # beside the commands: loading it again takes seconds
                    changing = asyncio.create_task(
                        set_stt_after(changing, cmd))
                else:
                    await set_stt(cmd)   # a "load" may be next
            elif cmd_type == "check":
                if checking is None or checking.done():
                    checking = asyncio.create_task(
                        check_models(cmd.get("llm_port")))
            elif cmd_type == "tools":
                models.tools.configure(read_config(cmd))
                send_tools()   # also when nothing changed: a new page asks
            elif cmd_type == "places":
                if finding is None or finding.done():
                    finding = asyncio.create_task(
                        find_places(cmd.get("llm_port")))
            elif cmd_type == "speak":
                speak_q.put_nowait(cmd)
            elif cmd_type == "voices":
                sink.send_json(voices_message(await off_loop(models.voices)))
            elif cmd_type == "mics":
                await with_mic(reload_mics, sink, session)
                devices = await off_loop(mic_module.list_input_devices)
                sink.send_json(mic_list_message(devices))
            elif cmd_type == "windows":
                try:
                    windows = await off_loop(
                        list_windows, int(cmd.get("skip_pid") or 0))
                except Exception:
                    log.exception("the windows cannot be listed")
                    windows = []
                sink.send_json({"type": "windows", "list": windows})
            elif cmd_type == "cameras":
                await send_cameras()
            elif cmd_type == "voice_start":
                # R-18: one conversation session per connection; the frame
                # only opens/closes the microphone through its "mic" flag.
                cmd.setdefault("vision", vision_opts)
                session = await with_mic(lambda: start_voice(
                    sink, cmd, models.engine, session=session,
                    capture=frame_capture, stt=models.stt,
                    vad=models.vad, face=models.face, tools=models.tools))
            elif cmd_type == "voice_stop":
                # Closes the microphone only: the conversation (and its
                # history) stays alive for typed turns (R-18).
                if session is not None:
                    await with_mic(session.stop_mic)
            elif cmd_type == "voice_cancel":
                # B-9: the call ended mid-turn - drop the
                # queued/thinking/speaking turn so it cannot still speak.
                # Same machinery as a spoken barge-in (session.cancel()).
                log.info("voice_cancel received (session=%s)",
                         "live" if session is not None else "none")
                if session is not None:
                    session.cancel()
            elif cmd_type == "voice_prepare":
                if session is not None:
                    session.prepare()
            elif cmd_type == "voice_text":
                # Optional "image": base64-encoded image file attached to
                # the typed message (R-20); decoded here, passed to the LLM.
                image, ok = await off_loop(decode_attachment, cmd, sink)
                if not ok:
                    continue
                if session is None:
                    # A typed turn before any voice_start still goes to the
                    # model (R-18): create the session without the mic, with
                    # the backend's own defaults.
                    log.info("voice_text without a session: starting the "
                             "conversation with the microphone closed")
                    session = await off_loop(lambda: start_voice(
                        sink, {"mic": False}, models.engine,
                        capture=frame_capture, stt=models.stt,
                        vad=models.vad, face=models.face, tools=models.tools))
                # off the loop: it may take a picture with the webcam
                if not await off_loop(session.submit_text,
                                      str(cmd.get("text", "")), image):
                    sink.send_json({"type": "voice_error", "message":
                                    "conversation is not running (is the "
                                    "LLM server up?)"})
            elif cmd_type == "vision":
                # R-18: the vision settings changed while the conversation
                # runs - the next picture uses them.
                opts = cmd.get("vision")
                if isinstance(opts, dict):
                    vision_opts = {**vision_opts, **opts}
                    if session is not None:
                        # off the loop: leaving the webcam waits for the
                        # frame another thread is still reading
                        await off_loop(session.set_vision, opts)
                    else:
                        # No session yet, but the preview may already be
                        # running on this capture object (R-21).
                        await off_loop(frame_capture.set_options, opts)
                    log.info("vision settings updated: %s (%s)",
                             vision_opts,
                             "live session" if session is not None
                             else "saved for the next voice_start")
            elif cmd_type == "preview":
                # R-21: the game's live preview panel on/off (and rate).
                await off_loop(set_preview, bool(cmd.get("on", True)),
                               cmd.get("fps"))
            elif cmd_type == "voice_attach":
                # R-18: an image the user dropped overrides the automatic
                # desktop/webcam capture for exactly the next turn.
                if cmd.get("image") == "":
                    if session is not None:
                        session.attach_image(None)
                    continue
                if not cmd.get("image"):
                    sink.send_json({"type": "voice_error",
                                    "message": "voice_attach without an image"})
                    continue
                image, ok = await off_loop(decode_attachment, cmd, sink)
                if not ok or image is None:
                    continue
                if session is None:
                    # The image may be needed by the very next (spoken)
                    # turn, so make sure a conversation exists to hold it.
                    session = await off_loop(lambda: start_voice(
                        sink, {"mic": False}, models.engine,
                        capture=frame_capture, stt=models.stt,
                        vad=models.vad, face=models.face, tools=models.tools))
                session.attach_image(image)
            elif cmd_type == "voice_played":
                if session is not None:
                    session.playback_finished(str(cmd.get("id", "")))
            elif cmd_type == "voice_timing":
                if session is not None:
                    session.record_client_timing(cmd)
            elif cmd_type == "ping":
                sink.send_json({"type": "pong"})
            else:
                sink.send_json({"type": "error",
                                "id": str(cmd.get("id", "")),
                                "message": f"unknown type {cmd_type!r}"})
    except ConnectionClosed:
        log.info("client disconnected: %s", peer)
    finally:
        unlisten()
        speak_task.cancel()
        mic_watch.cancel()
        camera_watch.cancel()
        try:
            await with_mic(close_all)
        except asyncio.CancelledError:     # server shutting down
            close_all()
            raise
        sink.close()
        try:
            await asyncio.wait_for(writer, timeout=2.0)
        except (asyncio.TimeoutError, asyncio.CancelledError, ConnectionClosed):
            writer.cancel()


def serve_kwargs() -> dict:
    """Shared serve() options (run_server + tests). `origins=[None]` is the
    B-2 guard: browsers always send an Origin header, and any web page the
    user visits could otherwise open a websocket to this localhost port and
    drive the microphone/desktop capture. Only clients that send NO Origin
    (Godot, test scripts) are accepted."""
    return {
        "max_size": 2**22,
        "compression": None,  # audio frames must not pass through deflate
        "origins": [None],
    }


async def run_server(models: Models, host: str, port: int) -> None:
    async with serve(lambda ws: handler(ws, models), host, port,
                     **serve_kwargs()) as server:
        log.info("listening on ws://%s:%d", host, port)
        try:
            await server.serve_forever()
        finally:
            await asyncio.to_thread(models.tools.close)
