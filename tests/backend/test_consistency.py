"""Facts about the project that no single part can check by itself."""
from __future__ import annotations

import re
from importlib.metadata import distributions
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

# the same thing under the name each of the two files has for it
SAME = {"_root + LLM_MODEL": "$gguf", "_root + LLM_MMPROJ": "$mmproj",
        "str(LLAMA_PORT)": "8080"}


def test_only_the_gpu_build_of_onnxruntime_is_installed():
    """Both packages have the same files: with the CPU one installed as well,
    speech silently runs on the processor (R-3)."""
    names = {(d.metadata["Name"] or "").lower().replace("_", "-")
             for d in distributions()}
    assert {n for n in names if n.startswith("onnxruntime")} == \
        {"onnxruntime-gpu"}


def llama_flags(path: str, start: str, end: str) -> dict:
    """{flag: value} of the llama-server command between two texts."""
    text = (ROOT / path).read_text(encoding="utf-8-sig")
    _, found, rest = text.partition(start)
    assert found, f"{path}: the llama-server command has moved"
    words = [w.strip() for w in rest.partition(end)[0].split(",") if w.strip()]
    flags, last = {}, None
    for word in words:
        if re.fullmatch(r'"--?[a-z][a-z-]*"', word):
            last = word.strip('"')
            flags[last] = ""
        else:
            assert last, f"{path}: {word} belongs to no flag"
            flags[last] += SAME.get(word, word.strip('"'))
    return flags


def test_llama_server_is_tested_as_the_app_starts_it():
    app = llama_flags("scripts/process_supervisor.gd",
                      "return PackedStringArray([", "\n\t])")
    tests = llama_flags("tests/run_tests.ps1",
                        'New-Service "llama-server" $llamaExe @(', ")")
    assert "--log-file" not in tests    # the runner keeps the output itself
    assert len(app) > 10 and app["-m"] == "$gguf" and app["--port"] == "8080"
    assert tests == app


def test_godot_writes_no_log_of_its_own():
    """R-9: it is on by default, and an exe would leave logs in %APPDATA%."""
    text = (ROOT / "project.godot").read_text(encoding="utf-8")
    debug = text.partition("[debug]")[2].partition("\n[")[0]
    assert "file_logging/enable_file_logging.pc=false" in debug


def test_the_exe_holds_what_it_unpacks_and_nothing_private():
    """R-17: one file, with everything unpacker.gd puts beside it."""
    preset = (ROOT / "export_presets.cfg").read_text(encoding="utf-8")

    def value(key):
        return re.search(rf'^{key}="?(.*?)"?$', preset, re.M).group(1)
    assert value("binary_format/embed_pck") == "true"
    unpacker = (ROOT / "scripts/setup/unpacker.gd").read_text(encoding="utf-8")
    needed = re.findall(r'"([^"]+)"', unpacker.partition("const FILES := [")[2]
                        .partition("]")[0]) + ["backend/src/*.py"]
    assert len(needed) == 5
    assert set(value("include_filter").split(", ")) == set(needed)
    assert {"settings.json", "logs/*", "tests/*", "build/*"} \
        <= set(value("exclude_filter").split(", "))
    project = (ROOT / "backend/pyproject.toml").read_text(encoding="utf-8")
    assert "authors" not in project and "@" not in project
