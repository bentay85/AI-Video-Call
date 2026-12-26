"""Image capture for the vision attachment (R-18).

Two sources, both captured by the backend at the moment the VAD reports the
end of an utterance (voice.py), so the picture matches what the user was
looking at while they spoke:

  * ``desktop`` - a screen region through Pillow's ``ImageGrab`` (already a
    dependency for image decoding). The region is the top-left pixel plus
    width/height; a width or height of 0 means "capture to that screen edge".
    The process is made per-monitor DPI aware first, otherwise Windows
    virtualises the coordinates and the monitor the client names (R-27) would
    not be the pixels it gets. With a `window` it is that one window instead
    (shared_window.py).
  * ``webcam`` - one frame from ``cv2.VideoCapture`` (opencv-python). The
    device handle is kept open between turns because opening a camera costs
    ~1 s; ``warm()`` opens it ahead of the first capture.

A capture failure is never fatal: the caller keeps the turn and simply does
without the image, so every failure path raises `CaptureError` with a
message meant for the log and the UI tooltip.

The same objects also feed the user's own tile in the call (R-21): the preview
thread grabs the webcam ~30 times a second (`to_jpeg` shrinks and encodes the
frame small). `Webcam` serializes its reads with a lock, because camera handles
are single-user - one handle, two threads. The handle outlives a connection for
HAND_OVER_S (`_Cameras`), so the camera streams on while the app changes pages.
"""
from __future__ import annotations

import io
import logging
import sys
import threading
import time
from typing import Optional

import numpy as np

from . import shared_window

logger = logging.getLogger("backend.capture")

OFF = "off"
DESKTOP = "desktop"
WEBCAM = "webcam"
SOURCES = (OFF, DESKTOP, WEBCAM)

# What the model gets unless the settings say otherwise (R-21): its time to
# read a picture grows with the pixels, and it reads one every second while
# the user speaks.
DEFAULT_MAX_PX = 500_000
LARGEST_MAX_PX = 2_000_000   # the most the settings offer

# The user's tile is at most 560 px wide (R-21), so its frames are
# scaled down much further than the model's image: at 30 fps the bytes matter.
PREVIEW_MAX_PX = 480_000

# Each page of the app has a connection of its own. How long the camera stays
# open for the next one when a connection ends with the camera on.
HAND_OVER_S = 5.0

_dpi_aware_done = False


class CaptureError(Exception):
    """Capture impossible (bad region, no camera, library missing)."""


def normalize_source(value) -> str:
    """Settings-UI value -> a known source name ("" / junk -> "off")."""
    source = str(value or OFF).strip().lower()
    if source not in SOURCES:
        if source not in ("", "none"):
            logger.warning("unknown vision source %r; using %r", value, OFF)
        return OFF
    return source


def ensure_dpi_aware() -> None:
    """Make this process per-monitor DPI aware (Windows), once.

    Without it, a scaled desktop reports logical pixels: on a 150% display
    "x=100" would grab the wrong spot, and a region given in real pixels
    would come out too small.
    """
    global _dpi_aware_done
    if _dpi_aware_done or not sys.platform.startswith("win"):
        return
    _dpi_aware_done = True
    try:
        import ctypes
        try:
            # PROCESS_PER_MONITOR_DPI_AWARE = 2 (Windows 8.1+). Already
            # aware: returns E_ACCESSDENIED, which is fine.
            res = ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except AttributeError:
            res = 0 if ctypes.windll.user32.SetProcessDPIAware() else 1
        logger.info("desktop capture: DPI awareness set (result %s)", res)
    except Exception:
        logger.exception("desktop capture: could not set DPI awareness "
                         "(screen pixel coordinates may be scaled)")


def _grab_all_screens(bbox=None):
    from PIL import ImageGrab
    return ImageGrab.grab(bbox=bbox, all_screens=True)


def _virtual_desktop_rect() -> tuple[int, int, int, int]:
    """(left, top, right, bottom) of the whole multi-monitor desktop, in
    real screen pixels. Windows reports it directly; left/top are negative
    when a monitor sits left of or above the primary one (B-6: the old
    clamp to 0 made those monitors unreachable with the coordinates the
    settings UI shows)."""
    if sys.platform.startswith("win"):
        try:
            import ctypes
            user32 = ctypes.windll.user32
            left = user32.GetSystemMetrics(76)   # SM_XVIRTUALSCREEN
            top = user32.GetSystemMetrics(77)    # SM_YVIRTUALSCREEN
            wide = user32.GetSystemMetrics(78)   # SM_CXVIRTUALSCREEN
            high = user32.GetSystemMetrics(79)   # SM_CYVIRTUALSCREEN
            if wide > 0 and high > 0:
                return left, top, left + wide, top + high
            logger.warning("GetSystemMetrics reported %dx%d virtual desktop "
                           "at %d,%d; falling back to a full grab",
                           wide, high, left, top)
        except Exception:
            logger.exception("could not read the virtual desktop size; "
                             "falling back to a full grab")
    full = _grab_all_screens()
    return 0, 0, full.width, full.height


_pillow_fallback_logged = False


def _grab_region(bbox: tuple[int, int, int, int]) -> np.ndarray:
    """RGB uint8 array (H, W, 3) of exactly that absolute-pixel rectangle.

    mss BitBlts only the requested region. Pillow's win32 grab has no
    region mode - `bbox=` copies the whole virtual desktop and crops
    afterwards - which at 30 fps on a 4K or multi-monitor desktop is tens
    of MB per frame in the same process as the mic/VAD threads
    (B-6). Pillow stays as a fallback if mss is unavailable.
    """
    global _pillow_fallback_logged
    left, top, right, bottom = bbox
    try:
        import mss
        # mss 10.2 renamed the factory to MSS (mss.mss is deprecated)
        factory = getattr(mss, "MSS", None) or mss.mss
        with factory() as sct:
            shot = sct.grab({"left": left, "top": top,
                             "width": right - left, "height": bottom - top})
            return np.frombuffer(shot.rgb, dtype=np.uint8).reshape(
                (shot.height, shot.width, 3))
    except ImportError:
        if not _pillow_fallback_logged:
            _pillow_fallback_logged = True
            logger.warning("mss is not installed: desktop capture falls back "
                           "to grabbing (and cropping) the whole desktop")
    from PIL import Image
    return np.asarray(_grab_all_screens(bbox=bbox).convert("RGB"),
                      dtype=np.uint8)


_last_logged_geometry: tuple | None = None


def grab_desktop(x: int = 0, y: int = 0, width: int = 0, height: int = 0,
                 max_px: int = DEFAULT_MAX_PX) -> np.ndarray:
    """Capture a desktop region -> RGB uint8 array (H, W, 3).

    `x`/`y` are the top-left pixel, `width`/`height` the size; 0 extends to
    that edge of the (virtual) desktop. Coordinates are absolute screen
    pixels of the whole virtual desktop (Windows SM_XVIRTUALSCREEN space),
    so a monitor left of the primary one is addressed with negative x, and
    a monitor above it with negative y - the same space Godot's window
    positions live in (B-6).
    """
    ensure_dpi_aware()
    v_left, v_top, v_right, v_bottom = _virtual_desktop_rect()
    left, top = int(x), int(y)
    right = left + int(width) if int(width) > 0 else v_right
    bottom = top + int(height) if int(height) > 0 else v_bottom
    left = max(v_left, min(left, v_right))
    top = max(v_top, min(top, v_bottom))
    right = max(v_left, min(right, v_right))
    bottom = max(v_top, min(bottom, v_bottom))
    if right - left < 8 or bottom - top < 8:
        raise CaptureError(
            f"capture area {left},{top}-{right},{bottom} is empty on a "
            f"{v_right - v_left}x{v_bottom - v_top} desktop at "
            f"{v_left},{v_top} - check X/Y/width/height")
    region = _grab_region((left, top, right, bottom))
    # Logged when the geometry changes, not per grab: the live preview
    # grabs 30 times a second and used to write two lines per frame.
    geometry = (left, top, right, bottom, v_left, v_top, v_right, v_bottom,
                max_px)
    global _last_logged_geometry
    if geometry != _last_logged_geometry:
        _last_logged_geometry = geometry
        logger.info("desktop capture: area x=%d y=%d w=%d h=%d of %dx%d "
                    "desktop at %d,%d (max %s px)", left, top, right - left,
                    bottom - top, v_right - v_left, v_bottom - v_top, v_left,
                    v_top, max_px or "full")
    return np.asarray(downscale(region, max_px), dtype=np.uint8)


def downscale(frame: np.ndarray, max_px: int) -> np.ndarray:
    """Shrink an RGB array so it holds at most `max_px` pixels (0 = keep).

    Keeps the aspect ratio; used for both the model's image (R-21) and
    the much smaller preview frames.
    """
    frame = np.ascontiguousarray(frame, dtype=np.uint8)
    h, w = int(frame.shape[0]), int(frame.shape[1])
    if not max_px or w * h <= max_px:
        return frame
    scale = (float(max_px) / (w * h)) ** 0.5
    size = (max(1, int(w * scale)), max(1, int(h * scale)))
    from PIL import Image
    image = Image.fromarray(frame).resize(size)
    return np.ascontiguousarray(np.asarray(image, dtype=np.uint8))


def to_jpeg(frame: np.ndarray, max_px: int = PREVIEW_MAX_PX,
            quality: int = 72) -> bytes:
    """RGB array -> JPEG bytes for the preview panel (R-21).

    JPEG because it is small enough to ship ~30 frames per second as base64
    in a websocket frame, and Godot decodes it with one built-in call.
    """
    from PIL import Image
    frame = downscale(np.ascontiguousarray(frame, dtype=np.uint8), max_px)
    buf = io.BytesIO()
    Image.fromarray(frame).save(buf, "JPEG", quality=int(quality))
    return buf.getvalue()


def list_cameras() -> list[tuple[int, str]]:
    """(index, name) of every connected camera, for the picker on the Setup
    page (R-28). In Media Foundation's order, which is what a `Webcam` index
    counts on Windows. Takes ~1 ms and opens none of them."""
    import cv2
    from cv2_enumerate_cameras import enumerate_cameras
    return [(int(c.index), str(c.name))
            for c in enumerate_cameras(cv2.CAP_MSMF)]


class Webcam:
    """One webcam, device handle kept open between captures.

    `index` is the cv2 device index (0 = the first camera). The object is
    injectable in tests, so opencv-python never needs to be imported there.

    A camera handle delivers frames to one reader at a time, but the turn
    capture (VAD thread) and the live preview (preview thread) share it, so
    every access takes `self._lock`.
    """

    def __init__(self, index: int = 0) -> None:
        self.index = int(index)
        self._cap = None
        self._cv2 = None
        self._lock = threading.Lock()

    def _import_cv2(self):
        if self._cv2 is None:
            try:
                import cv2
            except ImportError as exc:
                raise CaptureError(
                    "webcam capture needs opencv-python "
                    f"(uv add opencv-python): {exc}") from exc
            self._cv2 = cv2
        return self._cv2

    def _open(self) -> None:
        if self._cap is not None:
            return
        cv2 = self._import_cv2()
        t0 = time.perf_counter()
        cap = cv2.VideoCapture(self.index)
        if not cap.isOpened():
            cap.release()
            raise CaptureError(
                f"could not open webcam index {self.index} - is a camera "
                "connected, and not busy in another app?")
        self._cap = cap
        logger.info("webcam %d opened in %.2fs (%dx%d)", self.index,
                    time.perf_counter() - t0,
                    int(cap.get(cv2.CAP_PROP_FRAME_WIDTH)),
                    int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT)))

    def grab(self, max_px: int = DEFAULT_MAX_PX) -> np.ndarray:
        with self._lock:
            return self._grab_locked(max_px)

    def _grab_locked(self, max_px: int) -> np.ndarray:
        cv2 = self._import_cv2()
        if self._cap is None:
            self._open()
        ok, frame = self._cap.read()
        if not ok:
            # Cameras regularly need a re-open after a sleep/unplug cycle.
            logger.warning("webcam %d read failed; reopening once", self.index)
            self._close_locked()
            self._open()
            ok, frame = self._cap.read()
        if not ok or frame is None:
            raise CaptureError(f"webcam index {self.index} opened but "
                               "delivered no frame")
        rgb = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
        return np.ascontiguousarray(downscale(rgb, max_px), dtype=np.uint8)

    def warm(self) -> bool:
        """Open the camera and drop a few frames (exposure/white balance
        settle) so the first real capture is fast and not dark."""
        with self._lock:
            try:
                self._open()
                for _ in range(3):
                    self._cap.read()
                return True
            except CaptureError:
                logger.exception("webcam warm-up failed")
                return False

    def close(self) -> None:
        with self._lock:
            self._close_locked()

    def _close_locked(self) -> None:
        if self._cap is not None:
            try:
                self._cap.release()
            except Exception:
                logger.exception("webcam release failed")
            self._cap = None


class _Cameras:
    """The open cameras of this process, by index, and who uses each. A camera
    closes with its last user, or a little later if that one hands it over."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._cams: dict[int, Webcam] = {}
        self._users: dict[int, set] = {}
        self._timers: dict[int, threading.Timer] = {}
        self._off: set[int] = set()   # switched off since the last take()

    def take(self, index: int, user) -> Webcam:
        with self._lock:
            timer = self._timers.pop(index, None)
            if timer is not None:
                timer.cancel()
                logger.info("webcam %d: the next connection goes on with it",
                            index)
            self._off.discard(index)
            self._users.setdefault(index, set()).add(user)
            if index not in self._cams:
                self._cams[index] = Webcam(index)
            return self._cams[index]

    def release(self, index: int, user, linger: float = 0.0) -> None:
        with self._lock:
            users = self._users.setdefault(index, set())
            users.discard(user)
            if not linger:
                self._off.add(index)
            if users or index not in self._cams:
                return   # closes with the last one
            if index in self._off:
                self._cams[index].close()
                return
            timer = threading.Timer(linger, self._expire, (index,))
            timer.daemon = True
            self._timers[index] = timer
            timer.start()

    def _expire(self, index: int) -> None:
        with self._lock:
            if self._timers.get(index) is not threading.current_thread():
                return   # taken over at the last moment
            del self._timers[index]
            self._cams[index].close()
            logger.info("webcam %d closed: nobody went on with it", index)


_cameras = _Cameras()


class FrameCapture:
    """The conversation's image source, configured from the settings UI.

    Everything is injectable (webcam object) so the wiring is testable
    without a camera or a desktop.
    """

    def __init__(self, source: str = OFF, x: int = 0, y: int = 0,
                 width: int = 0, height: int = 0, camera: int = 0,
                 webcam: Optional[Webcam] = None) -> None:
        self.source = normalize_source(source)
        self.x, self.y = int(x), int(y)
        self.width, self.height = int(width), int(height)
        self.camera = int(camera)
        # One window instead of the desktop region, 0 = none (R-27), and the
        # process it belonged to when it was chosen.
        self.window = self._window_pid = 0
        self.max_px = DEFAULT_MAX_PX   # of the pictures for the model
        # The user's camera is on although the model gets the screen (R-26).
        self.self_view = False
        self._webcam = webcam
        # An injected one (as tests do) is closed but never replaced; others
        # are shared through _cameras.
        self._injected = webcam is not None
        self._over = False   # handed over: this connection is done

    def shown(self) -> set[str]:
        """The sources whose live picture the app shows."""
        return ({self.source} if self.source != OFF else set()) \
            | ({WEBCAM} if self.self_view else set())

    def _ensure_webcam(self) -> Webcam:
        if self._injected:
            return self._webcam
        if self._webcam is not None and self._webcam.index != self.camera:
            # A different camera was picked: the open handle is the old one.
            self.close()
        if self._webcam is None:
            self._webcam = _cameras.take(self.camera, self)
        return self._webcam

    def set_options(self, opts: dict) -> None:
        """Apply the settings UI's vision options; keys this source does not
        use are ignored (a hand-built frame never raises).

        Called by the voice session (voice.py) and by the server for the
        shared capture (R-21).
        """
        changed = []
        opts = opts or {}
        if "window" in opts:
            # Before the source: no picture of the whole screen in between.
            try:
                window = int(opts["window"])
            except (TypeError, ValueError):
                logger.warning("vision option window=%r is not a number; "
                               "ignored", opts["window"])
                window = self.window
            if window != self.window:
                self._window_pid = shared_window.owner(window) if window else 0
                self.window = window
                changed.append(f"window={window}")
        if "source" in opts:
            new = normalize_source(opts["source"])
            if new != self.source:
                changed.append(f"source={new}")
                self.source = new
        if "self_view" in opts and bool(opts["self_view"]) != self.self_view:
            self.self_view = bool(opts["self_view"])
            changed.append(f"self_view={self.self_view}")
        if changed and WEBCAM not in self.shown():
            self.close()   # its light goes off
        for name in ("x", "y", "width", "height", "camera"):
            if name not in opts:
                continue
            try:
                value = int(opts[name])
            except (TypeError, ValueError):
                logger.warning("vision option %s=%r is not a number; ignored",
                               name, opts[name])
                continue
            if value != getattr(self, name):
                changed.append(f"{name}={value}")
                setattr(self, name, value)
        if "megapixels" in opts:
            try:
                max_px = round(float(opts["megapixels"]) * 1_000_000)
                max_px = min(max(max_px, 100_000), LARGEST_MAX_PX)
            except (TypeError, ValueError, OverflowError):
                logger.warning("vision option megapixels=%r is not a number; "
                               "ignored", opts["megapixels"])
                max_px = self.max_px
            if max_px != self.max_px:
                changed.append(f"max_px={max_px}")
                self.max_px = max_px
        if changed:
            logger.info("vision options: %s", " ".join(changed))

    def describe(self) -> str:
        if self.source == DESKTOP and self.window:
            return f"window {self.window}"
        if self.source == DESKTOP:
            area = (f"{self.width}x{self.height} at {self.x},{self.y}"
                    if self.width > 0 and self.height > 0 else
                    f"from {self.x},{self.y} to the screen edge")
            return f"desktop: {area}"
        if self.source == WEBCAM:
            return f"webcam index {self.camera}"
        return "off"

    def grab(self, max_px: Optional[int] = None,
             source: Optional[str] = None) -> Optional[np.ndarray]:
        """The current image (None = source off): of the source the model
        gets, or of `source` for the preview.

        `max_px` is the pixel budget; the default is the model's
        (`megapixels`, R-21), the preview thread passes its much smaller one.
        """
        budget = self.max_px if max_px is None else int(max_px)
        source = source or self.source
        if source not in self.shown() or self._over:
            return None
        if source == DESKTOP and self.window:
            ensure_dpi_aware()
            return downscale(shared_window.grab_window(
                self.window, self._window_pid), budget)
        if source == DESKTOP:
            return grab_desktop(self.x, self.y, self.width, self.height,
                                max_px=budget)
        cam = self._ensure_webcam()
        frame = cam.grab(max_px=budget)
        if WEBCAM not in self.shown():
            # Switched off meanwhile, and this grab may have opened it again.
            if self._injected:
                cam.close()
            else:
                _cameras.release(cam.index, self)
            return None
        return frame

    def warm(self) -> bool:
        """Pre-open the camera (a webcam capture at end-of-speech should not
        pay the ~1 s device-open cost)."""
        if WEBCAM not in self.shown() or self._over:
            return False
        return self._ensure_webcam().warm()

    def close(self) -> None:
        self._release(0.0)

    def hand_over(self) -> None:
        """This connection ends. A camera that is on stays open a little, for
        the page the app opens next."""
        self._over = True
        self._release(HAND_OVER_S)

    def _release(self, linger: float) -> None:
        if self._injected:
            self._webcam.close()
        elif self._webcam is not None:
            cam, self._webcam = self._webcam, None
            _cameras.release(cam.index, self, linger)
