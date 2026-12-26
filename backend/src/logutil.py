"""Run logging for the TTS backend.

Writes timestamped files under <repo>/logs/ (R-9) and keeps only the 20
newest files per tag. Never log large audio payloads: log metadata,
timings, parameters and full error details only.

Size control (a run used to reach 1.5 MB, three quarters of it websocket
frame dumps):
- the `websockets` library logs at INFO, not DEBUG: its DEBUG level writes
  one line per frame (30 fps preview JPEGs, 20 Hz mic levels);
- RepeatCap lets each message template through `burst` times, then one in
  `every`, tagged with how many were suppressed, so a loop that logs the
  same line (or the same error) cannot flood the file;
- CappedFileHandler stops writing at MAX_BYTES with one closing notice.

The tag (file prefix) comes from TTS_LOG_TAG, default "tts"; the test
runner sets "test-tts" so test runs never push the app's own logs out of
the keep-20 window.

TALKAVATAR_LOGS=0 (the app sets it while the user has logs switched off)
writes no file at all.
"""

from __future__ import annotations

import logging
import os
import sys
import threading
from datetime import datetime
from pathlib import Path

LOG_DIR = Path(__file__).resolve().parents[2] / "logs"  # <repo>/logs
KEEP = 20
MAX_BYTES = 20 * 1024 * 1024
DEFAULT_TAG = "tts"


def prune_logs(tag: str = DEFAULT_TAG, log_dir: Path | None = None) -> None:
    log_dir = log_dir or LOG_DIR
    # "<tag>-<digits>..." only: tag "tts" must not prune "tts-x" files of a
    # different tag that happens to share the prefix.
    logs = sorted((p for p in log_dir.glob(f"{tag}-*.log")
                   if p.name[len(tag) + 1:len(tag) + 2].isdigit()),
                  key=lambda p: p.name, reverse=True)
    for old in logs[KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass


class RepeatCap(logging.Filter):
    """Pass each (logger, level, template) `burst` times, then every
    `every`-th occurrence with a suppression note."""

    def __init__(self, burst: int = 200, every: int = 100) -> None:
        super().__init__()
        self.burst = burst
        self.every = every
        self._counts: dict[tuple, int] = {}
        self._lock = threading.Lock()

    def filter(self, record: logging.LogRecord) -> bool:
        key = (record.name, record.levelno, str(record.msg))
        with self._lock:
            n = self._counts.get(key, 0) + 1
            self._counts[key] = n
        if n <= self.burst:
            return True
        if (n - self.burst) % self.every:
            return False
        # Note appended outside the %-template so args still format.
        record.msg = (f"{record.getMessage()} [repeat cap: {self.every - 1} "
                      f"similar lines suppressed, {n} so far]")
        record.args = None
        return True


class CappedFileHandler(logging.FileHandler):
    """FileHandler that stops writing once the file reaches max_bytes."""

    def __init__(self, path: Path, max_bytes: int = MAX_BYTES) -> None:
        super().__init__(path, encoding="utf-8")
        self.max_bytes = max_bytes
        self._capped = False

    def emit(self, record: logging.LogRecord) -> None:
        if self._capped:
            return
        try:
            size = self.stream.tell() if self.stream else 0
        except (OSError, ValueError):
            size = 0
        if size >= self.max_bytes:
            self._capped = True
            note = logging.makeLogRecord({
                "name": "backend", "levelno": logging.WARNING,
                "levelname": "WARNING",
                "msg": f"log size cap ({self.max_bytes} bytes) reached; "
                       "further lines are dropped from this file"})
            super().emit(note)
            return
        super().emit(record)


def setup_logger() -> logging.Logger:
    to_file = os.getenv("TALKAVATAR_LOGS") != "0"
    tag = os.getenv("TTS_LOG_TAG", DEFAULT_TAG).strip() or DEFAULT_TAG
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    log_path = LOG_DIR / f"{tag}-{stamp}.log"
    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setLevel(logging.INFO)
    handlers: list[logging.Handler] = [console_handler]
    if to_file:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        file_handler = CappedFileHandler(log_path)
        file_handler.addFilter(RepeatCap())
        handlers.insert(0, file_handler)
    logging.basicConfig(
        level=logging.DEBUG if to_file else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )
    # websockets DEBUG = one line per frame in each direction (preview JPEGs
    # at 30 fps, mic levels, audio chunks) plus tracebacks for harmless TCP
    # probes; INFO keeps connects, disconnects and rejected handshakes.
    logging.getLogger("websockets").setLevel(logging.INFO)
    # Pillow writes a line per chunk of every picture it opens.
    logging.getLogger("PIL").setLevel(logging.INFO)
    # kokoro_onnx installs its own stdout handler; drop it so its DEBUG
    # detail (one line per utterance) reaches only our file handler.
    kokoro_log = logging.getLogger("kokoro_onnx")
    for handler in list(kokoro_log.handlers):
        kokoro_log.removeHandler(handler)
    kokoro_log.setLevel(logging.DEBUG)
    # phonemizer's espeak backend emits a harmless "words count mismatch"
    # WARNING for some sentences; keep real problems (ERROR) visible.
    logging.getLogger("phonemizer").setLevel(logging.ERROR)
    # Route DeprecationWarning etc. through logging so they reach the file.
    logging.captureWarnings(True)
    log = logging.getLogger("backend")
    if to_file:
        log.info("log file: %s", log_path)
        prune_logs(tag)
    else:
        log.info("no log file: logs are off in the app's settings")
    return log
