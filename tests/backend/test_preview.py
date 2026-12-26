"""Tests for the R-21 live preview stream (preview.py).

No screen and no camera: the capture object and the websocket sink are
fakes, so the frame encoding, the back-pressure (frames dropped, never
queued) and the thread lifecycle are checked deterministically.
"""
from __future__ import annotations

import base64
import io
import logging
import threading
import time

import numpy as np
import pytest
from PIL import Image

from src import preview as pv


class FakeCapture:
    """Frame source: fixed size, optional failure/off state."""

    def __init__(self, source="desktop", size=(60, 80), fail=False,
                 delay: float = 0.0):
        self.source = source
        self.size = size
        self.fail = fail
        self.delay = delay
        self.grabs = 0
        self.budgets: list[int] = []

    def grab(self, max_px=None, source=None):
        self.asked = source
        self.grabs += 1
        self.budgets.append(max_px)
        if self.delay:
            time.sleep(self.delay)
        if self.fail:
            raise RuntimeError("no display, no camera")
        if self.source == "off":
            return None
        h, w = self.size
        return np.full((h, w, 3), 6, np.uint8)

    def describe(self):
        return f"fake:{self.source}"


def make_streamer(capture=None, **kw):
    capture = capture or FakeCapture()
    sent: list[dict] = []
    streamer = pv.PreviewStreamer(capture, sent.append, "desktop", **kw)
    return streamer, capture, sent


def decode(frame: dict) -> Image.Image:
    return Image.open(io.BytesIO(base64.b64decode(frame["image"])))


# --------------------------------------------------------------------- rates

def test_clamp_fps():
    assert pv.clamp_fps(30) == 30.0
    assert pv.clamp_fps("12") == 12.0
    assert pv.clamp_fps(0) == pv.PREVIEW_FPS
    assert pv.clamp_fps(-5) == pv.PREVIEW_FPS
    assert pv.clamp_fps(None) == pv.PREVIEW_FPS
    assert pv.clamp_fps("junk") == pv.PREVIEW_FPS
    assert pv.clamp_fps(10_000) == pv.MAX_FPS, "a wild fps must not spin the CPU"
    assert pv.clamp_fps(0.1) == pv.MIN_FPS


# --------------------------------------------------------------------- frames

def test_send_frame_ships_a_small_jpeg_with_its_size():
    streamer, capture, sent = make_streamer(FakeCapture(size=(60, 80)))
    assert streamer.send_frame() is True
    assert len(sent) == 1
    frame = sent[0]
    assert frame["type"] == "preview"
    assert frame["source"] == "desktop" == capture.asked
    assert (frame["w"], frame["h"]) == (80, 60)
    image = decode(frame)
    assert image.format == "JPEG", "Godot decodes this with one built-in call"
    assert image.size == (80, 60)
    assert capture.budgets == [pv.PREVIEW_MAX_PX], "preview-sized grab, not 1 MP"
    assert streamer.sent == 1


def test_send_frame_uses_the_preview_pixel_budget():
    """A full-screen preview is not sent at full size (30 fps of that would
    be pure bandwidth waste); the model still gets its own 1 MP image."""
    streamer, capture, sent = make_streamer(FakeCapture(size=(1440, 2560)))
    streamer.send_frame()
    assert sent[0]["w"] * sent[0]["h"] <= pv.PREVIEW_MAX_PX * 1.05


def test_source_off_sends_nothing():
    streamer, capture, sent = make_streamer(FakeCapture(source="off"))
    assert streamer.send_frame() is False
    assert sent == []
    assert streamer.sent == 0


def test_capture_failure_is_logged_and_survived(caplog):
    """The camera may be unplugged mid-conversation: the stream stays alive
    and the log says why nothing is arriving."""
    streamer, capture, sent = make_streamer(FakeCapture(fail=True))
    with caplog.at_level(logging.DEBUG, logger="backend.preview"):
        for _ in range(5):
            assert streamer.send_frame() is False
    assert sent == []
    assert streamer.failures == 5
    records = [r for r in caplog.records
               if r.name == "backend.preview"]
    assert any("no display, no camera" in r.getMessage() for r in records)
    assert len([r for r in records if "preview failed" in r.getMessage()]) \
        <= pv.FAIL_LOG_LIMIT, "a dead camera must not flood the log"


# ---------------------------------------------------------------- backpressure

def test_frames_are_dropped_when_the_link_is_behind():
    """A live view must stay current: stale frames are skipped, not queued."""
    queued = [0]

    def pending():
        return queued[0]

    streamer, capture, sent = make_streamer(
        FakeCapture(), pending=pending)
    queued[0] = pv.MAX_INFLIGHT + 1
    for _ in range(4):
        assert streamer.send_frame() is False
    assert sent == []
    assert streamer.dropped == 4
    assert capture.grabs == 0, "the capture is skipped too, saving the CPU"
    queued[0] = 0
    assert streamer.send_frame() is True
    assert len(sent) == 1


def test_pending_that_raises_does_not_break_the_stream():
    def pending():
        raise RuntimeError("sink gone")
    streamer, _capture, sent = make_streamer(pending=pending)
    assert streamer.send_frame() is True
    assert len(sent) == 1


# -------------------------------------------------------------------- thread

def test_streamer_thread_runs_and_stops():
    streamer, capture, sent = make_streamer(FakeCapture(), fps=60)
    assert streamer.is_running() is False
    assert streamer.start() is True
    assert streamer.start() is False, "starting twice does not double the rate"
    deadline = time.monotonic() + 5.0
    while streamer.sent < 3 and time.monotonic() < deadline:
        time.sleep(0.01)
    assert streamer.sent >= 3, "it keeps producing frames"
    streamer.stop()
    assert streamer.is_running() is False
    after = capture.grabs
    time.sleep(0.1)
    assert capture.grabs == after, "stop really ends the loop"
    assert all(b == pv.PREVIEW_MAX_PX for b in capture.budgets)


def test_stop_is_fast_even_while_waiting_for_the_next_frame():
    streamer, _capture, _sent = make_streamer(FakeCapture(), fps=1)
    streamer.start()
    t0 = time.monotonic()
    streamer.stop()
    assert time.monotonic() - t0 < 0.5, "stop wakes the thread, no 1 s wait"


def test_slow_capture_does_not_bank_a_burst():
    """A 90 ms desktop grab at 30 fps means fewer frames, never a catch-up
    flood right afterwards."""
    streamer, capture, sent = make_streamer(
        FakeCapture(delay=0.09, size=(32, 32)), fps=30)
    streamer.start()
    time.sleep(0.5)
    streamer.stop()
    assert 3 <= capture.grabs <= 8, "paced by the capture, not by a burst"
    assert streamer.sent == capture.grabs
