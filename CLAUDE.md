# CLAUDE.md

How agents must work in this repo. **What the project must do lives only in
`DEVLOG.md`.** Split rule: DEVLOG.md = what the project does;
CLAUDE.md = how the agent works. Do not duplicate content between them.

## Requirements file: DEVLOG.md (IMPORTANT)
`DEVLOG.md` is the living record of every requirement (features and
behavior only). It also holds the design decisions and the development guide.

- Read it before working on a feature; it explains *why* each piece exists.
- **Requirements first, code second.** Whenever the user states a new
  requirement or asks to change anything: first make sure you understand it
  (ask if it is unclear, see **Ground rules**), then write it into
  `DEVLOG.md`, and only then start the implementation. Add new entries
  or update existing ones; never leave contradictions in the file. If the
  implementation turns out differently, correct the entry.
- A new or changed item is `[ ]`. **Check it off (`[x]`) only after its tests
  have passed and its code is committed**, never earlier. `[x]` does not mean
  the user has checked it by hand in the running app; if the user reports a
  problem there, fix it.
- **Do not keep a changelog.** Do not create or update `CHANGELOG.md` or any
  other history file; git history is the record of changes.

## Ground rules (IMPORTANT)
- **Raise doubts and suggest better options on the big things.** Ask the user
  before building when a request is ambiguous, accidentally conflicts with
  `DEVLOG.md`, involves an architectural choice or a new dependency, is hard to reverse, or
  you know a clearly better method than the one requested. Keep it short: say
  what you would do instead and why, and let the user decide. Do not silently
  guess, and do not silently swap in your own approach. If the user is deliberately changing a
  requirement, don't ask; just amend `DEVLOG.md`.
- **For minor, easily reversible details, decide yourself** and mention the
  choice in your summary. Don't turn small tasks into a back-and-forth.
- **Prefer an existing, well-tested library over hand-rolled code** when it is
  more efficient or reliable. Suggest it and **ask for permission before
  installing it**.
- Never delete or overwrite user data or files you didn't create without
  explicit permission.

## Version control (IMPORTANT)
- **Test your own unit without asking; wait for the user's instruction to
  commit.** After a feature or bug fix, run the tests that cover it, within the
  limits under **Test machine**, and fix what fails. Then say what was tested,
  what was not and what is uncommitted, and stop there.
- **The full suite is reserved for just before a commit.** The user's "commit"
  includes it: run it once for everything that is waiting, and commit only if
  it passes. If it fails or tests were skipped, tell the user before committing.
  It is not needed if only documentation changed, or nothing has since it last
  passed. Do not
  run it at any other time unless the user asks; "test" alone does not ask for
  a commit.
- **One unit of work = one commit.** A unit is a complete implementation or bug
  fix **together with its tests and its `DEVLOG.md` update**, its items
  still `[ ]`. If its tests have passed, check them off right after, in a
  small commit of their own; the user's "commit" covers both. Several
  units may wait uncommitted; commit them separately where they can be told
  apart.
- When the user says "test", that means the full automated suite, GPU tests included (see **Test
  machine**), once for everything that is waiting, unless the user names a
  part. "Finished" means: its tests are written and
  the ones that cover it pass. No linter or type checker is set up in this repo. Nothing is left
  half-done. A failure you did not cause is still reported to the user, with
  the output, rather than ignored. What the suite cannot cover (see below) is
  left to the user; if they later report a problem, fix it in a new commit.
- Don't bundle unrelated changes in one commit.
- Before starting a new unit of work, run `git status`. Your own
  uncommitted changes may be waiting for the user's instruction: leave them
  and go on. If you didn't make them, don't mix them into your commit or discard them; tell the
  user.
- Write clear commit messages: a short imperative summary line, plus a body
  explaining *why* when it isn't obvious.
- Never commit unfinished code (as defined above), secrets/credentials, or
  generated artifacts (unless asked).
- Work and commit on the current branch. Don't create, switch, or merge
  branches unless asked.
- No force-pushes, history rewrites, or pushes to remote unless asked.

## Testing and logging (IMPORTANT)
- **Always write the test code for each feature after implementing it**
  (writing tests first or alongside is also fine, and a bug fix should get a
  regression test). A feature is not complete until its tests exist. Tests belong to the same unit
  of work and the same commit as the feature.
- You run the tests yourself, GPU and
  model-inference tests included. The user only does the interactive checks (see **Test machine**).
  The user does **not** paste back output or errors, so the code must log
  enough for you to work out what went wrong on your own.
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
  earlier runs (R-9): the user must not start it again before you have read them. If the logs are not enough to find
  the cause, improve the logging as part of the fix.
- Never load large or binary run outputs (images, meshes, models, datasets) to
  debug; use the logs.

## Test machine
Your commands run on the user's own PC; only the model behind you is remote,
so it takes none of the PC's resources. Run tests on its **GPU** (RTX 4060 Ti,
16 GB VRAM) with the real models.

- **Testing your own unit: at most 12 GB of VRAM and 20 GB of system RAM** for
  everything the tests load together. Use `-Only <name>` or single pytest
  tests. Check what is free first (`nvidia-smi`): the user's app or another
  session may be using the card. Leave out a test that would not fit, such as
  the whole app with both services, and say that it waits for the full suite.
- The full suite has no cap beyond common sense.

- Full suite: `powershell -ExecutionPolicy Bypass -File tests/run_tests.ps1`
  (pytest incl. real-model tests, every headless Godot test, the live tests, up
  to the whole app with both services, and one that opens the app on the
  desktop for a few seconds). Use this script, not one of your own. Groups run
  at the same time; run it in the background. Its last line says whether it was
  the full suite. Per-test output lands in `logs/test/`. `-Only <name>` runs a
  subset: the tests of your unit, or a failed test after its fix; `-NoLive` and
  `-NoWindow` skip those tests; `-List` shows what would run.
- The live tests need ports 8765/8080 free. If the user's app is running they
  are skipped; say so in your summary instead of killing the user's processes.

**What you must leave to the user:** checks that need a person at a real
desktop: other display scalings and monitors, real microphone and speakers, and how a
conversation feels. When a unit is finished, tell the user exactly what to try.

## Environment and tooling
- **The Python backend lives in `backend/`; use
  [uv](https://docs.astral.sh/uv/) only.** Never use bare `pip` or
  `python -m venv`. From the repo root:
  - Install/sync dependencies: `uv sync --project backend`
  - Add a dependency: `uv add --project backend <package>` (dev-only:
    `uv add --project backend --dev <package>`)
  - Run anything: `uv run --project backend <command>`
  - Run the Python tests only: `uv run --project backend pytest tests/backend`
- The client is GDScript on Godot 4.7.2, installed in `D:\Godot`; use
  `Godot_v4.7.2-stable_win64_console.exe` for headless runs. It has no
  package manager: addons are vendored in `addons/`.
- Keep `backend/pyproject.toml` and `backend/uv.lock` up to date and commit them with
  the change that needed them.
- **Where models live:** models that come inside a PyPI package stay in the
  venv, where the package installs them. Models that are downloaded
  separately go in `models/`, never in a cache elsewhere (such as the Hugging
  Face cache).
