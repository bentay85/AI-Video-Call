"""Tests for tests/run_tests.ps1: a copy of it in a scratch project runs one
made-up Godot test, with a batch file in the place of Godot."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "run_tests.ps1"

# Outlives the test and holds its output files, like a service being stopped.
LATE = """import sys, time
time.sleep(2)
print({text!r}, file=sys.stderr, flush=True)
"""


def _run(tmp_path, batch):
    tests = tmp_path / "tests"
    (tests / "godot").mkdir(parents=True)
    (tests / "godot" / "test_made_up.gd").write_text("")
    shutil.copy(SCRIPT, tests)
    stub = tmp_path / "godot.bat"
    stub.write_text("@echo off\n" + batch)
    done = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(tests / "run_tests.ps1"), "-NoLive", "-NoWindow",
         "-Only", "test_made_up", "-Godot", str(stub)],
        capture_output=True, text=True, errors="replace", timeout=60)
    out = tmp_path / "logs" / "test" / "test_made_up.out"
    return done, out.read_text(encoding="utf-8-sig", errors="replace")


@pytest.mark.parametrize("batch, code, line", [
    ("echo fine\nexit /b 0\n", 0, "PASS  test_made_up"),
    ("exit /b 3\n", 1, "FAIL  test_made_up"),
    ("echo SCRIPT ERROR: x 1>&2\nexit /b 0\n", 1, "(exit SCRIPT ERROR)"),
])
def test_result_of_a_test(tmp_path, batch, code, line):
    done, _ = _run(tmp_path, batch)
    assert done.returncode == code, done.stdout + done.stderr
    assert line in done.stdout
    assert "NOT the full suite" in done.stdout


@pytest.mark.parametrize("text, code", [("goodbye", 0),
                                        ("SCRIPT ERROR: late", 1)])
def test_waits_for_output_that_is_still_in_use(tmp_path, text, code):
    late = tmp_path / "late.py"
    late.write_text(LATE.format(text=text))
    done, out = _run(
        tmp_path, f'start "" /b "{sys.executable}" "{late}"\nexit /b 0\n')
    assert done.returncode == code, done.stdout + done.stderr
    assert "being used by another process" not in done.stdout + done.stderr
    assert text in out


def test_groups_that_load_models_run_one_at_a_time(tmp_path):
    tests = tmp_path / "tests"
    (tests / "godot").mkdir(parents=True)
    (tests / "godot" / "test_made_up.gd").write_text("")
    shutil.copy(SCRIPT, tests)
    order = tmp_path / "order.txt"
    stubs = tmp_path / "stubs"
    stubs.mkdir()
    # in the place of uv, which starts the three pytest groups
    (stubs / "uv.bat").write_text(
        f'@echo off\necho start>>"{order}"\nping -n 3 127.0.0.1 >nul\n'
        f'echo end>>"{order}"\nexit /b 0\n')
    godot = tmp_path / "godot.bat"
    godot.write_text("@echo off\nexit /b 0\n")
    env = {**os.environ, "PATH": f"{stubs}{os.pathsep}{os.environ['PATH']}"}
    done = subprocess.run(
        ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass",
         "-File", str(tests / "run_tests.ps1"), "-NoLive", "-NoWindow",
         "-Godot", str(godot)],
        capture_output=True, text=True, errors="replace", timeout=90, env=env)
    assert done.returncode == 0, done.stdout + done.stderr
    assert order.read_text().split() == ["start", "end"] * 3
    assert "TOTAL 5 run, 0 failed" in done.stdout   # the light ones ran too
