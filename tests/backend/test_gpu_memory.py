"""Graphics memory of llama-server, by which the Setup page knows that Qwen4
is on the graphics card (R-24)."""
from __future__ import annotations

import os
import socket
import sys

import pytest

from src import gpu_memory
from src.gpu_memory import UNKNOWN, held_by_port

ROWS = [("pid_42_luid_0x0_0x1_phys_0", 700), ("pid_42_luid_0x0_0x2_phys_0", 30),
        ("pid_421_luid_0x0_0x1_phys_0", 5000), ("pid_4_luid_0x0_0x1_phys_0", 9)]

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows only")


@pytest.fixture
def counters(monkeypatch):
    def use(pid, rows):
        monkeypatch.setattr(gpu_memory, "listener_pid", lambda port: pid)
        monkeypatch.setattr(gpu_memory, "dedicated_by_instance", lambda: rows)
    return use


@windows
def test_adds_up_the_cards_of_exactly_that_program(counters):
    counters(42, ROWS)
    assert held_by_port(8080) == 730


@windows
def test_a_program_that_is_not_on_the_card_holds_nothing(counters):
    counters(7, ROWS)
    assert held_by_port(8080) == 0


@windows
def test_unknown_is_not_zero(counters, monkeypatch, caplog):
    """Zero would be a false alarm on the Setup page."""
    counters(0, ROWS)
    assert held_by_port(8080) == UNKNOWN      # nothing listens
    counters(42, [])
    assert held_by_port(8080) == UNKNOWN      # no counters on this Windows

    def broken():
        raise OSError("status 0x800007d0")

    monkeypatch.setattr(gpu_memory, "dedicated_by_instance", broken)
    assert held_by_port(8080) == UNKNOWN
    assert "0x800007d0" in caplog.text


@windows
def test_reads_the_real_counters():
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        assert gpu_memory.listener_pid(port) == os.getpid()
        assert held_by_port(port) >= 0        # this PC has the counters
    rows = gpu_memory.dedicated_by_instance()
    assert rows and all(name.startswith("pid_") and size >= 0
                        for name, size in rows)
