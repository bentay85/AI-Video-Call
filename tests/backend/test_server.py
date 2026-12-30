"""Server-level tests for the frame sink, the typed `speak` path and the
voice command wiring (R-12) - no model, no GPU, no audio hardware."""
from __future__ import annotations

import asyncio
import json

import pytest

from src.models import Models
from src.server import FrameSink, speak, start_voice
from src.voice import VoiceSession

from test_voice import FakeEngine, FakeSink


class FakeWs:
    def __init__(self):
        self.sent = []

    async def send(self, frame):
        self.sent.append(frame)


class FakeWsMessages(FakeWs):
    """Fake websocket that replays text messages, for handler-level tests."""
    def __init__(self, messages):
        super().__init__()
        self.remote_address = ("127.0.0.1", 1234)
        self._messages = iter(messages)

    def __aiter__(self):
        return self

    async def __anext__(self):
        try:
            return next(self._messages)
        except StopIteration:
            raise StopAsyncIteration


def test_handler_mics_command():
    """The 'mics' command answers with the device catalog frame (R-12)."""
    from src.server import handler
    ws = FakeWsMessages([json.dumps({"type": "mics"})])
    asyncio.run(handler(ws, Models(None)))  # the mics path never touches the engine
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    mics = next(m for m in frames if m["type"] == "mics")
    assert isinstance(mics["list"], list)
    for d in mics["list"]:
        assert {"index", "name", "default"} <= set(d)


def test_handler_voice_timing_reaches_session(monkeypatch):
    """'voice_timing' frames are passed to the session's latency recorder;
    with no voice session they are ignored, not an error."""
    from src.server import handler
    import src.server as server

    class SpySession:
        def __init__(self):
            self.timing = []

        def stop(self):
            pass

        def record_client_timing(self, cmd):
            self.timing.append(cmd)

    spy = SpySession()
    monkeypatch.setattr(server, "start_voice",
                        lambda sink, cmd, engine, session=None, capture=None, stt=None, vad=None, face=None, tools=None:
                        spy)
    timing = {"type": "voice_timing", "id": "voice-1", "pcm_rx_ms": 1,
              "play_ms": 2, "output_latency_ms": 40.0}
    ws = FakeWsMessages([json.dumps({"type": "voice_start"}),
                         json.dumps(timing)])
    asyncio.run(handler(ws, Models(None)))
    assert spy.timing == [timing]
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    assert not [f for f in frames if f["type"] == "error"]


def test_handler_answers_ping_while_speaking():
    """Synthesis must not block the read loop. While a speak
    is stuck in synthesis (executor thread), a ping is still answered and
    the speak later completes with its own end frame."""
    import threading

    from src.server import handler

    entered = threading.Event()
    release = threading.Event()

    class BlockingEngine(FakeEngine):
        def stream(self, text, voice, speed=1.0, lang=None):
            entered.set()
            assert release.wait(timeout=5.0), "gate never released"
            return super().stream(text, voice, speed, lang)

    class SlowWs(FakeWsMessages):
        """Small delay per message: gives the speak worker tasks their
        chance to start, the way real network gaps do."""
        async def __anext__(self):
            await asyncio.sleep(0.02)
            return await super().__anext__()

    async def run():
        async def releaser():
            await asyncio.sleep(0.3)  # after ping is long since answered
            release.set()
        ws = SlowWs([json.dumps({"type": "speak", "id": "u1",
                                 "text": "hello world"}),
                     json.dumps({"type": "ping"})])
        gate = asyncio.create_task(releaser())
        await handler(ws, Models(BlockingEngine()))
        await gate
        return ws.sent

    sent = asyncio.run(run())
    assert entered.is_set(), "speak worker never reached synthesis"
    frames = [json.loads(s) for s in sent if isinstance(s, str)]
    types = [f["type"] for f in frames]
    assert "pong" in types, "ping not answered during synthesis"
    # The fake connection ends right after the messages, and the handler
    # cancels the still-synthesizing speak then (correct for a dropped
    # client); with a live connection the worker would finish on its own.


def test_speak_streams_frames_through_the_sink():
    async def run():
        ws = FakeWs()
        sink = FrameSink(ws)
        writer = asyncio.create_task(sink.run())
        await speak(sink, {"id": "u1", "text": "hello world",
                           "voice": "am_adam"}, FakeEngine())
        sink.close()
        await asyncio.wait_for(writer, timeout=2.0)
        return ws.sent

    sent = asyncio.run(run())
    assert isinstance(sent[0], str) and '"type": "segment"' in sent[0]
    assert isinstance(sent[1], (bytes, bytearray))  # audio right after header
    assert isinstance(sent[-1], str) and '"type": "end"' in sent[-1]
    import json
    end = json.loads(sent[-1])
    assert end["id"] == "u1" and end["segments"] == 1


def test_speak_lang_is_optional():
    """B-12: the server must not hard-code en-us. Without a lang the
    engine gets None (it derives the phonemizer language from the
    voice); an explicit lang still pins it."""
    class SpyEngine(FakeEngine):
        def __init__(self):
            super().__init__()
            self.raw_lang = "unset"

        def stream(self, text, voice, speed=1.0, lang=None):
            self.raw_lang = lang
            return super().stream(text, voice, speed, lang)

    async def run(cmd) -> str:
        ws = FakeWs()
        sink = FrameSink(ws)
        writer = asyncio.create_task(sink.run())
        eng = SpyEngine()
        await speak(sink, cmd, eng)
        sink.close()
        await writer
        return eng.raw_lang

    got = asyncio.run(run({"id": "u1", "text": "hi", "voice": "jf_alpha"}))
    assert got is None, f"expected auto lang, got {got!r}"
    got = asyncio.run(run({"id": "u1", "text": "hi", "lang": "fr-fr"}))
    assert got == "fr-fr"


def test_speak_empty_text_errors():
    import json

    async def run():
        ws = FakeWs()
        sink = FrameSink(ws)
        writer = asyncio.create_task(sink.run())
        await speak(sink, {"id": "u1", "text": "   "}, FakeEngine())
        sink.close()
        await writer
        return ws.sent

    sent = asyncio.run(run())
    assert json.loads(sent[0])["message"] == "empty text"


def test_start_voice_reports_unreachable_llm():
    """No llama-server on that port: the client gets a voice_error frame and
    the microphone is never opened. Typed turns stay possible (R-18): the
    LLM may only be loading still, and a dead one fails the turn itself."""
    sink = FakeSink()
    session = start_voice(sink, {"llm_url": "http://127.0.0.1:1"},
                          FakeEngine())
    assert session is not None
    assert session._mic_on is False
    assert session._vad_model is None    # the VAD was never even loaded
    frames, blobs = sink.frames()
    assert frames[-1]["type"] == "voice_error"
    assert "127.0.0.1:1" in frames[-1]["message"]
    try:
        assert session.submit_text("hello") is True
    finally:
        session.stop()


def test_handler_typed_turn_starts_a_micless_session():
    """R-18: a typed turn before any voice_start still reaches the model -
    the handler creates the conversation session with the mic closed."""
    from src.server import handler
    import src.server as server

    holder = {}

    class SpySession:
        def __init__(self, engine, sink, **kw):
            holder["opts"] = kw
            holder["session"] = self
            self.started = []
            self.turns = []

        def start(self, mic=True):
            self.started.append(mic)

        def apply_options(self, **kw):
            pass

        def submit_text(self, text, image=None):
            self.turns.append(text)
            return True

        def stop(self):
            pass

    server.VoiceSession = SpySession
    try:
        ws = FakeWsMessages([json.dumps({"type": "voice_text",
                                         "text": "what do I see?"})])
        asyncio.run(handler(ws, Models(FakeEngine())))
    finally:
        server.VoiceSession = VoiceSession
    session = holder["session"]
    assert session.started == [False], "mic must stay closed for a typed turn"
    assert session.turns == ["what do I see?"]
    assert holder["opts"]["llm_url"] == "http://127.0.0.1:8080"
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    assert not [f for f in frames if f["type"] == "voice_error"]


def test_handler_voice_stop_keeps_the_conversation():
    """R-18: voice_stop closes the microphone only; the same session keeps
    serving the typed turns and the conversation history."""
    from src.server import handler
    import src.server as server

    class SpySession:
        def __init__(self, engine, sink, **kw):
            self.mic_starts = []
            self.mic_stops = 0
            self.turns = []

        def start(self, mic=True):
            self.mic_starts.append(mic)

        def apply_options(self, **kw):
            pass

        def stop_mic(self):
            self.mic_stops += 1

        def submit_text(self, text, image=None):
            self.turns.append(text)
            return True

        def stop(self):
            pass

    holder = {}
    real_init = SpySession

    def factory(engine, sink, **kw):
        s = real_init(engine, sink, **kw)
        holder["s"] = s
        return s

    server.VoiceSession = factory
    try:
        ws = FakeWsMessages([
            json.dumps({"type": "voice_start", "mic": True}),
            json.dumps({"type": "voice_stop"}),
            json.dumps({"type": "voice_text", "text": "still here"})])
        asyncio.run(handler(ws, Models(FakeEngine())))
    finally:
        server.VoiceSession = VoiceSession
    s = holder["s"]
    assert s.mic_starts == [True]     # one session, mic opened on request
    assert s.mic_stops == 1
    assert s.turns == ["still here"]  # and it kept working after voice_stop


def test_handler_voice_cancel_reaches_the_session(monkeypatch):
    """B-9: a voice_cancel frame must cancel the live session's turn (Stop
    pressed / avatar switched mid-turn); with no session it is ignored, not
    an error."""
    from src.server import handler
    import src.server as server

    class SpySession:
        def __init__(self):
            self.cancels = 0

        def stop(self):
            pass

        def cancel(self):
            self.cancels += 1

    spy = SpySession()
    monkeypatch.setattr(server, "start_voice",
                        lambda sink, cmd, engine, session=None, capture=None, stt=None, vad=None, face=None, tools=None:
                        spy)
    ws = FakeWsMessages([
        json.dumps({"type": "voice_start"}),
        json.dumps({"type": "voice_cancel"}),
        json.dumps({"type": "voice_cancel"})])
    asyncio.run(handler(ws, Models(None)))
    assert spy.cancels == 2
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    assert not [f for f in frames if f["type"] == "error"]


def test_handler_voice_prepare(monkeypatch):
    """The client is typing: passed to the session, ignored without one."""
    from src.server import handler
    import src.server as server

    class SpySession:
        prepares = 0

        def stop(self):
            pass

        def prepare(self):
            self.prepares += 1

    spy = SpySession()
    monkeypatch.setattr(server, "start_voice", lambda *a, **kw: spy)
    ws = FakeWsMessages([json.dumps({"type": t}) for t in (
        "voice_prepare", "voice_start", "voice_prepare")])
    asyncio.run(handler(ws, Models(None)))
    assert spy.prepares == 1
    assert not [s for s in ws.sent if isinstance(s, str)
                and json.loads(s)["type"] == "error"]


def test_handler_voice_cancel_without_session_is_harmless():
    """B-9: cancel before any voice_start must not error out the handler."""
    from src.server import handler
    ws = FakeWsMessages([json.dumps({"type": "voice_cancel"}),
                         json.dumps({"type": "ping"})])
    asyncio.run(handler(ws, Models(None)))
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    assert not [f for f in frames if f["type"] == "error"]
    assert any(f["type"] == "pong" for f in frames), "the loop kept reading"


def test_voice_start_maps_options():
    """start_voice passes voice/device/prompt/sampling/vad through."""
    captured = {}

    class Stub:
        def start(self, mic=True):
            pass

        def apply_options(self, **kw):
            pass

    def spy(engine, sink, **kw):
        captured.update(kw)
        return Stub()  # opts-only check

    import src.server as server
    real = server.VoiceSession
    server.VoiceSession = spy
    try:
        sink = FakeSink()
        start_voice(sink, {
            "voice": "af_heart", "device": "Microphone (Realtek)",
            "llm_url": "http://127.0.0.1:8080",
            "system_prompt": "be terse", "avatar_name": "Ada",
            "sampling": {"temperature": 0.2},
            "vad": {"threshold": 0.6}, "speed": 1.25}, FakeEngine())
    finally:
        server.VoiceSession = real
    assert captured["voice"] == "af_heart"
    assert captured["device"] == "Microphone (Realtek)"
    assert captured["llm_url"] == "http://127.0.0.1:8080"
    assert captured["system_prompt"] == "be terse"
    assert captured["avatar_name"] == "Ada"
    assert captured["sampling"] == {"temperature": 0.2}
    assert captured["vad_opts"] == {"threshold": 0.6}
    assert captured["speed"] == 1.25


def test_start_voice_empty_strings_mean_defaults():
    """The settings UI sends "" for "not chosen": must become None so the
    backend defaults apply (an empty device string would otherwise match
    every device name)."""
    captured = {}

    class Stub:
        def start(self, mic=True):
            pass

        def apply_options(self, **kw):
            pass

    def spy(engine, sink, **kw):
        captured.update(kw)
        return Stub()

    import src.server as server
    real = server.VoiceSession
    server.VoiceSession = spy
    try:
        start_voice(FakeSink(), {"voice": "", "device": "",
                                 "system_prompt": ""}, FakeEngine())
    finally:
        server.VoiceSession = real
    assert captured["voice"] is None
    assert captured["device"] is None
    assert captured["system_prompt"] is None


def test_voice_start_reapplies_options_to_a_live_session():
    """R-18: a second voice_start (the mic toggle) updates the settings of
    the running session instead of replacing it, so the conversation
    history survives; `mic: false` leaves the microphone closed."""
    import src.server as server

    real = server.VoiceSession

    class Stub:
        def __init__(self):
            self.applied = []
            self.started = []

        def start(self, mic=True):
            self.started.append(mic)

        def apply_options(self, **kw):
            self.applied.append(kw)

    stub = Stub()
    server.VoiceSession = lambda *a, **kw: stub
    try:
        sink = FakeSink()
        first = start_voice(sink, {"voice": "am_adam", "mic": False},
                            FakeEngine())
        second = start_voice(sink, {"voice": "af_heart", "mic": True,
                                    "sampling": {"temperature": 0.4}},
                             FakeEngine(), session=first)
    finally:
        server.VoiceSession = real
    assert second is first
    assert stub.started == [False, True]     # mic closed, then opened
    assert stub.applied and stub.applied[-1]["voice"] == "af_heart"
    assert stub.applied[-1]["sampling"] == {"temperature": 0.4}


def test_voice_start_forwards_the_raw_empty_device():
    """B-5: to a live session the raw device value must travel so the
    picker's "" (system default) is distinguishable from "no key"."""
    import src.server as server

    real = server.VoiceSession

    class Stub:
        def __init__(self):
            self.applied = []

        def start(self, mic=True):
            pass

        def apply_options(self, **kw):
            self.applied.append(kw)

    stub = Stub()
    server.VoiceSession = lambda *a, **kw: stub
    try:
        first = start_voice(FakeSink(), {"mic": False,
                                         "device": "Mic A"}, FakeEngine())
        start_voice(FakeSink(), {"mic": False, "device": ""}, FakeEngine(),
                    session=first)
        assert stub.applied[-1]["device"] == ""
        start_voice(FakeSink(), {"mic": False}, FakeEngine(), session=first)
        assert stub.applied[-1]["device"] is None
    finally:
        server.VoiceSession = real


def test_mic_list_message_shape():
    from src.mic import InputDevice
    from src.stream import mic_list_message
    msg = mic_list_message([InputDevice(0, "Mic A", True),
                            InputDevice(3, "Mic B", False)])
    assert msg["type"] == "mics"
    assert msg["list"] == [
        {"index": 0, "name": "Mic A", "default": True},
        {"index": 3, "name": "Mic B", "default": False}]


# ------------------------------------------------------------ security (B-2)

def test_browser_origin_connections_are_refused():
    """Any web page the user visits could otherwise open a websocket to the
    localhost backend and drive the microphone/desktop capture. The server
    must refuse connections that carry an Origin header (all browsers send
    one) and still accept Origin-less clients (Godot, tests)."""
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    from src.server import handler, serve_kwargs

    async def run():
        async with serve(lambda ws: handler(ws, Models(FakeEngine())),
                         "127.0.0.1", 0, **serve_kwargs()) as srv:
            port = srv.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}") as ws:
                await ws.send(json.dumps({"type": "ping"}))
                pong = json.loads(await ws.recv())
            refused = None
            try:
                async with connect(f"ws://127.0.0.1:{port}",
                                   origin="https://evil.example"):
                    refused = "accepted"      # must never happen
            except Exception as exc:
                refused = str(exc)
            return pong, refused

    pong, refused = asyncio.run(run())
    assert pong["type"] == "pong", "Origin-less client must still work"
    assert refused != "accepted" and "403" in refused, (
        f"browser Origin not refused: {refused}")


def test_voice_start_llm_url_must_be_loopback():
    """B-2: the backend posts microphone audio and screenshots to llm_url;
    a client pointing it at its own server must be ignored (default used)."""
    captured = {}

    class Stub:
        def start(self, mic=True):
            pass

    def spy(engine, sink, **kw):
        captured.update(kw)
        return Stub()

    import src.server as server
    real = server.VoiceSession
    server.VoiceSession = spy
    try:
        start_voice(FakeSink(), {"llm_url": "http://evil.example:8080",
                                 "mic": False}, FakeEngine())
        assert captured["llm_url"] == "http://127.0.0.1:8080"
        start_voice(FakeSink(), {"llm_url": "http://localhost:8080",
                                 "mic": False}, FakeEngine())
        assert captured["llm_url"] == "http://localhost:8080"
        start_voice(FakeSink(), {"llm_url": "file:///x", "mic": False},
                    FakeEngine())
        assert captured["llm_url"] == "http://127.0.0.1:8080"
    finally:
        server.VoiceSession = real


# --------------------------------------------------- R-18 vision frames

def _png_b64(size=(6, 4)) -> str:
    """A tiny real PNG as base64, like the attachment the UI ships."""
    import base64
    import io

    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", size, (1, 2, 3)).save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


def test_vision_frame_updates_a_running_session():
    """'vision' while the conversation runs: the next end-of-speech capture
    must see the new source, and the values are remembered for the next
    voice_start too."""
    from src.server import handler
    import src.server as server

    holder = {}

    class SpySession:
        def __init__(self, engine, sink, **kw):
            holder["opts"] = kw
            holder["session"] = self
            self.vision = []

        def start(self, mic=True):
            pass

        def apply_options(self, **kw):
            if kw.get("vision"):
                self.vision.append(kw["vision"])

        def set_vision(self, opts):
            self.vision.append(opts)

        def stop(self):
            pass

    server.VoiceSession = SpySession
    try:
        ws = FakeWsMessages([
            json.dumps({"type": "voice_start", "mic": False}),
            json.dumps({"type": "vision", "vision": {"source": "desktop",
                                                     "width": 800}})])
        asyncio.run(handler(ws, Models(FakeEngine())))
    finally:
        server.VoiceSession = VoiceSession
    assert holder["session"].vision[-1] == {"source": "desktop", "width": 800}


def test_vision_frame_before_a_session_is_saved_for_voice_start():
    """Vision settings opened before any conversation: they ride into the
    next voice_start instead of being dropped."""
    from src.server import handler
    import src.server as server

    holder = {}

    class SpySession:
        def __init__(self, engine, sink, **kw):
            holder["opts"] = kw

        def start(self, mic=True):
            pass

        def apply_options(self, **kw):
            pass

        def stop(self):
            pass

    server.VoiceSession = SpySession
    try:
        ws = FakeWsMessages([
            json.dumps({"type": "vision", "vision": {"source": "webcam",
                                                     "camera": 1}}),
            json.dumps({"type": "voice_start", "mic": False})])
        asyncio.run(handler(ws, Models(FakeEngine())))
    finally:
        server.VoiceSession = VoiceSession
    assert holder["opts"]["vision"] == {"source": "webcam", "camera": 1}


def test_voice_attach_reaches_the_session():
    """'voice_attach': the dropped image is decoded and queued so a spoken
    turn can use it (R-18); a bad payload is reported, never fatal."""
    from src.server import handler
    import src.server as server

    holder = {}

    class SpySession:
        def __init__(self, engine, sink, **kw):
            holder["session"] = self
            self.started = []
            self.attached = []

        def start(self, mic=True):
            self.started.append(mic)

        def apply_options(self, **kw):
            pass

        def attach_image(self, image):
            self.attached.append(image)

        def stop(self):
            pass

    server.VoiceSession = SpySession
    try:
        ws = FakeWsMessages([
            json.dumps({"type": "voice_attach", "image": _png_b64((6, 4))}),
            json.dumps({"type": "voice_attach", "image": "not base64!!"}),
            json.dumps({"type": "voice_attach", "image": ""})])
        asyncio.run(handler(ws, Models(FakeEngine())))
    finally:
        server.VoiceSession = VoiceSession
    session = holder["session"]
    assert session.started == [False], "attach opens no microphone"
    assert len(session.attached) == 2
    assert session.attached[1] is None, "an empty image takes it back"
    assert session.attached[0].shape[:2] == (4, 6)
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    errors = [f for f in frames if f["type"] == "voice_error"]
    assert len(errors) == 1 and "decode" in errors[0]["message"]


def test_voice_attach_without_image_reports_an_error():
    from src.server import handler
    ws = FakeWsMessages([json.dumps({"type": "voice_attach"})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    errors = [f for f in frames if f["type"] == "voice_error"]
    assert errors and "without an image" in errors[0]["message"]


# ------------------------------------------------------- live preview (R-21)

class SpyStreamer:
    """Stands in for PreviewStreamer: records start/stop/fps and the capture
    object it was handed."""

    instances: list["SpyStreamer"] = []

    def __init__(self, capture, send, source, pending=None, fps=30.0):
        self.capture = capture
        self.source = source
        self.send = send
        self.pending = pending
        self.fps = float(fps)
        self.starts = 0
        self.stops = 0
        SpyStreamer.instances.append(self)

    def start(self):
        self.starts += 1
        return True

    def stop(self, timeout: float = 2.0):
        self.stops += 1

    def set_fps(self, fps):
        self.fps = float(fps)


def test_preview_command_starts_and_stops_the_stream(monkeypatch):
    """'preview' on/off drives the streamer; a second "on" does not start a
    second thread, and the stream is stopped when the client leaves."""
    from src.server import handler
    import src.server as server

    SpyStreamer.instances = []
    monkeypatch.setattr(server, "PreviewStreamer", SpyStreamer)
    ws = FakeWsMessages([
        json.dumps({"type": "preview", "on": True, "fps": 24}),
        json.dumps({"type": "preview", "on": True}),
        json.dumps({"type": "preview", "on": True, "fps": 12}),
        json.dumps({"type": "preview", "on": False})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    streamer, = SpyStreamer.instances
    assert streamer.source == "webcam"
    assert streamer.starts == 3 and streamer.stops == 1
    assert streamer.fps == 12.0, "a running stream takes the new rate"


def test_preview_and_vision_changes_run_off_the_event_loop(monkeypatch):
    """Both can wait for a camera read in another thread; on the loop that
    stalled the audio frames (backend responsiveness)."""
    import threading
    import src.server as server
    from src.server import handler
    threads = []

    class Streamer(SpyStreamer):
        def stop(self, timeout: float = 2.0):
            threads.append(threading.current_thread())

    class Capture(server.FrameCapture):
        def set_options(self, opts):
            threads.append(threading.current_thread())

        def hand_over(self):
            threads.append(threading.current_thread())

    monkeypatch.setattr(server, "PreviewStreamer", Streamer)
    monkeypatch.setattr(server, "FrameCapture", Capture)
    ws = FakeWsMessages([
        json.dumps({"type": "vision", "vision": {"source": "webcam"}}),
        json.dumps({"type": "preview", "on": True}),
        json.dumps({"type": "preview", "on": False})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    assert len(threads) == 3
    assert threading.main_thread() not in threads


def test_camera_is_opened_once_for_both_pages(monkeypatch):
    """Start Video Call ends one connection with the camera on and opens the
    next: the light must not go off in between."""
    from test_capture import _shared_camera
    from src.server import handler
    made = _shared_camera(monkeypatch, linger=30)

    class Page(FakeWsMessages):
        async def __anext__(self):
            await asyncio.sleep(0.15)   # some pictures of the preview
            return await super().__anext__()

    on = [json.dumps({"type": "vision", "vision": {"source": "webcam",
                                                   "self_view": True}}),
          json.dumps({"type": "preview", "on": True})]
    off = json.dumps({"type": "vision", "vision": {"source": "off",
                                                   "self_view": False}})
    asyncio.run(handler(Page(on), Models(FakeEngine())))
    assert not made[0].device.released
    asyncio.run(handler(Page(on + [off]), Models(FakeEngine())))
    assert len(made) == 1 and made[0]._cv2.opens == 1
    assert made[0].device.released, "switched off in the second one"


def test_non_object_control_frame_does_not_end_the_connection():
    from src.server import handler
    ws = FakeWsMessages(["[1, 2]", json.dumps({"type": "ping"})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    assert [json.loads(s)["type"] for s in ws.sent] == ["error", "pong"]


def test_preview_shares_the_capture_and_the_vision_settings(monkeypatch):
    """One capture object for the session and the preview (R-21): a webcam
    handle is never opened twice, and the preview shows what the model sees -
    including settings that arrived before any conversation."""
    from src.server import handler
    import src.server as server

    SpyStreamer.instances = []
    monkeypatch.setattr(server, "PreviewStreamer", SpyStreamer)
    ws = FakeWsMessages([
        json.dumps({"type": "vision", "vision": {"source": "desktop",
                                                 "width": 800}}),
        json.dumps({"type": "preview", "on": True}),
        json.dumps({"type": "voice_start", "mic": False})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    capture = SpyStreamer.instances[0].capture
    assert capture.source == "desktop" and capture.width == 800


def test_preview_waits_for_fps_until_the_first_frame(monkeypatch):
    """A client that only sends fps first still gets that rate."""
    from src.server import handler
    import src.server as server

    SpyStreamer.instances = []
    monkeypatch.setattr(server, "PreviewStreamer", SpyStreamer)
    ws = FakeWsMessages([
        json.dumps({"type": "preview", "fps": 10}),
        json.dumps({"type": "preview", "on": True})])
    asyncio.run(handler(ws, Models(FakeEngine())))
    assert SpyStreamer.instances[0].fps == 10.0


def test_parse_speed_validates_and_clamps():
    """B-26: speed is validated instead of raising inside the worker."""
    from src.server import parse_speed
    assert parse_speed(None) == 1.0
    assert parse_speed("1.25") == 1.25
    assert parse_speed(9) == 2.0 and parse_speed(0.1) == 0.5
    assert parse_speed("fast") is None
    assert parse_speed(float("nan")) is None
    assert parse_speed([1]) is None


def test_speak_bad_speed_reports_error_frame():
    sink = FakeSink()
    asyncio.run(speak(sink, {"id": "u1", "text": "hello", "speed": "fast"},
                      FakeEngine()))
    err = [m for m in sink.json if m["type"] == "error"]
    assert err and err[0]["id"] == "u1" and "speed" in err[0]["message"]


def test_start_voice_bad_speed_falls_back(monkeypatch):
    """B-26: a garbage speed must not abort voice_start; it warns and uses
    the default."""
    import src.server as server
    captured = {}

    class Spy:
        def __init__(self, *a, **kw):
            captured.update(kw)

        def start(self, mic=True):
            pass

    monkeypatch.setattr(server, "VoiceSession", Spy)
    sink = FakeSink()
    start_voice(sink, {"speed": "fast", "mic": False}, FakeEngine())
    assert captured["speed"] == 1.0
    assert any(m["type"] == "voice_warning" for m in sink.json)


def test_handler_runs_blocking_calls_off_the_event_loop(monkeypatch):
    """B-15: mic enumeration and session start run on a worker thread, so
    the event loop keeps flushing frames and answering pings meanwhile."""
    import threading
    import src.mic as mic_mod
    import src.server as server
    from src.server import handler
    threads = {}

    def fake_devices():
        threads["mics"] = threading.current_thread()
        return []

    class SpySession:
        def stop(self):
            threads["stop"] = threading.current_thread()

    def fake_start(sink, cmd, engine, session=None, capture=None, stt=None, vad=None, face=None, tools=None):
        threads["start"] = threading.current_thread()
        return SpySession()

    monkeypatch.setattr(mic_mod, "list_input_devices", fake_devices)
    monkeypatch.setattr(server, "start_voice", fake_start)
    ws = FakeWsMessages([json.dumps({"type": "mics"}),
                         json.dumps({"type": "voice_start"})])
    asyncio.run(handler(ws, Models(None)))
    main = threading.main_thread()
    assert set(threads) == {"mics", "start", "stop"}
    assert all(t is not main for t in threads.values()), threads


class _MicSession:
    """Just the microphone side of a VoiceSession."""
    def __init__(self, on, broken=False):
        self.mic_on, self.broken, self.log = on, broken, []

    def stop_mic(self):
        self.mic_on = False
        self.log.append("stop")

    def start_mic(self):
        self.log.append("start")
        if self.broken:
            raise RuntimeError("no microphone")
        self.mic_on = True


@pytest.fixture
def changed_mics(monkeypatch):
    import src.mic as mic_mod
    state = {"changed": True, "open": 0, "reloads": 0}

    def reload():
        state["reloads"] += 1
        state["changed"] = False
        return True
    monkeypatch.setattr(mic_mod, "devices_changed", lambda: state["changed"])
    monkeypatch.setattr(mic_mod, "streams_open", lambda: state["open"])
    monkeypatch.setattr(mic_mod, "reload_devices", reload)
    return state


def test_reload_mics_moves_an_open_microphone_along(changed_mics):
    from src.server import reload_mics
    changed_mics["open"] = 1
    session = _MicSession(on=True)
    assert reload_mics(FakeSink(), session)
    assert session.log == ["stop", "start"] and session.mic_on
    assert not reload_mics(FakeSink(), session), "nothing changed since"
    assert changed_mics["reloads"] == 1


def test_reload_mics_leaves_a_muted_microphone_closed(changed_mics):
    from src.server import reload_mics
    session = _MicSession(on=False)
    assert reload_mics(FakeSink(), session)
    assert session.log == []


def test_reload_mics_waits_for_another_connection(changed_mics):
    from src.server import reload_mics
    changed_mics["open"] = 1
    assert not reload_mics(FakeSink(), _MicSession(on=False))
    assert not reload_mics(FakeSink(), None)
    assert changed_mics["reloads"] == 0


def test_reload_mics_reports_a_microphone_that_does_not_open(changed_mics):
    from src.server import reload_mics
    changed_mics["open"] = 1
    sink = FakeSink()
    assert reload_mics(sink, _MicSession(on=True, broken=True))
    assert {"type": "voice_error", "message": "no microphone"} in sink.json


def test_a_headset_connected_later_is_announced(changed_mics, monkeypatch):
    """R-12: nobody asks; the watch sees the change and sends the list."""
    import src.mic as mic_mod
    import src.server as server
    monkeypatch.setattr(server, "MIC_POLL_S", 0.01)
    monkeypatch.setattr(mic_mod, "windows_inputs", lambda: (("Headset",), 0))
    monkeypatch.setattr(mic_mod, "list_input_devices", lambda: [
        mic_mod.InputDevice(3, "Headset (EarFun Air Pro 4)", True)])

    class Idle(FakeWsMessages):
        async def __anext__(self):
            for _ in range(300):
                if self.sent:
                    break
                await asyncio.sleep(0.01)
            raise StopAsyncIteration
    ws = Idle([])
    asyncio.run(server.handler(ws, Models(None)))
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    assert [f["list"][0]["name"] for f in frames if f["type"] == "mics"] \
        == ["Headset (EarFun Air Pro 4)"], "once, not at every poll"


def _cameras_seen(ws):
    return [f["list"] for f in map(json.loads, ws.sent)
            if f["type"] == "cameras"]


def test_handler_cameras_command(monkeypatch):
    """R-28: the Setup page lists the cameras by name."""
    import src.server as server
    monkeypatch.setattr(server, "list_cameras",
                        lambda: [(0, "Front"), (1, "Desk")])
    ws = FakeWsMessages([json.dumps({"type": "cameras"})])
    asyncio.run(server.handler(ws, Models(None)))
    assert _cameras_seen(ws) == [[{"index": 0, "name": "Front"},
                                  {"index": 1, "name": "Desk"}]]


def test_handler_windows_command(monkeypatch):
    """R-27: what can be shared, without the app that asks."""
    import src.server as server
    one = {"id": 7, "name": "Notes", "app": "notepad", "minimised": False}
    asked = []

    def windows(skip_pid):
        asked.append(skip_pid)
        if skip_pid == 0:
            raise OSError("no desktop")
        return [one]
    monkeypatch.setattr(server, "list_windows", windows)
    ws = FakeWsMessages([json.dumps({"type": "windows", "skip_pid": 42}),
                         json.dumps({"type": "windows"})])
    asyncio.run(server.handler(ws, Models(None)))
    assert asked == [42, 0]
    assert [f["list"] for f in map(json.loads, ws.sent)
            if f["type"] == "windows"] == [[one], []]


def test_cameras_that_cannot_be_listed_do_not_end_the_link(monkeypatch, caplog):
    import src.server as server

    def broken():
        raise OSError("no Media Foundation")
    monkeypatch.setattr(server, "list_cameras", broken)
    monkeypatch.setattr(server, "MIC_POLL_S", 0.01)
    ws = FakeWsMessages([json.dumps({"type": "cameras"}),
                         json.dumps({"type": "ping"})])
    asyncio.run(server.handler(ws, Models(None)))
    assert _cameras_seen(ws) == [[]]
    assert json.loads(ws.sent[-1])["type"] == "pong"
    assert "the cameras cannot be listed" in caplog.text


def test_a_camera_connected_later_is_announced(monkeypatch):
    import src.server as server
    polls = []

    def cameras():
        polls.append(1)
        return [(0, "Front")] if len(polls) < 3 else [(0, "Front"), (1, "Desk")]
    monkeypatch.setattr(server, "list_cameras", cameras)
    monkeypatch.setattr(server, "MIC_POLL_S", 0.01)

    class Idle(FakeWsMessages):
        async def __anext__(self):
            for _ in range(300):
                if _cameras_seen(self) and len(polls) > 8:
                    break
                await asyncio.sleep(0.01)
            raise StopAsyncIteration
    ws = Idle([])
    asyncio.run(server.handler(ws, Models(None)))
    assert [[c["name"] for c in seen] for seen in _cameras_seen(ws)] \
        == [["Front", "Desk"]], "once, not at every poll"
