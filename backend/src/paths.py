"""Repo-relative default paths for model files (single source of truth)."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]  # .../talking-avatar

# Kokoro ONNX files live in models/kokoro/ (fp32 export only, see R-3).
DEFAULT_MODEL_PATH = REPO_ROOT / "models" / "kokoro" / "kokoro-v1.0.onnx"
DEFAULT_VOICES_PATH = REPO_ROOT / "models" / "kokoro" / "voices-v1.0.bin"

# Speech-to-text (R-22); what runs it is a Python package.
DEFAULT_STT_MODEL_PATH = (REPO_ROOT / "models" / "cohere-transcribe"
                          / "cohere-transcribe-2.0-Q5_K_M.gguf")

# Voice detection (R-12).
DEFAULT_VAD_MODEL = REPO_ROOT / "models" / "silero-vad" / "silero_vad.onnx"
