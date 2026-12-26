"""Tests for the R-18 vision capture (desktop region + webcam).

No screen and no camera are needed: the Pillow grab and the cv2 device are
replaced by fakes, so the region math, the error handling and the
source-selection wiring all run deterministically.
"""
from __future__ import annotations

import numpy as np
import pytest
import time
from PIL import Image

from src import capture as cap


def fake_desktop(monkeypatch, width: int = 1920, height: int = 1080,
                 left: int = 0, top: int = 0):
    """Stand-in for the region grab (capture._grab_region) plus the
    matching virtual-desktop rect: a gradient keyed by ABSOLUTE screen
    coordinates, so a wrong rectangle is visible in the pixel values.
    The bbox each grab asked for is recorded (B-6: the grab must be for
    the requested region only, and negative coordinates must reach the
    grabber unclamped)."""
    grabbed: list[tuple[int, int, int, int]] = []

    def _region(bbox):
        grabbed.append(bbox)
        l, t, r, b = bbox
        arr = np.zeros((b - t, r - l, 3), np.uint8)
        arr[:, :, 0] = (np.arange(l, r)[None, :] % 251).astype(np.uint8)
        arr[:, :, 1] = (np.arange(t, b)[:, None] % 249).astype(np.uint8)
        return arr

    monkeypatch.setattr(cap, "_grab_region", _region)
    monkeypatch.setattr(cap, "_virtual_desktop_rect",
                        lambda: (left, top, left + width, top + height))
    return grabbed


def test_normalize_source():
    assert cap.normalize_source("Desktop") == cap.DESKTOP
    assert cap.normalize_source("WEBCAM") == cap.WEBCAM
    assert cap.normalize_source("") == cap.OFF
    assert cap.normalize_source(None) == cap.OFF
    assert cap.normalize_source("screen") == cap.OFF   # unknown -> off


def test_grab_desktop_whole_screen_with_zero_size(monkeypatch):
    fake_desktop(monkeypatch, 800, 600)   # under the downscale budget
    image = cap.grab_desktop(0, 0, 0, 0)
    assert image.shape == (600, 800, 3)
    assert image.dtype == np.uint8


def test_grab_desktop_region_is_the_requested_pixels(monkeypatch):
    fake_desktop(monkeypatch)
    image = cap.grab_desktop(100, 200, 64, 32)
    assert image.shape == (32, 64, 3)
    # the fake desktop encodes x in R and y in G: the crop starts at 100,200
    assert int(image[0, 0, 0]) == 100 and int(image[0, 0, 1]) == 200
    assert int(image[-1, -1, 0]) == (163) % 251


def test_grab_desktop_to_the_right_and_bottom_edges(monkeypatch):
    fake_desktop(monkeypatch)
    image = cap.grab_desktop(1800, 1000, 0, 0)
    assert image.shape == (80, 120, 3)


def test_grab_desktop_clamps_to_the_screen(monkeypatch):
    fake_desktop(monkeypatch, 800, 600)
    image = cap.grab_desktop(700, 550, 4000, 4000)
    assert image.shape == (50, 100, 3)


def test_grab_desktop_off_screen_raises(monkeypatch):
    fake_desktop(monkeypatch, 800, 600)
    with pytest.raises(cap.CaptureError) as exc:
        cap.grab_desktop(5000, 5000, 200, 200)
    assert "empty" in str(exc.value)


def test_grab_desktop_downscales_large_regions(monkeypatch):
    fake_desktop(monkeypatch, 3840, 2160)
    image = cap.grab_desktop(0, 0, 3840, 2160, max_px=40_000)
    assert image.shape[0] * image.shape[1] <= 40_000 * 1.05


def test_grab_desktop_grabs_only_the_requested_region(monkeypatch):
    """B-6: the old code copied the whole virtual desktop every frame and
    cropped afterwards; at 30 fps preview that is tens of MB per frame on
    a 4K/multi-monitor desktop. Exactly one grab, for the exact region."""
    grabbed = fake_desktop(monkeypatch, 3840, 2160)
    image = cap.grab_desktop(100, 200, 64, 32)
    assert image.shape == (32, 64, 3)
    assert grabbed == [(100, 200, 164, 232)], \
        "the grab must be for the region, not the whole desktop"


def test_grab_desktop_negative_coordinates(monkeypatch):
    """B-6: with a monitor left of the primary one its pixels live at
    negative x (Windows SM_XVIRTUALSCREEN space, the space Godot reports
    window positions in). The old clamp to 0 silently grabbed the wrong
    monitor; the numbers the user sees must reach the grabber unclamped."""
    # virtual desktop: a second monitor from x=-1920..0, primary 0..1920
    grabbed = fake_desktop(monkeypatch, 3840, 1080, left=-1920)
    image = cap.grab_desktop(-1920, 0, 64, 32)
    assert grabbed == [(-1920, 0, -1856, 32)]
    # the fake encodes absolute x in R: pixel (0,0) is at x=-1920
    assert int(image[0, 0, 0]) == (-1920) % 251
    assert image.shape == (32, 64, 3)
    # width 0 still extends to the right edge of the VIRTUAL desktop
    image = cap.grab_desktop(-100, 0, 0, 0)
    assert grabbed[-1] == (-100, 0, 1920, 1080)


def test_mss_backend_smoke():
    """Real-backend smoke test for B-6 (no fakes): the virtual-desktop
    rect and a 16x16 mss region grab. Skipped when there is no desktop
    (headless CI) - the user runs it as part of the app anyway."""
    from src.capture import _grab_region, _virtual_desktop_rect
    left, top, right, bottom = _virtual_desktop_rect()
    assert right - left > 0 and bottom - top > 0
    try:
        arr = _grab_region((left, top, left + 16, top + 16))
    except OSError as exc:
        pytest.skip(f"no desktop to grab: {exc}")
    assert arr.shape == (16, 16, 3)
    assert arr.dtype == np.uint8


class FakeCam:
    """Minimal webcam stand-in: reads succeed or fail as scripted."""

    def __init__(self, frames=1, size=(6, 8)):
        self.frames = frames
        self.size = size
        self.reads = 0
        self.opens = 0
        self.releases = 0
        self.index = 0

    def grab(self, max_px=cap.DEFAULT_MAX_PX):
        self.reads += 1
        if self.reads > self.frames:
            raise cap.CaptureError("camera delivered no frame")
        h, w = self.size
        return cap.downscale(np.full((h, w, 3), 42, np.uint8), max_px)

    def warm(self):
        self.opens += 1
        return True

    def close(self):
        self.releases += 1


class FakeDeviceWebcam(cap.Webcam):
    """The real Webcam class with a fake cv2 device object."""

    class _Cap:
        def __init__(self, ok_reads: int, size=(6, 8)):
            self.ok_reads = ok_reads
            self.size = size
            self.released = False
            self.is_open = True

        def isOpened(self):
            return self.is_open

        def read(self):
            if self.ok_reads <= 0:
                return False, None
            self.ok_reads -= 1
            h, w = self.size
            frame = np.full((h, w, 3), 7, np.uint8)  # BGR, as cv2 returns
            return True, frame

        def get(self, prop):
            return self.size[1]

        def release(self):
            self.released = True
            self.is_open = False

    class _Cv2:
        COLOR_BGR2RGB = 1
        CAP_PROP_FRAME_WIDTH = 3
        CAP_PROP_FRAME_HEIGHT = 4
        INTER_AREA = 1

        def __init__(self, cap_obj):
            self.cap_obj = cap_obj
            self.opens = 0

        def VideoCapture(self, index):
            self.opens += 1
            return self.cap_obj

        def cvtColor(self, frame, code):
            return frame[:, :, ::-1]          # BGR -> RGB

        def resize(self, frame, size, interpolation=None):
            return frame[: size[1], : size[0]]

    def __init__(self, index: int = 0, ok_reads: int = 1):
        super().__init__(index)
        self.device = FakeDeviceWebcam._Cap(ok_reads)
        self._cv2 = FakeDeviceWebcam._Cv2(self.device)


def test_webcam_grabs_and_converts_one_frame():
    cam = FakeDeviceWebcam(ok_reads=3)
    image = cam.grab()
    assert image.shape == (6, 8, 3)
    assert cam.device.is_open, "the device handle stays open between turns"
    again = cam.grab()
    assert again.shape == (6, 8, 3)
    assert cam._cv2.opens == 1, "the camera is opened once, not per capture"
    cam.close()
    assert cam.device.released
    assert cam._cap is None


def test_webcam_reopens_once_when_a_read_fails():
    cam = FakeDeviceWebcam(ok_reads=1)
    assert cam.grab().shape == (6, 8, 3)
    # the next read fails; the re-open creates a fresh working device
    cam._cv2.cap_obj = FakeDeviceWebcam._Cap(1)
    image = cam.grab()
    assert image.shape == (6, 8, 3)
    assert cam._cv2.opens == 2


def test_webcam_open_failure_raises_capture_error():
    cam = FakeDeviceWebcam(ok_reads=0)
    cam.device.is_open = False
    with pytest.raises(cap.CaptureError) as exc:
        cam.grab()
    assert "could not open webcam" in str(exc.value)


def test_webcam_serializes_reads_from_two_threads():
    """The turn capture (VAD thread) and the live preview (preview thread)
    share one camera handle, and a camera delivers frames to one reader."""
    import threading

    class BusyCap(FakeDeviceWebcam._Cap):
        def __init__(self):
            super().__init__(ok_reads=200, size=(4, 4))
            self.active = 0
            self.max_active = 0

        def read(self):
            self.active += 1
            self.max_active = max(self.max_active, self.active)
            time.sleep(0.002)          # long enough to overlap a racy reader
            self.active -= 1
            return True, np.zeros((4, 4, 3), np.uint8)

    cam = FakeDeviceWebcam(ok_reads=200)
    cam.device = BusyCap()
    cam._cv2 = FakeDeviceWebcam._Cv2(cam.device)
    threads = [threading.Thread(target=lambda: [cam.grab() for _ in range(12)])
               for _ in range(3)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert cam.device.max_active == 1, "two readers would corrupt the frames"
    assert cam._cv2.opens == 1, "one handle for all threads"


def test_frame_capture_off_sends_nothing():
    fc = cap.FrameCapture("off", webcam=FakeCam())
    assert fc.grab() is None
    assert fc.warm() is False
    assert fc.describe() == "off"


def test_frame_capture_uses_the_webcam_source():
    cam = FakeCam()
    fc = cap.FrameCapture("webcam", camera=1, webcam=cam)
    assert fc.grab().shape == (6, 8, 3)
    assert fc.warm() is True
    assert fc.describe() == "webcam index 1"


def test_frame_capture_desktop_source_regions(monkeypatch):
    fake_desktop(monkeypatch, 900, 500)   # small enough to avoid downscaling
    fc = cap.FrameCapture("desktop", x=10, y=20, width=100, height=50)
    assert fc.grab().shape == (50, 100, 3)
    assert fc.describe() == "desktop: 100x50 at 10,20"
    fc.set_options({"width": 0, "height": 0})
    # from 10,20 to the screen edge: the area is what is left of the screen
    assert fc.grab().shape == (480, 890, 3)
    assert fc.describe() == "desktop: from 10,20 to the screen edge"


def test_frame_capture_desktop_downscales_a_full_screen(monkeypatch):
    """The model is fed at most 0.5 megapixels (R-21): a whole 4K desktop is
    scaled down to save time, bandwidth and model work."""
    fake_desktop(monkeypatch, 3840, 2160)
    fc = cap.FrameCapture("desktop")
    image = fc.grab()
    assert cap.DEFAULT_MAX_PX == 500_000
    assert image.shape[0] * image.shape[1] <= cap.DEFAULT_MAX_PX * 1.05
    assert image.shape != (2160, 3840, 3)


def test_one_window_is_shared_instead_of_the_screen(monkeypatch):
    """R-27: nothing of the screen may be in it, whatever goes wrong."""
    grabbed = fake_desktop(monkeypatch, 900, 500)
    asked = []

    def grab_window(window, pid):
        asked.append((window, pid))
        if window == 13:
            raise cap.shared_window.WindowError("the shared window was closed")
        return np.full((2000, 1000, 3), 9, np.uint8)
    monkeypatch.setattr(cap.shared_window, "grab_window", grab_window)
    monkeypatch.setattr(cap.shared_window, "owner", lambda window: window * 100)
    fc = cap.FrameCapture()
    fc.set_options({"source": "desktop", "window": 12, "width": 900,
                    "height": 500})
    image = fc.grab()
    assert image.shape == (1000, 500, 3) and image.max() == 9
    assert asked == [(12, 1200)] and fc.describe() == "window 12"
    fc.set_options({"window": 13})
    with pytest.raises(cap.shared_window.WindowError):
        fc.grab()
    fc.set_options({"window": "junk"})
    assert fc.window == 13 and not grabbed, "never the screen instead"
    fc.set_options({"window": 0})
    assert fc.grab().shape == (500, 900, 3) and len(grabbed) == 1


def test_the_picture_size_is_a_setting(monkeypatch, caplog):
    fake_desktop(monkeypatch, 2560, 1440)
    fc = cap.FrameCapture("desktop")
    for given, most in ((1.0, 1_000_000), (0.2, 200_000), (99, 2_000_000),
                        (0, 100_000), ("big", 100_000), (None, 100_000)):
        fc.set_options({"megapixels": given})
        assert fc.max_px == most
        h, w = fc.grab().shape[:2]
        assert 0.97 * most < h * w <= most
    assert "not a number" in caplog.text


def test_frame_capture_grab_takes_a_smaller_budget_for_the_preview():
    """The preview panel needs far fewer pixels than the model (R-21)."""
    fc = cap.FrameCapture("webcam", webcam=FakeCam(size=(720, 1280), frames=2))
    fc.set_options({"megapixels": 1})
    full = fc.grab()
    assert full.shape == (720, 1280, 3)
    small = fc.grab(max_px=cap.PREVIEW_MAX_PX)
    assert small.shape[0] * small.shape[1] <= cap.PREVIEW_MAX_PX * 1.05
    assert small.shape[0] < full.shape[0]


def test_frame_capture_settings_update_in_place():
    fc = cap.FrameCapture("off")
    fc.set_options({"source": "webcam", "x": 5, "camera": 2})
    assert (fc.source, fc.x, fc.camera) == ("webcam", 5, 2)
    fc.set_options({"source": "Desktop"})   # case-insensitive, partial ok
    assert fc.source == cap.DESKTOP
    assert fc.x == 5, "keys that are absent keep their value"


def test_frame_capture_ignores_unknown_and_broken_settings():
    """A hand-written settings.json or a stray frame key must not raise: the
    vision feature stays usable, the bad value is just logged away."""
    fc = cap.FrameCapture("off")
    fc.set_options({"nonsense": 1, "fps": 30, "width": "abc", "x": "42"})
    assert fc.source == cap.OFF
    assert fc.width == 0 and fc.x == 42
    fc.set_options(None)
    assert fc.source == cap.OFF


def test_frame_capture_closes_the_camera_when_leaving_webcam():
    cam = FakeCam()
    fc = cap.FrameCapture("webcam", webcam=cam)
    fc.set_options({"source": "off"})
    assert cam.releases == 1


def test_camera_and_screen_are_on_at_the_same_time(monkeypatch):
    """R-26: the model gets the screen, the app shows both."""
    fake_desktop(monkeypatch, 100, 60)
    cam = FakeCam(frames=9)
    fc = cap.FrameCapture("webcam", webcam=cam)
    fc.set_options({"source": "desktop", "self_view": True})
    assert cam.releases == 0, "the camera stays open"
    assert fc.grab().shape == (60, 100, 3)
    assert fc.grab(source=cap.WEBCAM).shape == (6, 8, 3)
    assert fc.warm() is True
    fc.set_options({"source": "off"})
    assert fc.grab() is None and fc.grab(source=cap.DESKTOP) is None
    assert fc.grab(source=cap.WEBCAM) is not None
    fc.set_options({"self_view": False})
    assert cam.releases == 1 and fc.grab(source=cap.WEBCAM) is None


def test_camera_switched_off_during_a_grab_is_closed_again():
    """The grab under way may have reopened it: its light must not stay on."""
    cam = FakeCam(frames=9)
    fc = cap.FrameCapture("webcam", webcam=cam)
    read = cam.grab

    def grab(max_px):
        fc.set_options({"source": "off"})
        return read(max_px)

    cam.grab = grab
    assert fc.grab() is None
    assert cam.releases == 2


def _shared_camera(monkeypatch, linger=0.15):
    made = []

    def webcam(index):
        made.append(FakeDeviceWebcam(index, ok_reads=99))
        return made[-1]

    monkeypatch.setattr(cap, "Webcam", webcam)
    monkeypatch.setattr(cap, "_cameras", cap._Cameras())
    monkeypatch.setattr(cap, "HAND_OVER_S", linger)
    return made


def _camera_on():
    fc = cap.FrameCapture()
    fc.set_options({"source": "webcam", "self_view": True})
    assert fc.grab() is not None
    return fc


def test_camera_stays_open_from_one_page_to_the_next(monkeypatch):
    """Its light went off and on again with Start Video Call and End call."""
    made = _shared_camera(monkeypatch)
    setup = _camera_on()
    setup.hand_over()
    assert setup.grab() is None and setup.warm() is False
    call = _camera_on()           # the next connection, after the last ended
    time.sleep(0.3)
    back = _camera_on()           # and one that comes before it ends
    call.hand_over()
    time.sleep(0.3)
    assert back.grab() is not None
    assert len(made) == 1 and made[0]._cv2.opens == 1
    assert not made[0].device.released
    back.set_options({"source": "off", "self_view": False})
    assert made[0].device.released, "switched off: at once"


def test_camera_closes_when_no_page_follows(monkeypatch):
    made = _shared_camera(monkeypatch)
    _camera_on().hand_over()
    assert not made[0].device.released
    time.sleep(0.3)
    assert made[0].device.released


def test_camera_switched_off_while_the_last_page_still_ends(monkeypatch):
    made = _shared_camera(monkeypatch, linger=30)
    setup, call = _camera_on(), _camera_on()
    call.set_options({"source": "off", "self_view": False})
    setup.hand_over()
    assert made[0].device.released, "no waiting for yet another page"


def test_downscale_keeps_aspect_and_pixel_budget():
    frame = np.zeros((1080, 1920, 3), np.uint8)
    out = cap.downscale(frame, 480_000)
    assert out.shape[0] * out.shape[1] <= 480_000 * 1.05
    ratio = out.shape[1] / out.shape[0]
    assert abs(ratio - 1920 / 1080) < 0.05, "aspect ratio is kept"
    assert cap.downscale(frame, 0) is frame, "0 budget = untouched"
    small = np.zeros((4, 4, 3), np.uint8)
    assert cap.downscale(small, 480_000) is small


def test_downscale_accepts_a_non_contiguous_array():
    """cv2's BGR->RGB flip returns a reversed view; PIL needs real memory."""
    bgr = np.zeros((6, 8, 3), np.uint8)
    out = cap.downscale(bgr[:, :, ::-1], 40)
    assert out.shape[0] * out.shape[1] <= 40 * 1.05
    assert out.flags["C_CONTIGUOUS"]


def test_to_jpeg_makes_a_real_jpeg_at_the_preview_size():
    frame = np.zeros((720, 1280, 3), np.uint8)
    frame[:, :, 0] = 200
    jpeg = cap.to_jpeg(frame, max_px=cap.PREVIEW_MAX_PX)
    assert jpeg[:2] == b"\xff\xd8", "JPEG magic bytes"
    import io

    image = Image.open(io.BytesIO(jpeg))
    assert image.size[0] * image.size[1] <= cap.PREVIEW_MAX_PX * 1.05
    assert image.size != (1280, 720)


def test_capture_error_message_is_actionable():
    """The message lands in the log and the mic tooltip - it must say what
    to check."""
    cam = FakeCam(frames=0)
    fc = cap.FrameCapture("webcam", webcam=cam)
    with pytest.raises(cap.CaptureError) as exc:
        fc.grab()
    assert "no frame" in str(exc.value)


def test_grab_falls_back_to_pillow_without_mss(monkeypatch):
    import sys
    from PIL import Image
    from src import capture as cap
    asked = []

    def grab_all(bbox=None):
        asked.append(bbox)
        return Image.new("RGB", (4, 2), (10, 20, 30))

    monkeypatch.setitem(sys.modules, "mss", None)   # import mss -> ImportError
    monkeypatch.setattr(cap, "_grab_all_screens", grab_all)
    image = cap._grab_region((0, 0, 4, 2))
    assert asked == [(0, 0, 4, 2)]
    assert image.shape == (2, 4, 3) and tuple(image[0, 0]) == (10, 20, 30)


def test_list_cameras_counts_as_the_webcam_opens_them(monkeypatch):
    """R-28: the numbers must be Media Foundation's, OpenCV's first choice on
    Windows, or another camera than the picked one would open."""
    import sys
    from types import SimpleNamespace
    asked = []

    def enumerate_cameras(api):
        asked.append(api)
        return [SimpleNamespace(index=0, name="Front"),
                SimpleNamespace(index=1, name="Desk")]

    monkeypatch.setitem(sys.modules, "cv2", SimpleNamespace(CAP_MSMF=1400))
    monkeypatch.setitem(sys.modules, "cv2_enumerate_cameras",
                        SimpleNamespace(enumerate_cameras=enumerate_cameras))
    assert cap.list_cameras() == [(0, "Front"), (1, "Desk")]
    assert asked == [1400]


def test_list_cameras_of_this_pc():
    """The real package; how many cameras there are is up to the PC."""
    for index, name in cap.list_cameras():
        assert index >= 0 and name
