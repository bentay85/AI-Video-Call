"""Live picture of the user's camera, for their tile in the call (R-21).

About 30 frames a second, nothing while the camera is off. Only the backend
can grab them (it owns the camera), so a thread encodes each frame as a small
JPEG and sends it to the client:

    {"type":"preview","source":"webcam","image":"<base64 JPEG>","w":W,"h":H}

Client -> server: {"type":"preview","on":true,"fps":30} (handled in server.py).

Notes:

  * Preview frames are much smaller than the model's image (see
    capture.PREVIEW_MAX_PX): the tile is at most 560 px wide, and 30 fps
    in full size would be pure waste.
  * Frames are DROPPED, never queued, when the connection falls behind
    (`pending` is the sink's queue depth): a live view must stay current, and
    a queue of stale frames would add latency and bandwidth.
  * The same `FrameCapture` serves the turn capture (VAD thread) and this
    thread; `capture.Webcam` serializes camera reads with a lock.
  * Capture failures (camera unplugged) are logged once and
    retried - the preview simply stays on its last frame until it works again.
"""
from __future__ import annotations

import base64
import logging
import threading
import time
from typing import Callable, Optional

from .capture import PREVIEW_MAX_PX, downscale, to_jpeg

log = logging.getLogger("backend.preview")

PREVIEW_FPS = 30.0
MIN_FPS = 1.0
MAX_FPS = 60.0
# Sink queue depth above which a frame is skipped instead of queued.
MAX_INFLIGHT = 6
# How many consecutive failures to log before going quiet (the camera may be
# unplugged for hours; the log must not fill up).
FAIL_LOG_LIMIT = 3


def clamp_fps(value) -> float:
    """Settings/client fps -> a sane frame rate (junk falls back to 30)."""
    try:
        fps = float(value)
    except (TypeError, ValueError):
        return PREVIEW_FPS
    if fps <= 0:
        return PREVIEW_FPS
    return max(MIN_FPS, min(MAX_FPS, fps))


class PreviewStreamer:
    """Grabs `capture` at `fps` and hands JPEG frames to `send`.

    Everything is injectable (`capture`, `send`, `pending`) so the pacing and
    drop behaviour is testable without a screen or a camera.
    """

    def __init__(self, capture, send: Callable[[dict], None], source: str,
                 pending: Optional[Callable[[], int]] = None,
                 fps: float = PREVIEW_FPS, max_px: int = PREVIEW_MAX_PX,
                 quality: int = 72) -> None:
        self.capture = capture
        self.send = send
        self.source = source
        self._pending = pending
        self.fps = clamp_fps(fps)
        self.max_px = int(max_px)
        self.quality = int(quality)
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        # Counters for the log (and for tests).
        self.sent = 0
        self.dropped = 0
        self.failures = 0

    # ------------------------------------------------------------- lifecycle

    def start(self) -> bool:
        """Start the stream; a no-op when it already runs."""
        if self._thread is not None and self._thread.is_alive():
            log.debug("%s preview already running", self.source)
            return False
        self._stop.clear()
        self._thread = threading.Thread(target=self._pump, daemon=True,
                                        name=f"preview-{self.source}")
        self._thread.start()
        log.info("%s preview started: %.1f fps, max_px=%d", self.source,
                 self.fps, self.max_px)
        return True

    def stop(self, timeout: float = 2.0) -> None:
        """Stop the stream and say what it did (one summary log line)."""
        was_running = self._thread is not None and self._thread.is_alive()
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None:
            thread.join(timeout=timeout)
            if thread.is_alive():
                log.warning("preview thread still running %.1fs after stop",
                            timeout)
        if was_running:
            log.info("%s preview stopped: %d frames sent, %d dropped, %d failed",
                     self.source, self.sent, self.dropped, self.failures)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def set_fps(self, fps) -> None:
        self.fps = clamp_fps(fps)

    # ---------------------------------------------------------------- frames

    def send_frame(self) -> bool:
        """One frame: grab, encode, send. False = nothing went out.

        Never raises - a capture or encode failure only counts and logs, so
        the stream survives a camera being unplugged mid-conversation.
        """
        if self._pending is not None:
            try:
                depth = int(self._pending())
            except Exception:
                depth = 0
            if depth > MAX_INFLIGHT:
                self.dropped += 1
                if self.dropped in (1, 50) or self.dropped % 300 == 0:
                    log.warning("preview: %d frames dropped (link is behind)",
                                self.dropped)
                return False
        try:
            frame = self.capture.grab(max_px=self.max_px,
                                      source=self.source)
        except Exception as exc:
            self.failures += 1
            if self.failures <= FAIL_LOG_LIMIT:
                log.exception("%s preview failed: %s", self.source, exc)
            return False
        if frame is None:      # this source is off: nothing to show
            return False
        try:
            # Scale here and report this size: the capture usually already
            # respects max_px, but the frame the client sees is the JPEG's.
            scaled = downscale(frame, self.max_px)
            jpeg = to_jpeg(scaled, max_px=0, quality=self.quality)
        except Exception:
            self.failures += 1
            if self.failures <= FAIL_LOG_LIMIT:
                log.exception("preview JPEG encode failed")
            return False
        self.send({
            "type": "preview",
            "source": self.source,
            "image": base64.b64encode(jpeg).decode("ascii"),
            "w": int(scaled.shape[1]),
            "h": int(scaled.shape[0]),
        })
        self.sent += 1
        if self.sent in (1,) or self.sent % 600 == 0:
            log.info("%s preview: %d frames, latest %dx%d (%d dropped, "
                     "%d failed)", self.source, self.sent, scaled.shape[1], scaled.shape[0],
                     self.dropped, self.failures)
        return True

    def _pump(self) -> None:
        while not self._stop.is_set():
            t0 = time.monotonic()
            self.send_frame()
            interval = 1.0 / self.fps
            left = interval - (time.monotonic() - t0)
            if left > 0:
                # Event.wait (not sleep) so stop() is answered immediately.
                self._stop.wait(left)
            # Slower than the frame time? Start the next cycle now rather
            # than banking a burst of catch-up frames.
