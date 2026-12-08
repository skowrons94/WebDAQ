# WebDAQ: how to work on this repository

Flask server (`server/`), Next.js pages (`frontend/`, built to static files the
server serves), native modules in submodules (`server/native/`: CaenDAQ,
RUReader, SisDAQ; changed only in their own repositories). Work on the `dev`
branch; `main` is merged by the owner after hardware checks.

## Architecture

The server is being reorganised into three domains, each with a small public
API in its `__init__.py` (plan: one phase at a time, each its own commit):

- `boards/`: board drivers (CAEN, SIS3316, plug-ins) behind one driver
  interface; the board list, board settings files, connectivity, register
  writes; the acquisition that runs every board through its driver.
- `runs/`: the run state (idle, starting, running, stopping), **one** start
  sequence, **one** stop sequence, **one** place that closes a run record
  (`runs/close.py`), run directories (an overwrite archives the old run as
  `runN.overwritten-<time>`, then starts normally), startup recovery, run files.
  The logbook lives in `logbook/`.
- `readers/`: everything that reads a value that is not a board: current
  modules (TetrAMM, RBD 9103, Graphite, plug-ins), extra monitors, slow
  control. One plug-in loader for every kind; readings go out through one sink
  (metrics + stats.csv paths).

Rules (checked by `server/tests/test_architecture.py`; its lists only shrink):

1. Route modules are imported only by `app/__init__.py`. Logic another module
   needs belongs in a service or a domain package, not in a route file.
2. Every settings file under `conf/` is read and written through
   `app/utils/conf_files.py` (last good copy, damaged files set aside and
   listed). Never `open()` a conf file yourself.
3. Only one place ends a run (writes `end_time`).
4. The kind of a board (CAEN, SIS3316, plug-in) is asked in one place.
5. No file grows past 1000 lines: split it by what it does.

`boards` does not import `runs` or `readers`; `readers` learn about runs only
through run events (run-state listeners); `runs` uses `boards` and publishes
start/stop events.

## How to change things

- Find the root cause, then search for every place with the same cause and
  fix them together. Write the failing test first.
- Prefer removing code to adding a mechanism. A fix that adds a new file
  format, state, marker or lock says why in its commit message, in two lines.
- Do not add a second way to do something that already has one (a second
  run-exists rule, a second settings writer, a second close path).
- Keep the same URLs and behaviour unless the owner decided otherwise.
- Report the size of each change (`git diff --shortstat`).
- Interface text is short and plain: no filler, no explanations of the obvious.

## Commands

```
# server (from server/), the full suite takes ~13 min
<venv>/bin/python tests/run_tests.py                 # all
<venv>/bin/python tests/run_tests.py <fragment>      # test_*<fragment>*.py only
# frontend (from frontend/)
npx tsc --noEmit -p .
npx --yes vitest@2 run -c tests/unit/vitest.config.mts
npm run build:static
# end to end (from the repository root)
<venv>/bin/python server/tests/e2e/run_browser_tests.py --pages frontend/out
cd server && <venv>/bin/python tests/smoke_standalone.py --pages ../frontend/out --simulated-run
```

Never commit `conf/` at the repository root, `server/app.db.bak.*` or
`doc/caen-manuals/` (the manuals are CAEN's, the repository is public).
