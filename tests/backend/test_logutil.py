"""Log size control (logutil): repeat cap, file size cap, tag pruning."""
from __future__ import annotations

import logging

import pytest

from src import logutil


def _logger(name, handler):
    log = logging.getLogger(name)
    log.handlers[:] = [handler]
    log.propagate = False
    log.setLevel(logging.DEBUG)
    return log


def test_repeat_cap_bounds_a_looping_message(tmp_path):
    path = tmp_path / "x.log"
    handler = logutil.CappedFileHandler(path)
    handler.addFilter(logutil.RepeatCap(burst=5, every=10))
    log = _logger("test.repeat", handler)
    for i in range(1000):
        log.info("frame %d sent", i)        # same template, varying args
    log.info("a different line")
    handler.close()
    lines = path.read_text(encoding="utf-8").splitlines()
    sent = [ln for ln in lines if "sent" in ln]
    # 5 burst lines + every 10th of the remaining 995
    assert len(sent) == 5 + 995 // 10
    assert "repeat cap" in sent[-1] and "frame 994 sent" in sent[-1]
    assert lines[-1] == "a different line"


def test_capped_file_handler_stops_at_max_bytes(tmp_path):
    path = tmp_path / "big.log"
    handler = logutil.CappedFileHandler(path, max_bytes=2000)
    log = _logger("test.cap", handler)
    for i in range(500):
        log.info("line %04d %s", i, "x" * 40)
    handler.close()
    text = path.read_text(encoding="utf-8")
    assert len(text) < 2000 + 200
    assert text.rstrip().endswith("further lines are dropped from this file")


@pytest.mark.parametrize("value, files", [("0", 0), ("1", 1), (None, 1)])
def test_logs_can_be_switched_off(tmp_path, monkeypatch, value, files):
    """R-9: the app says so; a backend started by hand logs."""
    monkeypatch.setattr(logutil, "LOG_DIR", tmp_path / "logs")
    if value is None:
        monkeypatch.delenv("TALKAVATAR_LOGS", raising=False)
    else:
        monkeypatch.setenv("TALKAVATAR_LOGS", value)
    seen = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kw: seen.update(kw))
    monkeypatch.setattr(logging, "captureWarnings", lambda on: None)
    logutil.setup_logger()
    for handler in seen["handlers"]:
        handler.close()
    assert len(list(tmp_path.glob("logs/*.log"))) == files
    assert len(seen["handlers"]) == 1 + files   # the console, always


def test_prune_keeps_newest_per_tag(tmp_path):
    for i in range(25):
        (tmp_path / f"tts-2026010{i % 10}-{i:06d}.log").write_text("x")
        (tmp_path / f"test-tts-20260101-{i:06d}.log").write_text("x")
    logutil.prune_logs("tts", tmp_path)
    assert len(list(tmp_path.glob("tts-*.log"))) == logutil.KEEP
    # another tag's files are untouched
    assert len(list(tmp_path.glob("test-tts-*.log"))) == 25


def test_desktop_area_logged_once_per_geometry(monkeypatch, caplog):
    import numpy as np
    from src import capture
    monkeypatch.setattr(capture, "ensure_dpi_aware", lambda: None)
    monkeypatch.setattr(capture, "_virtual_desktop_rect",
                        lambda: (0, 0, 800, 600))
    monkeypatch.setattr(capture, "_grab_region",
                        lambda box: np.zeros((box[3] - box[1],
                                              box[2] - box[0], 3), np.uint8))
    monkeypatch.setattr(capture, "_last_logged_geometry", None)
    with caplog.at_level(logging.INFO, logger="backend.capture"):
        for _ in range(30):
            capture.grab_desktop(0, 0, 400, 300)
        capture.grab_desktop(10, 0, 400, 300)
    areas = [r for r in caplog.records if "desktop capture: area" in r.message]
    assert len(areas) == 2
