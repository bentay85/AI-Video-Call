"""Tests for microphone capture (R-12) using an injected fake PortAudio
stream (no audio hardware needed) and a fake sounddevice module (mirroring
the real API semantics) for device enumeration."""
from __future__ import annotations

import sys
from types import SimpleNamespace

import numpy as np
import pytest

from src import mic as mic_mod
from src.mic import (Microphone, _MAX_QUEUED_BLOCKS,
                             list_input_devices)
from src.vad import MIC_BLOCK


class FakeStream:
    def __init__(self, callback):
        self.callback = callback
        self.started = False
        self.stopped = False
        self.closed = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True

    def close(self):
        self.closed = True

    def push(self, n=3):
        for i in range(n):
            data = np.full((MIC_BLOCK, 1), float(i) / 10, np.float32)
            self.callback(data, MIC_BLOCK, None, None)


def test_capture_queue_roundtrip():
    streams = []

    def factory(cb):
        s = FakeStream(cb)
        streams.append(s)
        return s

    mic = Microphone(stream_factory=factory)
    mic.start()
    assert streams[0].started
    streams[0].push(3)
    blocks = [mic.q.get_nowait() for _ in range(3)]
    assert all(b.shape == (MIC_BLOCK,) and b.dtype == np.float32
               for b in blocks)
    assert blocks[2][0] == np.float32(0.2)  # i=2 -> 0.2
    mic.stop()
    assert streams[0].stopped and streams[0].closed
    assert mic.q.empty()  # stop drains


def test_start_stop_idempotent():
    made = []
    mic = Microphone(stream_factory=lambda cb: made.append(FakeStream(cb))
                     or made[-1])
    mic.start()
    mic.start()
    assert len(made) == 1
    mic.stop()
    mic.stop()


def test_queue_overflow_drops_oldest():
    captured = {}

    def factory(cb):
        captured["cb"] = cb
        return FakeStream(cb)

    mic = Microphone(stream_factory=factory)
    mic.start()
    cb = captured["cb"]
    for i in range(_MAX_QUEUED_BLOCKS + 5):
        cb(np.full((MIC_BLOCK, 1), float(i), np.float32), MIC_BLOCK, None,
           ["input_overflow"])
    assert mic.q.qsize() == _MAX_QUEUED_BLOCKS
    first = mic.q.get_nowait()
    assert first[0] == np.float32(5)  # oldest 5 blocks were dropped
    mic.stop()


# ------------------------------------------------------------- enumeration

_HOSTAPIS = {0: "MME", 1: "DirectSound", 2: "Windows WASAPI",
             3: "Windows WDM-KS"}

# Real-world Bluetooth HFP mic name (driver-path blob as PortAudio reports it).
_BT_HFP_NAME = ("Headset (@System32\\drivers\\bthhfenum.sys,"
                "#2;%1 Hands-Free%0\\r\\n;(EarFun Air Pro 4))")


def _dev(index, name, hostapi, cin, cout):
    return {"index": index, "name": name, "hostapi": hostapi,
            "max_input_channels": cin, "max_output_channels": cout}


@pytest.fixture
def fake_sd(monkeypatch):
    """stand-in sounddevice with the real query_devices semantics: with
    `kind=` it returns the single default-device dict, not a list (the
    misuse that once emptied the picker and left a silent default mic)."""
    devices = [
        _dev(0, "Microsoft Sound Mapper - Input", 0, 2, 0),
        _dev(1, "Microphone (Virtual Desktop Aud", 0, 1, 0),  # system default
        _dev(2, "Microphone Array (Creative Live! Cam Sync 1080p)", 1, 2, 0),
        _dev(3, "Microphone Array (Creative Live", 0, 2, 0),  # MME twin (31ch)
        _dev(4, "Speakers (USB AUDIO DAC)", 1, 0, 2),         # output only
        _dev(5, "Mic Two", 2, 1, 0),
        _dev(6, _BT_HFP_NAME, 3, 1, 0),   # BT HFP mic, WDM-KS listing: never
        _dev(7, _BT_HFP_NAME, 2, 1, 0),   # ... same mic, WASAPI listing: offered
        _dev(8, "KS-only Mic", 3, 1, 0),  # mic listed only under WDM-KS: out
        _dev(9, "Primary Sound Capture Driver", 1, 2, 0),   # = the default
    ]

    def query_devices(device=None, kind=None):
        if kind is not None and device is None:
            return devices[1 if kind == "input" else 4]
        if device is None:
            return list(devices)
        return devices[int(device)]

    sd = SimpleNamespace(
        query_devices=query_devices,
        query_hostapis=lambda i: {"name": _HOSTAPIS[i]},
        default=SimpleNamespace(device=[1, 4]),
    )
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    return sd


def test_list_input_devices_enumerates_filters_and_dedupes(fake_sd):
    devs = list_input_devices()
    names = [d.name for d in devs]
    assert "Speakers (USB AUDIO DAC)" not in names        # output-only out
    # Windows' aliases for the default are not microphones of their own
    assert not [n for n in names if "Mapper" in n or "Primary" in n]
    assert len(names) == 4
    # host-API twins collapse to the DirectSound (untruncated) entry
    assert "Microphone Array (Creative Live! Cam Sync 1080p)" in names
    assert "Microphone Array (Creative Live" not in names
    # the default marker follows the default *device*, even when the default
    # index is a different host-API listing of the same one
    assert [d.name for d in devs if d.is_default] == [
        "Microphone (Virtual Desktop Aud"]


def test_resolve_device_prefers_exact_name(monkeypatch):
    monkeypatch.setattr(mic_mod, "list_input_devices", lambda: [
        mic_mod.InputDevice(3, "Microphone Array (Creative Live", False),
        mic_mod.InputDevice(11, "Microphone Array (Creative Live! Full",
                            False),
    ])
    # exact stored name must not be shadowed by the truncated twin
    assert Microphone(
        device="Microphone Array (Creative Live! Full")._resolve_device() == 11
    assert Microphone(device="creative")._resolve_device() in (3, 11)
    assert Microphone(device="does not exist")._resolve_device() is None


# ------------------------------------------- WDM-KS exclusion + name folding
# Regression: the backend once opened a Bluetooth headset's Hands-Free mic
# through WDM-KS (kernel streaming); Windows then dropped the same earbuds'
# A2DP stereo output and the avatar went silent in conversation mode.


def test_friendly_name_collapses_driver_paths():
    assert (mic_mod._friendly_name(_BT_HFP_NAME)
            == "Headset (EarFun Air Pro 4)")
    # plain names pass through unchanged
    assert mic_mod._friendly_name("Microphone Array") == "Microphone Array"
    # driver blob but no readable model: keep the head only
    assert (mic_mod._friendly_name("Headset (@System32\\drivers\\x.sys)")
            == "Headset")


def test_wdmks_devices_never_listed(fake_sd):
    devs = list_input_devices()
    names = [d.name for d in devs]
    assert "KS-only Mic" not in names  # listed only under WDM-KS
    # the BT headset appears exactly once, under its friendly name, and the
    # surviving entry is the WASAPI index (its WDM-KS twin is dropped)
    headsets = [d for d in devs if d.name.startswith("Headset")]
    assert [(d.name, d.index) for d in headsets] == [
        ("Headset (EarFun Air Pro 4)", 7)]


def test_resolve_device_matches_old_saved_driver_name(monkeypatch):
    # settings.json may still hold the pre-fix driver-path/WDM-KS name;
    # it must fold to the friendly name the catalog now carries.
    monkeypatch.setattr(mic_mod, "list_input_devices", lambda: [
        mic_mod.InputDevice(7, "Headset (EarFun Air Pro 4)", False),
    ])
    assert Microphone(device=_BT_HFP_NAME)._resolve_device() == 7
    assert Microphone(
        device="Headset (EarFun Air Pro 4)")._resolve_device() == 7


def _opened_device(fake_sd, wanted):
    opened = []

    def input_stream(**kw):
        opened.append(kw)
        return FakeStream(kw["callback"])

    fake_sd.InputStream = input_stream
    mic = Microphone(device=wanted)
    mic.start()
    mic.stop()
    assert opened[0]["samplerate"] == 16000 and opened[0]["channels"] == 1
    return opened[0]["device"], mic.active_device_name


def test_wdmks_device_is_never_opened(fake_sd):
    """R-12: opening a hands-free mic through WDM-KS silences the headset."""
    assert _opened_device(fake_sd, _BT_HFP_NAME)[0] == 7     # WASAPI twin
    # listed only under WDM-KS: the default microphone instead
    assert _opened_device(fake_sd, "KS-only Mic") == (
        None, "Microphone (Virtual Desktop Aud")


def test_no_choice_opens_the_system_default(fake_sd):
    assert _opened_device(fake_sd, None) == (
        None, "Microphone (Virtual Desktop Aud")


# ------------------------------------------- microphones connected later

@pytest.fixture
def restartable_sd(fake_sd, monkeypatch):
    """PortAudio as it is: the list is made at start and stays that way.
    `windows` is what is really plugged in."""
    state = SimpleNamespace(windows=(("Mic One",), 0), starts=0)
    fake_sd._terminate = lambda: None

    def initialize():
        state.starts += 1
    fake_sd._initialize = initialize
    monkeypatch.setattr(mic_mod, "_listed", None)
    monkeypatch.setattr(mic_mod, "windows_inputs", lambda: state.windows)
    return state


def test_a_new_microphone_restarts_portaudio(restartable_sd):
    list_input_devices()
    assert not mic_mod.devices_changed()
    restartable_sd.windows = (("Mic One", _BT_HFP_NAME[:31]), 1)
    assert mic_mod.devices_changed()
    assert mic_mod.reload_devices()
    assert restartable_sd.starts == 1
    assert not mic_mod.devices_changed()


def test_a_new_default_counts_as_a_change(restartable_sd):
    list_input_devices()
    restartable_sd.windows = (("Mic One",), 5)
    assert mic_mod.devices_changed()


def test_an_open_microphone_blocks_the_restart(restartable_sd):
    list_input_devices()
    mic = Microphone(stream_factory=FakeStream)
    mic.start()
    try:
        assert mic_mod.streams_open() == 1
        assert not mic_mod.reload_devices()
        assert restartable_sd.starts == 0
    finally:
        mic.stop()
    assert mic_mod.streams_open() == 0
    assert mic_mod.reload_devices()


def test_a_stream_that_does_not_start_is_closed():
    class Broken(FakeStream):
        def start(self):
            raise RuntimeError("unplugged")
    made = []
    mic = Microphone(stream_factory=lambda cb: made.append(Broken(cb))
                     or made[-1])
    with pytest.raises(RuntimeError):
        mic.start()
    assert made[0].closed and mic_mod.streams_open() == 0
    mic.stop()   # nothing to stop, and not counted twice
    assert mic_mod.streams_open() == 0


@pytest.mark.skipif(sys.platform != "win32", reason="Windows only")
def test_windows_and_portaudio_name_the_same_microphones():
    """The real thing: every microphone Windows reports is in the list a
    freshly started PortAudio gives us."""
    assert mic_mod.reload_devices()
    names, default = mic_mod.windows_inputs()
    if not names:
        pytest.skip("no microphone on this PC")
    listed = {mic_mod._name_key(d.name) for d in list_input_devices()}
    assert {mic_mod._name_key(n) for n in names} <= listed
    assert 0 <= default < len(names)
