"""One window instead of the whole screen (R-27): which there are, and a
picture of one.

Windows draws the window for us (PrintWindow), so the picture has nothing of
what lies over it. Measured 8-22 ms for browsers, Electron apps and Explorer.
A minimised window has no picture. There is never a fallback to the screen: the
user chose not to show that.
"""
from __future__ import annotations

import ctypes as C
import sys
from ctypes import wintypes as W
from pathlib import PureWindowsPath

import numpy as np

_CLOAKED, _FRAME = 14, 9      # DWMWA_CLOAKED, DWMWA_EXTENDED_FRAME_BOUNDS
_EXSTYLE, _TOOL = -20, 0x80   # GWL_EXSTYLE, WS_EX_TOOLWINDOW
_FULL_CONTENT = 2             # PW_RENDERFULLCONTENT: also what the GPU draws
ANSWER_MS = 200
_QUERY = 0x1000               # PROCESS_QUERY_LIMITED_INFORMATION


class WindowError(Exception):
    """No picture of that window; the text is for the user."""


class _BitmapInfo(C.Structure):
    _fields_ = [("size", W.DWORD), ("width", W.LONG), ("height", W.LONG),
                ("planes", W.WORD), ("bits", W.WORD),
                ("compression", W.DWORD), ("image_size", W.DWORD),
                ("x_ppm", W.LONG), ("y_ppm", W.LONG),
                ("used", W.DWORD), ("important", W.DWORD),
                ("colors", W.DWORD * 3)]


_EnumProc = C.WINFUNCTYPE(W.BOOL, W.HWND, W.LPARAM) \
    if sys.platform.startswith("win") else None
_dlls = None


def _api():
    """user32, gdi32, dwmapi, kernel32. Own handles: argument types set on
    ctypes.windll would count for every library in this process."""
    global _dlls
    if _dlls is not None:
        return _dlls
    user, gdi, dwm, kernel = (C.WinDLL(n) for n in (
        "user32", "gdi32", "dwmapi", "kernel32"))
    for function, result, *args in (
            (user.EnumWindows, W.BOOL, _EnumProc, W.LPARAM),
            (user.IsWindow, W.BOOL, W.HWND),
            (user.IsWindowVisible, W.BOOL, W.HWND),
            (user.IsIconic, W.BOOL, W.HWND),
            (user.SendMessageTimeoutW, C.c_ssize_t, W.HWND, W.UINT, W.WPARAM,
             W.LPARAM, W.UINT, W.UINT, C.POINTER(C.c_size_t)),
            (user.GetWindowTextW, C.c_int, W.HWND, W.LPWSTR, C.c_int),
            (user.GetWindowLongW, W.LONG, W.HWND, C.c_int),
            (user.GetWindowThreadProcessId, W.DWORD, W.HWND,
             C.POINTER(W.DWORD)),
            (user.GetWindowRect, W.BOOL, W.HWND, C.POINTER(W.RECT)),
            (user.GetWindowDC, W.HDC, W.HWND),
            (user.ReleaseDC, C.c_int, W.HWND, W.HDC),
            (user.PrintWindow, W.BOOL, W.HWND, W.HDC, W.UINT),
            (gdi.CreateCompatibleDC, W.HDC, W.HDC),
            (gdi.CreateDIBSection, W.HBITMAP, W.HDC, C.POINTER(_BitmapInfo),
             W.UINT, C.POINTER(C.c_void_p), W.HANDLE, W.DWORD),
            (gdi.SelectObject, W.HGDIOBJ, W.HDC, W.HGDIOBJ),
            (gdi.DeleteObject, W.BOOL, W.HGDIOBJ),
            (gdi.DeleteDC, W.BOOL, W.HDC),
            (dwm.DwmGetWindowAttribute, C.c_long, W.HWND, W.DWORD,
             C.c_void_p, W.DWORD),
            (kernel.OpenProcess, W.HANDLE, W.DWORD, W.BOOL, W.DWORD),
            (kernel.QueryFullProcessImageNameW, W.BOOL, W.HANDLE, W.DWORD,
             W.LPWSTR, C.POINTER(W.DWORD)),
            (kernel.CloseHandle, W.BOOL, W.HANDLE)):
        function.restype, function.argtypes = result, args
    _dlls = user, gdi, dwm, kernel
    return _dlls


def owner(window: int) -> int:
    """The process a window belongs to, 0 = there is no such window."""
    pid = W.DWORD()
    _api()[0].GetWindowThreadProcessId(window, C.byref(pid))
    return pid.value


def _program(pid: int) -> str:
    kernel = _api()[3]
    process = kernel.OpenProcess(_QUERY, False, pid)
    if not process:
        return ""
    try:
        path, size = C.create_unicode_buffer(1024), W.DWORD(1024)
        if not kernel.QueryFullProcessImageNameW(process, 0, path,
                                                 C.byref(size)):
            return ""
        return PureWindowsPath(path.value).stem
    finally:
        kernel.CloseHandle(process)


def list_windows(skip_pid: int = 0) -> list[dict]:
    """[{"id", "name", "app", "minimised"}], the one used last first: what the
    user sees in the taskbar, without those of `skip_pid` (this app)."""
    user, _, dwm, _ = _api()
    found = []

    def look(window, _):
        title = C.create_unicode_buffer(256)
        if not user.IsWindowVisible(window) \
                or not user.GetWindowTextW(window, title, 256) \
                or user.GetWindowLongW(window, _EXSTYLE) & _TOOL:
            return True
        cloaked = W.DWORD()   # not shown: suspended or on another desktop
        dwm.DwmGetWindowAttribute(window, _CLOAKED, C.byref(cloaked), 4)
        pid = owner(window)
        if not cloaked.value and pid != skip_pid:
            found.append({"id": int(window), "name": title.value,
                          "app": _program(pid),
                          "minimised": bool(user.IsIconic(window))})
        return True

    user.EnumWindows(_EnumProc(look), 0)
    return found


def grab_window(window: int, pid: int = 0) -> np.ndarray:
    """RGB uint8 array (H, W, 3) of a window without its invisible border.
    `pid` is whom it belonged to when it was chosen: Windows gives the number
    of a closed window to a new one."""
    user, gdi, dwm, _ = _api()
    if not user.IsWindow(window) or pid and owner(window) != pid:
        raise WindowError("the shared window was closed")
    if user.IsIconic(window):
        raise WindowError("the shared window is minimised")
    # PrintWindow would wait for a frozen window, 10 s and more. Asked with an
    # empty message: IsHungAppWindow also says so of an idle Godot editor.
    if not user.SendMessageTimeoutW(window, 0, 0, 0, 0, ANSWER_MS,
                                    C.byref(C.c_size_t())):
        raise WindowError("the shared window does not respond")
    rect, frame = W.RECT(), W.RECT()
    user.GetWindowRect(window, C.byref(rect))
    wide, high = rect.right - rect.left, rect.bottom - rect.top
    if wide < 8 or high < 8:
        raise WindowError("the shared window is too small")
    pixels = _draw(user, gdi, window, wide, high)
    if dwm.DwmGetWindowAttribute(window, _FRAME, C.byref(frame),
                                 C.sizeof(frame)) == 0:
        left, top = max(0, frame.left - rect.left), max(0, frame.top - rect.top)
        inner = pixels[top:frame.bottom - rect.top,
                       left:frame.right - rect.left]
        if inner.size:
            pixels = inner
    if not pixels.any():
        raise WindowError("the shared window gives no picture (some full "
                          "screen games and protected videos do not)")
    return np.ascontiguousarray(pixels)


def _draw(user, gdi, window: int, wide: int, high: int) -> np.ndarray:
    # negative height: the first row is the top one
    info = _BitmapInfo(size=40, width=wide, height=-high, planes=1, bits=32)
    bits = C.c_void_p()
    screen = user.GetWindowDC(window)
    memory = gdi.CreateCompatibleDC(screen)
    bitmap = gdi.CreateDIBSection(screen, C.byref(info), 0, C.byref(bits),
                                  None, 0)
    try:
        if not bitmap:
            raise WindowError("no memory for a picture of the shared window")
        before = gdi.SelectObject(memory, bitmap)
        drawn = user.PrintWindow(window, memory, _FULL_CONTENT)
        gdi.SelectObject(memory, before)
        if not drawn:
            raise WindowError("Windows gives no picture of the shared window")
        raw = np.frombuffer(C.string_at(bits, wide * high * 4), np.uint8)
        return raw.reshape(high, wide, 4)[:, :, 2::-1]   # BGRX -> RGB
    finally:
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(memory)
        user.ReleaseDC(window, screen)
