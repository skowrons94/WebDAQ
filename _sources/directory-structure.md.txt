# Directory structure

**This chapter is an inventory: what lives where, and which of it is source, runtime data or legacy.** Two of those distinctions matter more than the rest — the repository is not the same thing as a working directory (see [How WebDAQ works](details.md)), and a few paths are still present only so that old links and old setups keep working.

---

## 1. Top level

| Path | What it is |
|---|---|
| `server/` | The DAQ server: a Flask application served by waitress on port 5001. |
| `frontend/` | The web interface: Next.js 14 on port 3000. |
| `scripts/` | What you run from a shell: `lunadaq` (start/stop/status for both processes, freeing stuck ports) and `check_run_integrity.py` (verify a run's files without converting them). |
| `doc/` | The Sphinx/MyST source of this manual. |
| `manual/` | A `Makefile` that builds the same material as a single PDF with pdflatex. |
| `imgs/`, `doc/imgs/` | Screenshots used by the README and the manual. |
| `environment.yml` | The conda environment (`webdaq`) the server and the tests expect. |
| `install.sh` | Installation helper: CAEN libraries, the environment, the native modules. |
| `.github/workflows/documentation.yml` | Builds the documentation in CI. |
| `README.md`, `LICENSE`, `NOTICE` | Project readme, licence (Apache 2.0) and the credit notice that must go with every copy. |

Two more things may be present without being tracked: `manuals/`, which holds the CAEN register manuals that `app/utils/board_defaults.py` cites and is gitignored because the PDFs are large, and `CLAUDE.md`/`AGENTS.md`, which are notes for coding agents.

**There is no mobile client in this checkout.** The React Native app that [How WebDAQ works](details.md) lists as an interface is a separate repository; nothing here builds, serves or configures it. It is a supported interface because it speaks the same JWT-authenticated REST API as the browser, not because its source is here.

---

## 2. `server/` — the Flask backend

| Path | What it is |
|---|---|
| `main.py` | **The entry point.** Refuses a second instance, brings the database schema up to date, writes a pid file, starts the alert watcher and serves the app. |
| `server.py` | The Flask CLI app object, for management commands. It does not serve. |
| `scripts/users.py` | Manage the accounts from a terminal (`lunadaq users …`); does not open the hardware. |
| `instance/` | What belongs to the installation rather than to one experiment: `accounts.db` and `secret.key`. Not committed. `WEBDAQ_HOME` moves it. |
| `config.py` | Secret keys, the database URL and the JWT policy. |
| `app/` | The application package — see below. |
| `native/` | Two git submodules: `caendaq/` (the C++/pybind11 acquisition library that reads the boards) and `rureader/` (the `.caendat` → ROOT converter). |
| `migrations/` | Alembic revisions for `app.db`. The directory next to `main.py` is always the one applied, whichever working directory the server runs in. |
| `tests/` | The server test suite — plain `unittest`, no hardware, driven by `tests/run_tests.sh`. |
| `scripts/` | `check_db.sh` (backup, upgrade or stamp `app.db`), `kill-server.sh [port]` (end a backend that no longer answers), `convert.sh`, `sync.sh <working directory> <user@host:path>` (an example of copying an experiment to another computer with rsync; nothing calls it). |
| `jupyter/` | Offline analysis notebooks. Not part of the running DAQ. |
| `conf/`, `calib/`, `data/`, `analysis/`, `cache/`, `app.db` | Runtime state of whichever working directory the server was started in — see [The working directory](installation.md#the-working-directory). |

### `server/app/routes/` — the HTTP surface

| File | Serves |
|---|---|
| `auth.py` | Registration, login, and a token check. |
| `experiment.py` | Run control, run metadata, boards, data-saving settings, diagnostics, auto-restart, and the legacy Telegram settings. |
| `digitizer.py` | Board register reads and writes, the board scan, and online tuning. |
| `histograms.py` | Spectra, PSD maps, waveforms, the dashboard/ROI configuration, batch ROI integrals, and `/spy/status`. |
| `current.py` | The beam-current module: its type, settings, readings, history and accumulated charge. |
| `stats.py` | The Graphite server, the monitored metric list, the per-run `stats.csv`, and board-rate queries. |
| `data.py` | Completed runs: inventory, current log, `stats.csv`, and the RUReader conversion. |
| `elog.py` | PSI ELOG: settings, entries, attributes, attachments and the run draft. |
| `grafana.py` | Grafana settings and alert rules. |
| `notifications.py` | Notification transports, alert rules, the event log, the alert watcher — and the `/recovery/*` actions. |
| `calib.py` | Per-channel energy calibration. |
| `faraday.py` | **Dead code.** A Faraday-cup blueprint that `app/__init__.py` never registers, so `/faraday/*` is unreachable. |

### `server/app/services/` — state and background work

| File | Owns |
|---|---|
| `board_scanner.py` | The background sweep of USB, optical and VME links that discovers boards. |
| `histogram_config.py` | The server-owned histogram dashboard in `conf/histograms.json`. |
| `roi_analysis.py` | Every ROI integral in one pass, and the per-run `roi.json`. |
| `roi_history.py` | The ROI counts with the charge every 10 s during a run, and the per-run `roi_history.csv`. |
| `stats_manager.py` | The Graphite metric list and the loop that writes a run's `stats.csv`. |
| `graphite_reader.py` | Read-side Graphite access for everything that plots history. |
| `run_data.py` | A finished run directory: its files, its current, its charge, and the ROOT conversion. |
| `run_metadata_snapshot.py` | Keeps each run's `metadata.json` in step with its database row. |
| `experiment_info.py` | The experiment's description and identifier (`conf/experiment.json`), and the identifiers of runs. |
| `ro_crate.py` | Writes each run's `ro-crate-metadata.json`: the run record as an RO-Crate, for repositories and other tools. |
| `alerting.py` | The alert rules, the watcher thread that evaluates them, and the dispatch to transports. |
| `alert_log.py` | The durable record of every alert and recovery, in `conf/alert_log.json`. |
| `recovery.py` | The named recovery actions, whether each is currently needed, and running one on request. |
| `telegram_notifier.py`, `zulip_notifier.py` | The two notification transports. |
| `grafana_client.py` | Grafana's alert-rule API, with the service-account token kept on the server. |
| `../logbook/` | The logbook: `entries.py` (entries, attachments, the timeline), `export.py`, `routes.py`, `elog_client.py` (the PSI ELOG, through py_elog), `elog_import.py`, `run_report.py` (a finished run as a draft ELOG entry). |

### `server/app/utils/` — hardware and helpers

| File | What it is |
|---|---|
| `dgtz.py` | The ctypes wrapper around CAENDigitizer: open, info, register access, register dumps. |
| `safe_registers.py` | Which registers may be written to a board that is acquiring. |
| `board_defaults.py` | Fabricated register dumps so test mode has something to configure and edit. |
| `../boards/` | The boards: `manager.py`, `settings.py`, `monitor.py` (the board list, `conf/settings.json`, connectivity, register writes, the board monitor and auto-restart), `acquisition.py` (every board of a run through its driver), `spy.py` (the run's spectra and traces for the pages), `sync_chain.py` (what a CAEN daisy chain needs per board), the routes (`routes.py`, `routes_caen.py`, `routes_sis3316.py`), and `drivers/`: `base.py` (the driver interface), `events.py` (`EventDriver`, for anything that delivers list-mode events), `registry.py` (built-in drivers and the laboratory's own), `caen.py`, `sis3316.py`, `demo.py`, `listmode.py` (the event file a driver board writes), `testing.py` (the conformance kit). See [Adding your own hardware](hardware-plugins.md). |
| `../core/` | What the domains share: `plugins.py` (finding, loading, listing and installing plug-in files of every kind), `fields.py` (`SettingField`, a setting described for the pages). |
| `../readers/` | Everything that reads a value that is not a board. `current/`: `base.py` (what a current module is), `registry.py` (the built-in ones and the laboratory's own), `tetramm.py`, `rbd9103.py`, `graphite.py` (a monitored Graphite metric), `simulated.py` (demo and test mode), `none.py`, `monitors.py` (the other current monitors), `service.py` (the charge source, the run's charge and current.txt), `history.py`, `routes.py`. `slow_control/`: the gauges and pumps (drivers, `registry.py`, `service.py`, `routes.py`). `sink.py`: stats.csv columns of the readings marked for it. |
| `../hardware/` | The import paths older plug-ins use (`app.hardware.current`, `app.hardware.daq`). |
| `graphite.py` | The Graphite render-API client. |
| `carbon.py` | The guarded push to Carbon's plaintext ingest, so a dead collector cannot stall an acquisition loop. |
| `single_instance.py` | The guard that stops a second backend reaching into running hardware. |
| `jwt_utils.py` | Token issue and the `jwt_required_custom` decorator. |

`app/models/` holds the two SQLAlchemy models, `user.py` and `run_metadata.py`.

---

## 3. `frontend/` — the web interface

| Path | What it is |
|---|---|
| `src/app/` | App Router pages: `dashboard/`, `logbook/` (and `logbook/[run_number]/`), `stats/`, `DAQ/` (board configuration, calibration, hardware info), `tuner/`, `troubleshoot/`, `alerts/`, `settings/`, `auth/login/`. |
| `src/app/api/` | Route handlers that run in the Next.js process, not in the browser: `cache/` keeps the per-browser UI state and `jsroot/` serves the plotting library (development server only; the DAQ server answers both itself). Nothing here starts or stops the DAQ server. |
| `src/components/` | The React components. Dashboards (`caen-dashboard`, `histo-dashboard`, `wave-dashboard`, `psd-dashboard`, `calib-dashboard`, `data-dashboard`), run control (`run-control`, `run-control-buttons`, `daq-state`, `run-status-indicator`), boards (`board`, `board-scan`, `board-health`, `board-info`, `param-tuner`), current (`current-plot`, `current-graph`, `current-module-settings`, `beam-control-panel`), monitoring (`stats/`, `metrics-settings`, `activity-log`, `notification-settings`, `grafana-settings`, `grafana-alert-manager`), the logbook (`logbook-table/`, `run-notes-editor`, `elog/`), and `ui/` (shadcn/ui primitives). |
| `src/lib/` | `api.ts` (the API, re-exported from `api/`: `client.ts` holds the Axios client with the JWT interceptor, one file per area beside it), `histogram-config.ts`, `caen-registers.ts`, `load-jsroot.ts`, `chart-format.ts`. |
| `src/store/` | Zustand stores: auth, run control, histograms, stats, metrics, Grafana alerts, dashboard tab, visualisation settings. |
| `cache/` | Runtime UI state written by the Next.js process (`visualization-channels.json`, `wave-config.json`). Not source; safe to delete. |
| `package.json`, `next.config.mjs`, `tailwind.config.ts`, `tsconfig.json`, `components.json` | Build and tooling configuration. |

---

## 4. The repository versus a working directory

**Every relative path the server opens is relative to the directory it was started in, not to `server/`.** `conf/`, `calib/`, `data/`, `cache/` and `app.db` are therefore the state of one experiment, and the copies under `server/` are simply the state of the experiment someone last ran from there.

| Written into the working directory | By |
|---|---|
| `conf/settings.json` | The DAQ state: run number, saving, size limits, boards, auto-restart. |
| `conf/<name>_<id>.json` | One full register dump per board. Copied into each run directory at start. |
| `conf/histograms.json` | The histogram dashboard: histograms, ROIs, zooms, layout. |
| `conf/current.json`, `conf/tetram.json`, `conf/rbd9103.json` | The beam-current module, its per-device settings and the lifetime charge. |
| `conf/stats.json` | The Graphite server, the monitored metrics and the sampling cadence. |
| `conf/alerts.json`, `conf/alert_log.json` | The alert rules, and the record of what they did. |
| `conf/telegram_settings.json`, `conf/zulip_settings.json` | Transport credentials. |
| `conf/grafana_settings.json`, `conf/elog_settings.json` | Grafana and ELOG addresses and service tokens. |
| `calib/<name>_<id>.cal` | Per-channel energy calibration. Not copied into the run directory. |
| `data/run<N>/` | The run: `.caendat` files, the board configurations, `current.txt`, `stats.csv`, `roi.json`, `metadata.json`. |
| `instance/daq-server.pid` | The backend's pid (in the installation directory, `WEBDAQ_HOME` when set), so `scripts/kill-server.sh` and the single-instance guard can find it. |
| `app.db` | Run metadata and users. |
| `metrics.db` (and `metrics.db-wal`, `-shm` while the server runs) | The built-in store of rates and trends, when the experiment does not use a Graphite server. See [Rates and trends](metrics.md). |

Nothing in this list needs to be created by hand; the server writes a default on first use and keeps an unreadable `conf/settings.json` aside rather than replacing it.

---

## 5. Legacy and dead paths

**Each of these looks live until you look twice**, so it is named here rather than left for you to find — the usual cost of the ones below is an afternoon spent changing code that nothing calls.

| Path | Status |
|---|---|
| `server/app/routes/faraday.py` | Never registered as a blueprint. `/faraday/*` returns 404. |
| `frontend/src/api/cache/route.ts` | Outside the App Router and imported by nothing — superseded by `src/app/api/cache/route.ts`. |
| `frontend/src/app/activity/page.tsx` | A redirect to `/troubleshoot`, kept because the old address is in control-room browser histories. |
| `frontend/src/app/board/page.tsx` | Still works, but no longer in the navigation: the `Board` component is rendered inside Settings. |
| `histogram-configs.json`, `roi-cache-enhanced.json`, `dashboard-settings.json` | The dashboard's old home in `frontend/cache/`. If they are still there, the DAQ server reads them once to seed `conf/histograms.json`, and never writes them again; `WEBDAQ_FRONTEND_CACHE` pointed at an empty directory switches the import off. |
| `server/conf/tuning_backups/` | An empty directory no code refers to. |

Earlier releases also had `server/json/` (per-model register templates) and `conf/topology.xml` (the XDAQ topology). Both are gone: a board's register set is read from the hardware, or fabricated by `app/utils/board_defaults.py` in test mode, and there is no XDAQ to describe.
