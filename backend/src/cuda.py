"""CUDA 12 and cuDNN out of the venv (R-3): the `nvidia-*-cu12` packages put
their DLLs in site-packages/nvidia/*/bin, where Windows does not look.

ONNX Runtime and speech-to-text load the same files. The app gives the same
folders to llama-server (process_supervisor.gd).
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path

log = logging.getLogger("backend.cuda")

_handles: list = []   # a folder counts as long as its handle lives


def folders() -> list[Path]:
    """The folders with NVIDIA's DLLs, [] when the packages are missing."""
    site = Path(sys.prefix) / "Lib" / "site-packages" / "nvidia"
    return sorted(p for p in site.glob("*/bin") if p.is_dir())


def use_packages() -> list[Path]:
    """Load CUDA and cuDNN from the venv. Call it before the first model.

    A toolkit installed on the PC must not get in: cudnn64_9.dll has the same
    name for CUDA 12 and 13, and cuDNN looks for its other parts on the PATH.
    So the folders also go in front of that. Never raises: without CUDA the
    models run on the CPU, and say so."""
    found = folders()
    if _handles or not found:
        if not found:
            log.warning("no CUDA packages in %s: run `uv sync --project "
                        "backend`", sys.prefix)
        return found
    os.environ["PATH"] = os.pathsep.join(
        [str(p) for p in found] + [os.environ.get("PATH", "")])
    for folder in found:
        _handles.append(os.add_dll_directory(str(folder)))
    try:
        import onnxruntime
        onnxruntime.preload_dlls(directory="")   # "" = the NVIDIA packages
    except Exception:
        log.exception("CUDA from the Python packages did not load")
    log.info("CUDA from the Python packages: %s",
             ", ".join(p.parent.name for p in found))
    return found
