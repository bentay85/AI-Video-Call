"""Backend start-up and shutdown: what the process binds to, warms up and
logs, and what it lets go of when the app disconnects (R-3, R-9, R-12,
R-14, security)."""
from __future__ import annotations

import asyncio
import json
import logging
import re
from pathlib import Path
from types import SimpleNamespace

import pytest

import src
from src import logutil, server
from src.models import Models

from test_server import FakeWsMessages
from test_voice import FakeEngine

ROOT = Path(__file__).resolve().parents[2]


class WarmEngine(FakeEngine):
    device, fell_back = "gpu", False

    def __init__(self, *paths, fail=()):
        super().__init__()
        self.voices = []
        self.fail = fail
        self.kokoro = SimpleNamespace(get_voices=lambda: ["am_adam"])

    def stream(self, text, voice, speed=1.0, lang=None):
        self.voices.append(voice)
        if voice in self.fail:
            raise RuntimeError("cuda is having a day")
        return super().stream(text, voice, speed, lang)


class FakeStt:
    device, fell_back = "gpu", False

    def __init__(self, **opts):
        self.opts = opts
        self.changes = []

    def configure(self, **opts):
        self.changes.append(opts)
        if opts["device"] == "cpu":
            raise RuntimeError("no memory")


class FakeVad:
    device, fell_back = "gpu", False


@pytest.fixture
def run_main(monkeypatch):
    """main() with the model and the socket replaced -> (host, port, engine)."""
    def run(**env):
        for key in ("TTS_HOST", "TTS_PORT"):
            monkeypatch.delenv(key, raising=False)
        for key, value in env.items():
            monkeypatch.setenv(key, value)
        seen = {}

        async def fake_server(models, host, port):
            seen.update(models=models, engine=models.engine, host=host,
                        port=port, stt=models.stt)

        monkeypatch.setattr(src, "run_server", fake_server)
        monkeypatch.setattr(src, "setup_logger",
                            lambda: logging.getLogger("backend"))
        monkeypatch.setattr("src.engine.Engine", WarmEngine)
        monkeypatch.setattr("src.stt.SpeechToText", FakeStt)
        monkeypatch.setattr("src.vad.OnnxVad", FakeVad)
        src.main()
        return seen
    return run


def test_listens_on_loopback_and_warms_up_both_avatar_voices(run_main):
    seen = run_main()
    assert (seen["host"], seen["port"]) == ("127.0.0.1", 8765)
    assert seen["engine"].voices == ["am_adam", "af_heart"]
    assert seen["stt"].opts == {"device": "gpu", "punctuation": True}
    assert seen["models"].stt is seen["stt"]      # loaded once, shared by all sessions
    assert isinstance(seen["models"].vad, FakeVad)


def test_a_silero_that_does_not_load_leaves_typing(run_main, monkeypatch, caplog):
    class Broken:
        def __init__(self):
            raise RuntimeError("half a file")

    monkeypatch.setattr("sys.argv", ["backend", "--wait"])
    models = run_main()["models"]
    monkeypatch.setattr("src.vad.OnnxVad", Broken)
    models.load()
    assert models.state == "ready" and models.vad is None
    assert models.places()["vad"]["device"] == "none"
    assert "half a file" in caplog.text


def test_waiting_backend_loads_nothing_until_asked(run_main, monkeypatch):
    """R-24: --wait gives the Setup page the camera and the microphones
    without using graphics memory."""
    monkeypatch.setattr("sys.argv", ["backend", "--wait"])
    models = run_main()["models"]
    assert (models.state, models.engine) == ("waiting", None)
    models.load()
    assert models.state == "ready" and isinstance(models.stt, FakeStt)
    engine = models.engine
    models.load()
    assert models.engine is engine      # once is enough


def test_speech_to_text_loads_as_chosen_before(run_main, monkeypatch):
    """R-32: chosen on the Setup page while nothing is loaded yet."""
    monkeypatch.setattr("sys.argv", ["backend", "--wait"])
    models = run_main()["models"]
    models.set_stt({"type": "stt", "device": "cpu", "punctuation": False})
    models.load()
    assert models.stt.opts == {"device": "cpu", "punctuation": False}
    assert models.stt.changes == []     # not loaded twice


def test_speech_to_text_settings_over_the_link():
    """R-32: with the models loaded a change counts at once; a failure is a
    warning, and the rest goes on."""
    from test_server import FakeWs

    class Ws(FakeWs):
        remote_address = None

        def __init__(self):
            super().__init__()
            self.steps = iter([{"type": "stt", "device": "cpu"},
                               {"type": "stt", "punctuation": False},
                               {"type": "ping"}])

        def __aiter__(self):
            return self

        async def __anext__(self):
            step = next(self.steps, None)
            if step is None:
                while len(stt.changes) < 2:
                    await asyncio.sleep(0.005)
                await asyncio.sleep(0.05)
                raise StopAsyncIteration
            return json.dumps(step)

    stt = FakeStt()
    ws = Ws()
    asyncio.run(asyncio.wait_for(
        server.handler(ws, Models(WarmEngine(), stt)), 10))
    assert stt.changes == [{"device": "cpu", "punctuation": True},
                           {"device": "gpu", "punctuation": False}]
    frames = [json.loads(s) for s in ws.sent if isinstance(s, str)]
    warnings = [f for f in frames if f["type"] == "voice_warning"]
    assert len(warnings) == 1 and "no memory" in warnings[0]["message"]
    assert any(f["type"] == "pong" for f in frames)
    # R-24: the Setup page shows at once where it runs now
    places = [f for f in frames if f["type"] == "places"]
    assert len(places) == 2 and "llm_bytes" not in places[0]
    assert places[0]["stt"] == {"device": "gpu", "fell_back": False}


def ask_places(models, monkeypatch, held=5):
    """The answer to one "places" command."""
    ports = []
    monkeypatch.setattr(server, "held_by_port",
                        lambda port: ports.append(port) or held)

    class Ws:
        remote_address = None

        def __init__(self):
            self.sent, self.asked = [], False

        async def send(self, frame):
            self.sent.append(json.loads(frame))

        def __aiter__(self):
            return self

        async def __anext__(self):
            if not self.asked:
                self.asked = True
                return json.dumps({"type": "places", "llm_port": 8080})
            while not any(f["type"] == "places" for f in self.sent):
                await asyncio.sleep(0.005)
            raise StopAsyncIteration

    ws = Ws()
    asyncio.run(asyncio.wait_for(server.handler(ws, models), 10))
    assert ports == [8080]
    return next(f for f in ws.sent if f["type"] == "places")


def test_says_where_the_models_run(monkeypatch):
    """R-24: as it is, not as asked for; a missing speech-to-text too."""
    engine, stt = WarmEngine(), FakeStt()
    engine.device, engine.fell_back = "cpu", True
    stt.device = "cpu"      # chosen
    vad = FakeVad()
    vad.device, vad.fell_back = "cpu", True
    assert ask_places(Models(engine, stt, vad=vad), monkeypatch) == {
        "type": "places", "llm_bytes": 5,
        "kokoro": {"device": "cpu", "fell_back": True},
        "stt": {"device": "cpu", "fell_back": False},
        "vad": {"device": "cpu", "fell_back": True}}
    answer = ask_places(Models(WarmEngine(), None), monkeypatch, held=-1)
    assert answer["kokoro"] == {"device": "gpu", "fell_back": False}
    assert answer["stt"]["device"] == "none" and answer["llm_bytes"] == -1


def test_no_places_before_the_models_are_loaded(monkeypatch):
    answer = ask_places(Models(load=lambda: (None, None, None)), monkeypatch)
    assert answer == {"type": "places", "llm_bytes": 5}


def test_models_are_loaded_over_the_link(monkeypatch):
    """Everything but talking works before; a failed load can be repeated."""
    from src import mic
    monkeypatch.setattr(mic, "list_input_devices",
                        lambda: [mic.InputDevice(0, "Mic One", True)])
    tries = []

    def load():
        tries.append(1)
        if len(tries) == 1:
            raise RuntimeError("out of memory")
        return WarmEngine(), None, FakeVad()

    class Ws:
        """Sends the next command once the last one was answered."""
        remote_address = None

        def __init__(self):
            self.sent, self.steps = [], iter([
                ("voice_start", None), ("mics", "mics"), ("voices", "voices"),
                ("voice_text", "voice_error"), ("speak", "error"),
                ("load", "failed"), ("load", "ready"), ("voices", "voices")])
            self.wait = None

        async def send(self, frame):
            self.sent.append(json.loads(frame))

        def __aiter__(self):
            return self

        async def __anext__(self):
            while self.wait and not any(
                    self.wait in (f["type"], f.get("state"))
                    for f in self.sent[self.seen:]):
                await asyncio.sleep(0.005)
            self.seen = len(self.sent)
            step = next(self.steps, None)
            if step is None:
                raise StopAsyncIteration
            self.wait = step[1]
            return json.dumps({"type": step[0], "text": "hi", "id": "a"})

    ws = Ws()
    asyncio.run(asyncio.wait_for(server.handler(ws, Models(load=load)), 10))
    frames = [f for f in ws.sent]
    assert [f.get("state", f["type"]) for f in frames] == [
        "mics", "voices", "voice_error", "error",
        "loading", "failed", "loading", "ready", "voices"]
    assert frames[0]["list"][0]["name"] == "Mic One"
    assert frames[1]["list"] == [] and frames[-1]["list"] == ["am_adam"]
    assert "not loaded" in frames[2]["message"]
    assert frames[5]["message"] == "out of memory"


def test_voices_are_known_before_the_models_are_loaded(tmp_path, caplog):
    """R-16: the avatar's voice is picked on the Setup page meanwhile."""
    import numpy as np
    path = tmp_path / "voices.bin"
    models = Models(load=lambda: (WarmEngine(), None, None), voices_path=path)
    assert models.voices() == [], "not downloaded yet"
    path.write_bytes(b"half a file")
    assert models.voices() == [] and "cannot read the voices" in caplog.text
    with open(path, "wb") as f:
        np.savez(f, af_heart=np.zeros(2), bm_daniel=np.zeros(2))
    assert models.voices() == ["af_heart", "bm_daniel"]
    models.load()
    assert models.voices() == ["am_adam"], "then the engine knows"


def test_non_loopback_host_is_warned_about(run_main, caplog):
    with caplog.at_level(logging.WARNING):
        run_main(TTS_HOST="0.0.0.0", TTS_PORT="9001")
    assert "NOT loopback" in caplog.text


def test_failed_warm_up_does_not_stop_the_backend(caplog):
    engine = WarmEngine(fail=("am_adam",))
    src._warm_up(engine, logging.getLogger("backend"))
    assert engine.voices == ["am_adam", "af_heart"]
    assert "warm-up for voice am_adam failed" in caplog.text


def test_run_server_accepts_local_clients_only():
    """The real listener: a socket on 127.0.0.1 and nothing else."""
    from websockets.asyncio.client import connect

    async def run():
        found = {}
        real = server.serve

        def spy(*args, **kw):
            found["serve"] = real(*args, **kw)
            return found["serve"]

        server.serve = spy
        try:
            task = asyncio.create_task(
                server.run_server(Models(FakeEngine()), "127.0.0.1", 0))
            while "serve" not in found or not getattr(
                    found["serve"], "server", None):
                await asyncio.sleep(0.01)
            socks = [s.getsockname() for s in found["serve"].server.sockets]
            async with connect(f"ws://127.0.0.1:{socks[0][1]}") as ws:
                await ws.send(json.dumps({"type": "ping"}))
                pong = json.loads(await ws.recv())
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
            return socks, pong
        finally:
            server.serve = real

    socks, pong = asyncio.run(asyncio.wait_for(run(), 10))
    assert [host for host, _ in socks] == ["127.0.0.1"]
    assert pong["type"] == "pong"


def test_app_disconnect_releases_microphone_and_camera(monkeypatch):
    """Closing the app must not leave a microphone or webcam open."""
    events = []

    class Session:
        def __init__(self, engine, sink, **kw):
            pass

        def start(self, mic=True):
            events.append(f"start mic={mic}")

        def stop(self):
            events.append("session stopped")

    class Capture(server.FrameCapture):
        def hand_over(self):
            events.append("camera handed over")

    monkeypatch.setattr(server, "VoiceSession", Session)
    monkeypatch.setattr(server, "FrameCapture", Capture)
    ws = FakeWsMessages([json.dumps({"type": "voice_start"})])
    asyncio.run(server.handler(ws, Models(FakeEngine())))
    assert events == ["start mic=True", "camera handed over", "session stopped"]


def test_broken_frames_are_answered_not_fatal():
    ws = FakeWsMessages([b"\x00\x01", "{oops", json.dumps({"type": "nope"}),
                         json.dumps({"type": "ping"})])
    asyncio.run(server.handler(ws, Models(FakeEngine())))
    frames = [json.loads(s) for s in ws.sent]
    assert [f["type"] for f in frames] == ["error"] * 3 + ["pong"]


def test_speak_failure_is_reported():
    from src.server import FrameSink, speak
    from test_server import FakeWs

    async def run():
        ws = FakeWs()
        sink = FrameSink(ws)
        writer = asyncio.create_task(sink.run())
        await speak(sink, {"id": "u1", "text": "hi", "voice": "am_adam"},
                    WarmEngine(fail=("am_adam",)))
        sink.close()
        await writer
        return [json.loads(s) for s in ws.sent if isinstance(s, str)]

    frames = asyncio.run(run())
    assert [f["type"] for f in frames] == ["error"]
    assert "having a day" in frames[0]["message"]


# --------------------------------------------------------------- run log (R-9)

@pytest.fixture
def clean_logging():
    """setup_logger() configures the root logger: put pytest's back after."""
    root = logging.getLogger()
    names = ["websockets", "phonemizer", "kokoro_onnx", "PIL"]
    before = (root.handlers[:], root.level,
              {n: logging.getLogger(n).level for n in names})
    root.handlers[:] = []
    yield root
    for handler in root.handlers:
        handler.close()
    root.handlers[:], level, levels = before
    root.setLevel(level)
    for name, value in levels.items():
        logging.getLogger(name).setLevel(value)
    logging.captureWarnings(False)


def test_each_run_writes_its_own_log(tmp_path, monkeypatch, clean_logging):
    monkeypatch.setattr(logutil, "LOG_DIR", tmp_path)
    monkeypatch.setenv("TTS_LOG_TAG", "unit")
    for day in range(10, 35):   # 25 older runs
        (tmp_path / f"unit-202001{day}-000000.log").write_text("old")
    clean_logging.handlers[:] = []      # pytest re-adds its own per phase
    log = logutil.setup_logger()
    try:
        raise ValueError("with a traceback")
    except ValueError:
        log.exception("it broke")
    logging.getLogger("websockets").debug("frame dump")
    logging.getLogger("PIL.PngImagePlugin").debug("frame dump: IHDR")
    names = sorted(p.name for p in tmp_path.iterdir())
    assert len(names) == logutil.KEEP
    assert re.fullmatch(r"unit-\d{8}-\d{6}\.log", names[-1])
    text = (tmp_path / names[-1]).read_text(encoding="utf-8")
    assert "it broke" in text and "ValueError: with a traceback" in text
    assert "frame dump" not in text


# ------------------------------------------------------- requirements (R-23)

def _requirements():
    text = (ROOT / "requirements.json").read_text(encoding="utf-8")
    return json.loads(text)["items"]


def test_every_download_is_pinned_and_encrypted():
    for item in _requirements():
        files = item.get("parts") or ([item] if item["kind"] == "file" else [])
        for file in files:
            assert file["url"].startswith("https://"), item["id"]
            assert re.fullmatch(r"[0-9a-f]{64}", file["sha256"]), item["id"]
            assert file["size"] > 0
        target = item.get("path") or item.get("dest")
        if item["kind"] in ("file", "archive"):
            assert target.startswith(("models/", "bin/")), item["id"]
            assert ".." not in target
        assert files or item["urls"], item["id"]


def test_requirements_cover_what_the_backend_loads():
    from src import paths
    items = _requirements()
    files = {ROOT / i["path"] for i in items if i["kind"] == "file"}
    assert {paths.DEFAULT_MODEL_PATH, paths.DEFAULT_VOICES_PATH,
            paths.DEFAULT_STT_MODEL_PATH, paths.DEFAULT_VAD_MODEL} <= files
    assert paths.DEFAULT_STT_RUNTIME in {
        ROOT / i["dest"] for i in items if i["kind"] == "archive"}


def test_pinned_builds_are_documented_and_installed():
    text = (ROOT / "REQUIREMENTS.md").read_text(encoding="utf-8")
    for item in _requirements():
        if item["id"] not in ("llama", "nemo"):
            continue
        assert item["build"] in text
        marker = ROOT / item["dest"] / "build.txt"
        if marker.exists():
            assert marker.read_text(encoding="utf-8").strip() == item["build"]
