"""Speech goes first on the GPU (R-4): the LLM server, and only that, is put
in Windows' lowest GPU scheduling class. The effect itself is measured in
test_voice_live.py."""
from __future__ import annotations

import ctypes as C
import logging
import os
import socket
import subprocess
import sys
from ctypes import wintypes as W
from pathlib import Path

import pytest

from src import gpu_priority as gpu
from src import llm

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def listener():
    with socket.create_server(("127.0.0.1", 0)) as s:
        yield s.getsockname()[1]


# Only a process that opened the GPU has a scheduling class.
USES_GPU = """
import ctypes as C
device = C.c_void_p()
hr = C.WinDLL("d3d11").D3D11CreateDevice(None, 1, None, 0, None, 0, 7,
                                         C.byref(device), None, None)
print(hr, flush=True)
input()
"""
# not the venv's launcher, which would start python as a second process
PYTHON = getattr(sys, "_base_executable", sys.executable)


@pytest.fixture
def child():
    p = subprocess.Popen([PYTHON, "-c", USES_GPU], text=True,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert p.stdout.readline().strip() == "0"
    yield p
    p.kill()
    p.wait()


@pytest.fixture(autouse=True)
def forget(monkeypatch):
    monkeypatch.setattr(gpu, "_last", None)


def gpu_class(handle) -> int:
    value = C.c_int(-1)
    get = C.WinDLL("gdi32").D3DKMTGetProcessSchedulingPriorityClass
    get.argtypes = [W.HANDLE, C.POINTER(C.c_int)]
    assert get(int(handle), C.byref(value)) == 0
    return value.value


def test_finds_the_process_behind_a_port(listener):
    assert gpu.listener_pid(listener) == os.getpid()


def test_no_listener_is_zero(listener):
    with socket.create_server(("127.0.0.1", 0)) as s:
        port = s.getsockname()[1]
    assert gpu.listener_pid(port) == 0


def test_puts_the_named_program_last(child):
    assert gpu_class(child._handle) == gpu.NORMAL
    exe = Path(PYTHON).name
    assert gpu.put_last(child.pid, exe) == "ok"
    assert gpu_class(child._handle) == gpu.IDLE


def test_another_program_is_left_alone(child):
    assert gpu.put_last(child.pid).startswith("left alone: python")
    assert gpu_class(child._handle) == gpu.NORMAL


def test_a_missing_process_is_an_error_text():
    assert gpu.put_last(0).startswith("failed")


def test_outcome_is_logged_once(listener, caplog):
    caplog.set_level(logging.INFO, "backend.gpu")
    for _ in range(3):
        gpu.speech_first(f"http://127.0.0.1:{listener}")
    assert len(caplog.records) == 1
    assert "left alone" in caplog.text


def test_a_failure_never_stops_the_reply(monkeypatch, caplog):
    def broken(_port):
        raise OSError("no such API")
    monkeypatch.setattr(gpu, "listener_pid", broken)
    gpu.speech_first("http://127.0.0.1:8080")
    gpu.speech_first("http://127.0.0.1:8080")
    assert caplog.text.count("Traceback") == 1


def test_every_request_applies_it(monkeypatch):
    asked = []
    monkeypatch.setattr(llm, "speech_first", asked.append)
    with pytest.raises(OSError):   # nothing listens on port 1
        llm.ask("http://127.0.0.1:1", "Hi", timeout=2)
    assert asked == ["http://127.0.0.1:1"]
