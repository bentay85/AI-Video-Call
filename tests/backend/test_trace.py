"""Tests for the per-turn latency trace: first-write-wins
marking, report ordering/deltas, incomplete-turn reporting."""
from __future__ import annotations

import logging

import pytest

from src.trace import TurnTrace


@pytest.fixture(autouse=True)
def _capture_timing(caplog):
    with caplog.at_level(logging.INFO, logger="backend.timing"):
        yield


def _timing_lines(caplog):
    return [r.getMessage() for r in caplog.records
            if r.name == "backend.timing"]


def test_first_write_wins(caplog):
    trace = TurnTrace("typed")
    trace.turn = 7
    trace.mark("speech_end", 1000.0)
    trace.mark("vad_detected", 1000.5)
    trace.mark("vad_detected", 1099.0)  # ignored: first write wins
    trace.report()
    line = _timing_lines(caplog)[-1]
    assert "turn=7 src=typed" in line
    assert "vad_detected=+500ms" in line
    assert "1099" not in line and "+1099000" not in line


def test_ordering_deltas_and_end_to_end(caplog):
    trace = TurnTrace("voice")
    trace.turn = 3
    t = 1000.0
    for name, dt in [("vad_detected", 0.512), ("speech_end", 0.0),
                     ("llm_sent", 0.523), ("tts_audio_sent", 1.160),
                     ("godot_pcm_rx", 1.166), ("godot_play", 1.190),
                     ("audible_est", 1.230)]:
        trace.mark(name, t + dt)
    trace.report()
    line = _timing_lines(caplog)[-1]
    # speech_end is the base even though vad_detected was marked first.
    assert "speech_end=+0ms" in line
    assert "vad_detected=+512ms(Δ512)" in line
    assert "llm_sent=+523ms(Δ11)" in line
    assert "END-TO-END speech_end->audible = 1230 ms" in line
    # marks appear in ORDER, not mark order
    pos = {n: line.index(f"{n}=") for n in
           ("speech_end", "vad_detected", "llm_sent", "tts_audio_sent",
            "godot_pcm_rx", "godot_play", "audible_est")}
    assert pos["speech_end"] < pos["vad_detected"] < pos["llm_sent"] \
        < pos["tts_audio_sent"] < pos["godot_pcm_rx"] < pos["godot_play"] \
        < pos["audible_est"]


def test_incomplete_report_and_only_once(caplog):
    trace = TurnTrace("voice")
    trace.turn = 1
    trace.mark("speech_end", 1000.0)
    trace.mark("llm_sent", 1000.2)
    trace.report("interrupted")
    trace.report("again")  # first report wins, nothing more is logged
    lines = _timing_lines(caplog)
    assert len(lines) == 1
    assert "INCOMPLETE (interrupted)" in lines[0]
    assert "llm_sent=+200ms" in lines[0]


def test_empty_trace_reports_nothing(caplog):
    TurnTrace("typed").report()
    assert _timing_lines(caplog) == []


def test_report_level_is_info(caplog):
    trace = TurnTrace("voice")
    trace.mark("speech_end", 1000.0)
    trace.report()
    rec = [r for r in caplog.records if r.name == "backend.timing"][-1]
    assert rec.levelno == logging.INFO
