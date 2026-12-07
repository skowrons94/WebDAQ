# Server tests

Plain `unittest` — no extra packages to install. Everything runs without CAEN
hardware, without a picoammeter and without a Graphite or ELOG server: the tests
either use `TEST_FLAG=True` (which substitutes the simulated digitizer and
picoammeter) or fake the HTTP responses.

Run them from the `server/` directory, with the `webdaq` environment active:

```bash
cd server
./tests/run_tests.sh              # everything
./tests/run_tests.sh safe         # only files matching *safe*
python tests/run_tests.py         # the same, where there is no bash (Windows)
python -m unittest tests.test_routes -v    # one module
python -m unittest tests.test_routes.OnlineTuningRouteTests.test_a_safe_register_is_saved_and_written
```

`run_tests.sh` runs in a scratch directory so the suite never touches the
`conf/` and `data/` of a real setup — except `tests/test_routes.py`, which
drives the app the way the frontend does and therefore reads the working
directory it is started from.

## Browser tests

`e2e/run_browser_tests.py` uses the pages as a person does, in a headless
Chrome, against a server started with simulated boards: a saved run with a
note, what a viewer may not do, slow control with simulated pumps and gauges,
a second current monitor, an ELOG import, a DAQ setting, and every page at
phone width without sideways scrolling or console errors. A bug fixed in one
of these flows gets a check here, so it cannot come back unnoticed.

```bash
cd frontend && npm run build:static && cd ..
python server/tests/e2e/run_browser_tests.py            # about a minute
python server/tests/e2e/run_browser_tests.py --keep     # keep server.log and failure screenshots
```

It needs Chrome or Chromium (`$CHROME`, or on the PATH) and the CAEN backend
(`pip install server/native/caendaq`). CI runs it in the `browser` job.

## What each file covers

| File | Covers |
|------|--------|
| `test_safe_registers.py` | Which registers may be written to a live board, per firmware and per channel |
| `test_board_scanner.py` | Firmware decoding, VME range limits, scan lifecycle (progress, cancel, refusals) |
| `test_stats_file.py` | Metric names/units in `conf/stats.json`, and the CSV a run writes |
| `test_charge_accumulation.py` | Run charge integrates only during a run; total always |
| `test_graphite_client.py` | Both `/metrics/find` response shapes, and what counts as "reachable" |
| `test_metric_store.py` | The built-in store of rates and trends: reading back, averages and retention, several threads and a second process writing, floods, a killed process, a damaged file |
| `test_carbon_listener.py` | The port that takes Graphite lines: malformed lines, a line without end, a flood, a port that is taken |
| `test_metric_backends.py` | The same query from the built-in store and from Graphite (answers recorded with whisper, `tests/data/graphite_render/`); which of the two an experiment uses |
| `test_metric_routes.py` | Every stats and monitoring route with no back-end reachable (no 500), the settings, values sent over HTTP |
| `test_elog_client.py` | Settings persistence, password masking, attachment host guard |
| `test_routes.py` | HTTP status codes and messages the frontend relies on |
| `test_sis3316_routes.py` | An SIS3316 (simulated) end to end: add, settings and their refusals, a run with rates, spectra and an HDF5 file |

## Adding a test

Test the rule, not the implementation: "a structural register is refused mid-run"
survives a refactor, "`_STRUCTURAL` has 16 entries" does not. Anything involving
the boards belongs behind `TEST_FLAG=True`.
