"""CUDA 12 comes out of the Python packages (R-3), whatever is installed on
the PC. Each check runs in a process of its own: DLLs stay loaded."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from src import cuda
from src.paths import DEFAULT_STT_MODEL_PATH, DEFAULT_VAD_MODEL

ROOT = Path(__file__).resolve().parents[2]

LOADED = """
import ctypes as C, json
from ctypes import wintypes as W
k, p = C.WinDLL("kernel32"), C.WinDLL("psapi")
k.GetCurrentProcess.restype = W.HANDLE
p.EnumProcessModules.argtypes = [W.HANDLE, C.c_void_p, W.DWORD, C.c_void_p]
p.GetModuleFileNameExW.argtypes = [W.HANDLE, W.HMODULE, W.LPWSTR, W.DWORD]
mods, size = (W.HMODULE * 4096)(), W.DWORD()
p.EnumProcessModules(k.GetCurrentProcess(), mods, C.sizeof(mods), C.byref(size))
paths = []
for m in mods[:size.value // C.sizeof(W.HMODULE)]:
    name = C.create_unicode_buffer(1024)
    p.GetModuleFileNameExW(k.GetCurrentProcess(), m, name, 1024)
    paths.append(name.value)
print("DLLS" + json.dumps(paths), flush=True)
import os; os._exit(0)
"""


def loaded_after(code: str) -> list[Path]:
    env = {k: v for k, v in os.environ.items()
           if k not in ("ONNX_PROVIDER", "STT_DEVICE")}
    done = subprocess.run(
        [sys.executable, "-c", code + LOADED], cwd=ROOT / "backend", env=env,
        capture_output=True, text=True, errors="replace", timeout=90)
    lines = [x for x in done.stdout.splitlines() if x.startswith("DLLS")]
    assert lines, done.stderr[-3000:]
    return [Path(p) for p in json.loads(lines[0][4:])]


def check(dlls: list[Path], wanted: set[str]) -> None:
    ours = [p for p in dlls if p.name.lower().startswith(
        ("cublas", "cudart", "cudnn", "cufft"))]
    names = {p.name.lower() for p in ours}
    assert wanted <= names, names
    site = Path(sys.prefix).resolve()
    assert [p for p in ours if site not in p.resolve().parents] == []
    assert not any("_13" in n for n in names), names


def test_the_packages_are_installed():
    assert {"cublas", "cuda_runtime", "cudnn"} <= {
        p.parent.name for p in cuda.folders()}


@pytest.mark.skipif(not DEFAULT_VAD_MODEL.is_file(), reason="no Silero")
def test_onnx_runtime_uses_the_packages():
    check(loaded_after(
        "from src.vad import OnnxVad; assert OnnxVad().device == 'gpu'\n"),
        {"cublas64_12.dll", "cublaslt64_12.dll", "cudart64_12.dll",
         "cudnn64_9.dll"})


@pytest.mark.skipif(not DEFAULT_STT_MODEL_PATH.is_file(), reason="no Cohere")
def test_speech_to_text_shares_them():
    check(loaded_after(
        "from src.vad import OnnxVad; from src.stt import SpeechToText\n"
        "assert OnnxVad().device == 'gpu'\n"
        "assert SpeechToText().device == 'gpu'\n"),
        {"cublas64_12.dll", "cublaslt64_12.dll", "cudart64_12.dll"})


def test_missing_packages_are_a_warning(monkeypatch, tmp_path, caplog):
    monkeypatch.setattr(cuda.sys, "prefix", str(tmp_path))
    before = os.environ["PATH"]
    assert cuda.use_packages() == []
    assert os.environ["PATH"] == before
    assert "uv sync" in caplog.text
