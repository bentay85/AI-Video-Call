# CLAUDE.md

How agents must work in this repo. **What the project must do lives only in
`DEVLOG.md`.** Split rule: DEVLOG.md = what the project does;
CLAUDE.md = how the agent works. Do not duplicate content between them.

## DEVLOG.md
- Read it before working on a feature; it explains *why* each piece exists. It
  also holds the development guide.
- If the implementation turns out differently, correct the entry.
- If the user is deliberately changing a requirement, don't ask; just amend it.
- `[x]` does not mean the user has checked it by hand in the running app; if the
  user reports a problem there, fix it.
- **Do not keep a changelog** or any other history file; git history is the
  record of changes.

## Testing and logging (IMPORTANT)
- "Test" from the user means the tests that cover the current change. "Full test"
  means the whole suite. Neither asks for a commit.
- No linter or type checker is set up in this repo.
- You run the tests yourself, GPU and model-inference tests included. The user
  does **not** paste back output or errors, so the code must log enough for you
  to work out what went wrong on your own.
- Add sufficient logging to every feature: key steps, inputs and parameters
  (not large data), results, timings where useful, and full error details with
  stack traces.
- Log through the existing loggers, never only to the console. Where logs go
  and how many are kept is requirement R-9.
- Keep logs lean: no per-item or per-frame lines in loops (log a change, or
  a periodic summary with counts), keep third-party libraries' frame-level
  DEBUG off, and never log secrets, tokens, or full raw payloads. The repeat
  and size caps in the loggers are a safety net, not a licence to spam: if a
  cap note shows up in a log, fix the source of the repetition.
- **Clear the logs after every test run**: as soon as you have confirmed what
  passed and what failed (and, for a failure, have read what you need for its
  fix), and before you commit or change code. Everything in `logs/` goes except
  `logs/run/`, the pid files of a running app; files still in use stay by
  themselves:
  `Get-ChildItem logs -Exclude run | Remove-Item -Recurse -Force -ErrorAction SilentlyContinue`
  If the user has reported a problem, read its log first.
- When something fails, ask the user to reproduce it, then read the newest log
  and debug from it rather than guessing. Starting the app deletes the logs of
  earlier runs (R-9): the user must not start it again before you have read them.
- Never load large or binary run outputs (images, meshes, models, datasets) to
  debug; use the logs.

## Test machine
Your commands run on the user's own PC; only the model behind you is remote,
so it takes none of the PC's resources. Run tests on its **GPU** with the real
models.

- While working, use `-Only <name>` or single pytest tests. Leave out a test that
  would not fit the memory limits, and say that it waits for the full suite.
- The one exception to the limits: `test_app_live` in the full suite runs the
  whole app with both services, which needs about 15 GB of VRAM and 23 GB of RAM.

- Full suite: `powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1`
  (pytest incl. real-model tests, every headless Godot test, the live tests, up
  to the whole app with both services, and one that opens the app on the
  desktop for a few seconds). Use this script, not one of your own. Groups that
  load models run one at a time; run it in the background. Its last line says whether it was
  the full suite. Per-test output lands in `logs/test/`. `-Only <name>` runs a
  subset: the tests of your unit, or a failed test after its fix; `-NoLive` and
  `-NoWindow` skip those tests; `-List` shows what would run.
- The live tests need ports 8765/8080 free. If the user's app is running they
  are skipped; say so in your summary.

**What you must leave to the user:** checks that need a person at a real
desktop: other display scalings and monitors, real microphone and speakers, and how a
conversation feels.

## Environment and tooling
- The Python backend lives in `backend/`. From the repo root:
  - Install/sync dependencies: `uv sync --project backend`
  - Add a dependency: `uv add --project backend <package>` (dev-only:
    `uv add --project backend --dev <package>`)
  - Run anything: `uv run --project backend <command>`
  - Run the Python tests only: `uv run --project backend pytest tests/backend`
- The client is GDScript on Godot. It has no package manager: addons are
  vendored in `addons/`.
- **Where models live:** models that come inside a PyPI package stay in the
  venv, where the package installs them. Models that are downloaded
  separately go in `models/`, never in a cache elsewhere (such as the Hugging
  Face cache).
