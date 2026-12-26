"""Let speech go first on the GPU (R-4).

llama-server keeps the GPU busy while it writes a reply, and Kokoro has to
squeeze in between its work: a sentence that takes 0.12 s on a quiet GPU took
1.05 s, right when the first sentence of a reply is due. With llama-server
in Windows' lowest GPU scheduling class the same sentence takes 0.2 s and
the model writes about 5% slower.

Windows has no launch flag for this and Godot cannot call the API, so the
backend sets it on the process that serves the LLM port. The setting lives
and dies with that process.
"""
from __future__ import annotations

import ctypes as C
import logging
import sys
from ctypes import wintypes as W
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

log = logging.getLogger("backend.gpu")

LLM_EXE = "llama-server.exe"
IDLE, NORMAL = 0, 2   # D3DKMT_SCHEDULINGPRIORITYCLASS

_PROCESS_ACCESS = 0x1000 | 0x0200   # query limited information, set information
_AF_INET = 2
_TCP_TABLE_OWNER_PID_LISTENER = 3
_last = None   # outcome logged last, so a repeat every turn stays silent


class _TcpRow(C.Structure):
    _fields_ = [(name, W.DWORD) for name in (
        "state", "local_addr", "local_port", "remote_addr", "remote_port",
        "pid")]


def listener_pid(port: int) -> int:
    """The process listening on a TCP port (IPv4), 0 = none."""
    table = C.WinDLL("iphlpapi").GetExtendedTcpTable
    size = W.DWORD(0)
    args = (False, _AF_INET, _TCP_TABLE_OWNER_PID_LISTENER, 0)
    table(None, C.byref(size), *args)
    size.value += 4096   # room for listeners that appear in between
    buf = C.create_string_buffer(size.value)
    if table(buf, C.byref(size), *args) != 0:
        return 0
    count = W.DWORD.from_buffer(buf).value
    for row in (_TcpRow * count).from_buffer(buf, C.sizeof(W.DWORD)):
        low = row.local_port & 0xFFFF   # network byte order
        if (low >> 8) | ((low & 0xFF) << 8) == port:
            return row.pid
    return 0


def put_last(pid: int, exe: str = LLM_EXE) -> str:
    """Move one process to the lowest GPU class; returns what happened.
    A process that is not `exe` is left alone."""
    k32, gdi = C.WinDLL("kernel32", use_last_error=True), C.WinDLL("gdi32")
    k32.OpenProcess.restype = W.HANDLE
    k32.CloseHandle.argtypes = [W.HANDLE]
    k32.QueryFullProcessImageNameW.argtypes = [
        W.HANDLE, W.DWORD, W.LPWSTR, C.POINTER(W.DWORD)]
    gdi.D3DKMTSetProcessSchedulingPriorityClass.argtypes = [W.HANDLE, C.c_int]
    handle = k32.OpenProcess(_PROCESS_ACCESS, False, pid)
    if not handle:
        return f"failed: OpenProcess error {C.get_last_error()}"
    try:
        name, size = C.create_unicode_buffer(1024), W.DWORD(1024)
        k32.QueryFullProcessImageNameW(handle, 0, name, C.byref(size))
        found = PureWindowsPath(name.value).name
        if found.lower() != exe.lower():
            return f"left alone: {found or 'unknown program'}"
        status = gdi.D3DKMTSetProcessSchedulingPriorityClass(handle, IDLE)
        return "ok" if status == 0 else \
            f"failed: status 0x{status & 0xFFFFFFFF:08x}"
    finally:
        k32.CloseHandle(handle)


def speech_first(llm_url: str) -> None:
    """Give speech the right of way over the LLM server at `llm_url`. Called
    before every request, because the server may have been restarted. Never
    raises: without it replies only start later."""
    global _last
    if sys.platform != "win32":
        return
    try:
        pid = listener_pid(urlsplit(llm_url).port or 80)
        result = put_last(pid) if pid else "no listener"
    except Exception:
        pid, result = 0, "failed"
        if _last != (pid, result):
            log.exception("cannot change the LLM's GPU priority")
    if _last != (pid, result):
        _last = (pid, result)
        log.log(logging.WARNING if result.startswith("failed") else logging.INFO,
                "speech goes first on the GPU: LLM pid=%d: %s", pid, result)
