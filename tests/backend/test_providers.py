"""Execution-provider selection tests (R-3). No model files needed: the
ORT session and Kokoro.from_session are faked.

Regression for the log the user saw: the TensorRT EP loads but throws
during session init on the Kokoro export (Sequence ops), and the old
single-shot fallback jumped from [TensorRT, CUDA, CPU] straight to CPU,
skipping a CUDA that worked.
"""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import onnxruntime as rt
import pytest
from kokoro_onnx import Kokoro

from src.engine import Engine

TRT = "TensorrtExecutionProvider"
CUDA = "CUDAExecutionProvider"
CPU = "CPUExecutionProvider"


@pytest.fixture(autouse=True)
def no_forced_provider(monkeypatch):
    monkeypatch.delenv("ONNX_PROVIDER", raising=False)


def test_tensorrt_excluded_from_default_order(monkeypatch):
    monkeypatch.setattr(rt, "get_available_providers", lambda: [TRT, CUDA, CPU])
    assert Engine._resolve_providers() == [CUDA, CPU]


def test_default_order_without_tensorrt_build(monkeypatch):
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CUDA, CPU])
    assert Engine._resolve_providers() == [CUDA, CPU]


def test_cpu_only_build(monkeypatch):
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CPU])
    assert Engine._resolve_providers() == [CPU]


def test_forced_provider_pinned_first_with_degradation_chain(monkeypatch):
    monkeypatch.setenv("ONNX_PROVIDER", TRT)
    monkeypatch.setattr(rt, "get_available_providers", lambda: [TRT, CUDA, CPU])
    assert Engine._resolve_providers() == [TRT, CUDA, CPU]


def test_forced_cpu_is_strict(monkeypatch):
    """CPU pin (used by the agent test runs) must not append CUDA."""
    monkeypatch.setenv("ONNX_PROVIDER", CPU)
    monkeypatch.setattr(rt, "get_available_providers", lambda: [TRT, CUDA, CPU])
    assert Engine._resolve_providers() == [CPU]


def test_forced_unavailable_provider_falls_back_to_cpu(monkeypatch):
    monkeypatch.setenv("ONNX_PROVIDER", "OpenVINOExecutionProvider")
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CPU])
    assert Engine._resolve_providers() == [CPU]


class _FakeSession:
    def __init__(self, providers):
        self._providers = list(providers)

    def get_providers(self):
        return self._providers


def _fake_engine_wiring(monkeypatch, calls: list, broken: str) -> None:
    """InferenceSession raises whenever `broken` is in the requested list."""

    def fake_session(path, providers=None):
        requested = list(providers or [])
        calls.append(requested)
        if broken in requested:
            raise RuntimeError(f"{broken} exploded during session init")
        return _FakeSession(requested)

    monkeypatch.setattr(rt, "InferenceSession", fake_session)
    monkeypatch.setattr(
        Kokoro,
        "from_session",
        classmethod(
            lambda cls, session, voices: SimpleNamespace(
                sess=session, has_timings=True, get_voices=lambda: ["am_adam"]
            )
        ),
    )


def test_load_drops_failing_provider_and_retries(monkeypatch, tmp_path):
    """A dead CUDA EP must fall through to CPU, not abort the load."""
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CUDA, CPU])
    calls: list[list[str]] = []
    _fake_engine_wiring(monkeypatch, calls, broken=CUDA)
    engine = Engine(tmp_path / "model.onnx", tmp_path / "voices.bin")
    assert calls == [[CUDA, CPU], [CPU]]
    assert engine.kokoro.sess.get_providers() == [CPU]
    assert (engine.device, engine.fell_back) == ("cpu", True)


def test_forced_tensorrt_still_reaches_cuda(monkeypatch, tmp_path):
    """TRT can never import this graph; forcing it must still end on CUDA."""
    monkeypatch.setenv("ONNX_PROVIDER", TRT)
    monkeypatch.setattr(rt, "get_available_providers", lambda: [TRT, CUDA, CPU])
    calls: list[list[str]] = []
    _fake_engine_wiring(monkeypatch, calls, broken=TRT)
    engine = Engine(tmp_path / "model.onnx", tmp_path / "voices.bin")
    assert calls == [[TRT, CUDA, CPU], [CUDA, CPU]]
    assert engine.kokoro.sess.get_providers()[0] == CUDA
    assert (engine.device, engine.fell_back) == ("gpu", False)


def test_silent_cpu_fallback_is_warned_about(monkeypatch, tmp_path, caplog):
    """onnxruntime uses the CPU without an error when CUDA is unavailable."""
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CPU])
    _fake_engine_wiring(monkeypatch, [], broken="none")
    monkeypatch.delenv("ONNX_PROVIDER", raising=False)
    Engine(tmp_path / "model.onnx", tmp_path / "voices.bin")
    assert "runs on the CPU, not the GPU" in caplog.text
    caplog.clear()
    monkeypatch.setenv("ONNX_PROVIDER", CPU)     # asked for: no warning
    engine = Engine(tmp_path / "model.onnx", tmp_path / "voices.bin")
    assert "runs on the CPU" not in caplog.text
    assert (engine.device, engine.fell_back) == ("cpu", False)


def test_silero_falls_back_like_kokoro(monkeypatch, tmp_path, caplog):
    """R-24: Silero on the CPU without being asked to is reported."""
    from src import vad

    class Session(_FakeSession):
        def run(self, outputs, feeds):
            return np.zeros((1, 1), np.float32), feeds["state"]

    def fake_session(path, providers=None, sess_options=None):
        if CUDA in providers:
            raise RuntimeError("no CUDA today")
        return Session(providers)

    monkeypatch.setattr(rt, "get_available_providers", lambda: [CUDA, CPU])
    monkeypatch.setattr(rt, "InferenceSession", fake_session)
    model = vad.OnnxVad(tmp_path / "silero_vad.onnx")
    assert (model.device, model.fell_back) == ("cpu", True)
    assert "Silero runs on the CPU, not the GPU" in caplog.text


def test_load_raises_when_no_provider_works(monkeypatch, tmp_path):
    monkeypatch.setattr(rt, "get_available_providers", lambda: [CUDA, CPU])
    calls: list[list[str]] = []

    def always_fail(path, providers=None):
        calls.append(list(providers or []))
        raise RuntimeError("nothing works")

    monkeypatch.setattr(rt, "InferenceSession", always_fail)
    with pytest.raises(RuntimeError, match="nothing works"):
        Engine(tmp_path / "model.onnx", tmp_path / "voices.bin")
    assert calls == [[CUDA, CPU], [CPU]]
