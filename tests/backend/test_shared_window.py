"""One window as the shared picture (R-27), with the Windows calls faked. The
real ones are tested by tests/godot/test_window.gd, which has a window."""
from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest

from src import shared_window as sw


@pytest.fixture
def window(monkeypatch):
    """A window of 40x30 with an invisible border of 5 left, right, below."""
    state = SimpleNamespace(exists=True, minimised=False, hung=False, pid=9,
                            pixels=np.full((30, 40, 3), 200, np.uint8), drawn=0)

    def rect(_, out):
        r = out._obj
        r.left, r.top, r.right, r.bottom = 100, 50, 140, 80

    def attribute(_, which, out, size):
        r = out._obj
        r.left, r.top, r.right, r.bottom = 105, 50, 135, 75
        return 0

    def draw(*_):
        state.drawn += 1
        return state.pixels
    user = SimpleNamespace(IsWindow=lambda w: state.exists,
                           IsIconic=lambda w: state.minimised,
                           SendMessageTimeoutW=lambda *a: not state.hung,
                           GetWindowRect=rect)
    dwm = SimpleNamespace(DwmGetWindowAttribute=attribute)
    monkeypatch.setattr(sw, "_api", lambda: (user, None, dwm, None))
    monkeypatch.setattr(sw, "owner", lambda w: state.pid)
    monkeypatch.setattr(sw, "_draw", draw)
    return state


def test_the_picture_has_no_invisible_border(window):
    assert sw.grab_window(1, 9).shape == (25, 30, 3)


@pytest.mark.parametrize("change, reason", [
    ({"exists": False}, "closed"), ({"pid": 10}, "closed"),
    ({"minimised": True}, "minimised"), ({"hung": True}, "not respond")])
def test_a_window_without_a_picture_says_why(window, change, reason):
    """pid: the number of a closed window can belong to a new one, which the
    user never chose to show."""
    for name, value in change.items():
        setattr(window, name, value)
    with pytest.raises(sw.WindowError, match=reason):
        sw.grab_window(1, 9)
    assert window.drawn == 0


def test_a_black_picture_is_none(window):
    window.pixels = np.zeros((30, 40, 3), np.uint8)
    with pytest.raises(sw.WindowError, match="no picture"):
        sw.grab_window(1, 9)
