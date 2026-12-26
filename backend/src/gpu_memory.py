"""How much graphics memory a program really holds (R-24).

llama-server neither logs nor answers where it put the model, and falls back
to the CPU without an error. Windows counts the memory on the card for every
process (Task Manager shows the same); nvidia-smi cannot on this kind of
driver, it says N/A.
"""
from __future__ import annotations

import ctypes as C
import logging
import sys
from ctypes import wintypes as W

from .gpu_priority import listener_pid

log = logging.getLogger("backend.gpu")

COUNTER = r"\GPU Process Memory(*)\Dedicated Usage"
UNKNOWN = -1
_LARGE = 0x400        # PDH_FMT_LARGE: 64-bit integers
_MORE_DATA = 0x800007D2


class _Value(C.Structure):
    _fields_ = [("status", W.DWORD), ("value", C.c_longlong)]


class _Item(C.Structure):
    _fields_ = [("name", W.LPWSTR), ("value", _Value)]


def dedicated_by_instance() -> list[tuple[str, int]]:
    """[("pid_<pid>_luid_<adapter>_phys_0", bytes), ...]; takes about 0.25 s."""
    pdh = C.WinDLL("pdh")
    pdh.PdhOpenQueryW.argtypes = [W.LPCWSTR, C.c_void_p, C.c_void_p]
    pdh.PdhAddEnglishCounterW.argtypes = [
        C.c_void_p, W.LPCWSTR, C.c_void_p, C.c_void_p]
    pdh.PdhCollectQueryData.argtypes = [C.c_void_p]
    pdh.PdhCloseQuery.argtypes = [C.c_void_p]
    read = pdh.PdhGetFormattedCounterArrayW
    read.argtypes = [C.c_void_p, W.DWORD, C.c_void_p, C.c_void_p, C.c_void_p]

    def check(status: int, *fine: int) -> None:
        status &= 0xFFFFFFFF
        if status != 0 and status not in fine:
            raise OSError(f"performance counter: status 0x{status:08x}")

    query, counter = C.c_void_p(), C.c_void_p()
    check(pdh.PdhOpenQueryW(None, None, C.byref(query)))
    try:
        check(pdh.PdhAddEnglishCounterW(query, COUNTER, None,
                                        C.byref(counter)))
        check(pdh.PdhCollectQueryData(query))
        size, count = W.DWORD(0), W.DWORD(0)
        check(read(counter, _LARGE, C.byref(size), C.byref(count), None),
              _MORE_DATA)
        if size.value == 0:
            return []
        buf = C.create_string_buffer(size.value)
        check(read(counter, _LARGE, C.byref(size), C.byref(count), buf))
        items = C.cast(buf, C.POINTER(_Item))
        return [(items[i].name, items[i].value.value)
                for i in range(count.value) if items[i].value.status in (0, 1)]
    finally:
        pdh.PdhCloseQuery(query)


def held_by_port(port: int) -> int:
    """Bytes on the graphics card(s) of the program that listens on `port`,
    UNKNOWN if that cannot be found out. Never raises."""
    if sys.platform != "win32":
        return UNKNOWN
    try:
        pid = listener_pid(port)
        if not pid:
            log.warning("graphics memory: nothing listens on port %s", port)
            return UNKNOWN
        rows = dedicated_by_instance()
    except Exception:
        log.exception("cannot read the graphics memory of port %s", port)
        return UNKNOWN
    if not rows:
        log.warning("graphics memory: Windows has no counters for it")
        return UNKNOWN
    # A program that never touched the card has no row: that is 0
    held = sum(size for name, size in rows if name.startswith(f"pid_{pid}_"))
    log.info("graphics memory of pid %d (port %s): %d MiB", pid, port,
             held // 2**20)
    return held
