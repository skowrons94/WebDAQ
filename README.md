# WebDAQ — data acquisition for the LUNA experiment

![GitHub commit activity](https://img.shields.io/github/commit-activity/m/skowrons94/WebDAQ) ![GitHub Release](https://img.shields.io/github/v/release/skowrons94/WebDAQ?include_prereleases) <img alt="Documentation" src="https://img.shields.io/badge/Documentation-up-green?logo=Github&link=https%3A%2F%2Fskowrons94.github.io%2FWebDAQ%2Findex.html">

![Dashboard](imgs/dashboard.png)

Run control for CAEN digitizers, in a browser. Configure the boards, tune the
filters against a live spectrum, take runs, watch the rates and the beam
current, and write the shift entry — from the same interface, on the DAQ machine
or from any PC on the network.

Acquisition runs **in process**: the boards are read, decoded and written by
[CaenDAQ](https://github.com/skowrons94/CaenDAQ), a C++ library bound into the
Python server. There is no XDAQ, no Docker container and no spy socket in the
data path. The `.caendat` files keep the XDAQ header layout on purpose, so runs
from any version convert with the same
[RUReader](https://github.com/skowrons94/RUReader).

---

## What it does

| | |
|---|---|
| **Boards** | Scan the links for connected digitizers (USB, optical/CONET, A4818, VME), add them, and keep their full register configuration in one file per board. Struck SIS3316 digitizers join over Ethernet ([doc/sis3316.md](doc/sis3316.md)). |
| **Acquisition** | One unified `.caendat` file per run across all boards, with multi-board synchronisation driven by the boards' own start mode. |
| **Online tuning** | Change thresholds, gates and trapezoid parameters **while the run is going**, and watch the trace and the spectrum react. Only the parameters that are safe to move mid-run are sent to the board. |
| **Monitoring** | Per-channel spectra, waveforms and PSD plots; event, pile-up, lost and saturation rates per channel; beam current and accumulated charge. |
| **Spectra & ROIs** | Named regions of interest with live counts, defined once on the server: the same dashboard on every screen, restored after a restart, and written into each run as `roi.json`. |
| **Slow control** | Beam current from a TetrAMM, an RBD 9103, or a value the accelerator already publishes to Graphite — plus any other metric, recorded into each run's `stats.csv`. |
| **Offline analysis** | Graph workflows for converted ROOT events: batch conversion, detector selection, calibration, ROI counts, charge-normalised yields and scan plots. See [Analysis](doc/analysis.md). |
| **Bookkeeping** | Run metadata for FAIR-compliant conversion, the collaboration's PSI ELOG logbook, and Grafana alert rules tied to the run. |
| **Watching** | Per-board readout counters, alerts on board failure, a board that stops producing data, beam current or any Graphite value — to Telegram or Zulip — with a history of what happened and the recovery next to it. |

**Stack** — Flask + SQLAlchemy on the server, React/Next.js in the browser,
CaenDAQ (C++/pybind11) for acquisition, ROOT for histograms; rates and trends
kept by WebDAQ itself, or on a Graphite server (with Grafana) where there is one.

---

## Install

Linux for real hardware (the CAEN drivers are Linux-only). macOS works in test
mode, without boards.

```bash
git clone --recurse-submodules https://github.com/skowrons94/WebDAQ.git
cd WebDAQ
./install.sh
```

The script is **idempotent** — re-run it any time and it skips what is already
in place. It asks once for the backend API URL (see
[Reaching it from another PC](#reaching-it-from-another-pc)).

It installs, in order: system build tools → the `CaenDAQ` and `RUReader`
submodules → Miniforge if no `conda` is found → the `luna` environment from
`environment.yml` (Python, ROOT, Node.js, Flask, the ELOG client) → `RUReader`
(offline `.caendat` → ROOT converter) → the `caendaq` Python module → the
frontend build → the `LunaDAQ` shell command.

---

## Run it

The DAQ server runs as a **service**: it starts with the computer and is
started again by itself if it fails. On the DAQ computer (Windows: `webdaq
service …` as administrator):

```bash
python scripts/standalone.py service install <working directory>   # once
python scripts/standalone.py service start                         # then open http://localhost:5001
python scripts/standalone.py service status                        # installed? running? since when? where?
python scripts/standalone.py service logs | restart | stop | uninstall
```

The web pages neither start nor stop it. They show whether it answers, wait
for it and reconnect by themselves when it does not, and let an administrator
restart it from the *System* page. To try it first, in a terminal:
`python scripts/standalone.py serve <working directory> --test`.

You do **not** need to create a database by hand: the working directory is
created with its database and `conf/`, `calib/`, `data/` folders, and further
experiments are made from *Settings → Experiments*.

There is no built-in account: the first time, the page asks you to create the
**administrator**, who adds everyone else under *Settings → Users* as viewer
(read-only), operator or administrator. From a terminal: `lunadaq users add
<name>`. See [installation](doc/installation.md#accounts).

It is **one process**: the DAQ server serves the pages itself, with no
Node.js at run time. Without conda, on any system, Windows included:
`python scripts/standalone.py setup`, then `service install`; in a container:
`docker compose up -d`. For development with the Next.js server there is
`lunadaq start`. See [Running it](doc/installation.md#4-running-it).

Nothing about one laboratory is built in. The name, the modules in use, the
current module (or none), the run types and the parameters recorded with each
run are all set from *Settings*, and one experiment's settings can be saved as
the template every new one starts from. See
[Making it yours](doc/installation.md#making-it-yours).

### Without hardware

```bash
cd server && TEST_FLAG=True python main.py
```

Simulated digitizers and a simulated picoammeter: boards can be scanned, added
and tuned, runs produce data files, and the charge integrates. Good for trying a
procedure before touching the real setup.

### Reaching it from another PC

`NEXT_PUBLIC_API_URL` is baked into the frontend at build time and used by your
**browser** to reach the DAQ server. Left at `http://127.0.0.1:5001`, the page
only works on the PC that runs the server — every other machine reads
`127.0.0.1` as *itself*.

```bash
# frontend/.env
NEXT_PUBLIC_API_URL=http://192.168.1.50:5001    # the DAQ machine's address
```

```bash
cd frontend && npm run build                     # required after changing it
```

`install.sh` sets this from its prompt. Other PCs need to reach both `:3000` and
`:5001` on that address; over the internet you additionally need a public
name and the matching firewall rules.

---

## Documentation

Everything is in `doc/`, and builds with Sphinx (`cd doc && make html`). The same
material is also a single PDF — `manual/webdaq-manual.pdf`, rebuilt with `make`
in `manual/` — for printing, for a new shift crew, or for a machine with no
network.

| Chapter | Read it for |
|---------|-------------|
| **[A complete session](doc/example-session.md)** | One run from a cold machine to a written logbook entry. **Start here.** |
| [How WebDAQ works](doc/details.md) | What happens when you press Start, what is stored and where, and what can be changed while a run is going. |
| [CAEN digitizers](doc/caen-settings.md) | Scanning and adding boards, trigger and trapezoid settings, PSD gates, worked examples for HPGe and scintillators, multi-board synchronisation, online tuning. |
| [Spectra and ROIs](doc/histograms-and-rois.md) | The histogram dashboard, regions of interest, and the per-run `roi.json`. |
| [Beam current and charge](doc/current-and-charge.md) | TetrAMM, RBD 9103 and monitored-metric settings, and what the two accumulated charges mean. |
| [Rates and trends](doc/metrics.md) | Keeping rates and monitored values without a Graphite server: the built-in store, sending your own values, sizes and speed. |
| [Monitoring and alerts](doc/monitoring-and-alerts.md) | What Graphite and Grafana each do, the Stats page, `stats.csv`, run-linked alerts, Telegram and Zulip, Board Health, the alert history and recovery. |
| [ELOG](doc/elog.md) | Reading and writing the collaboration logbook from run control. |
| [Installation](doc/installation.md) | Getting it onto a machine, and starting it in a tmux session. |
| [User guide](doc/usage.md) | Screen-by-screen reference: every page, every control, and what is refused when. |
| [Run data and conversion](doc/run-data.md) | What a run leaves on disk, converting it to ROOT, and checking an interrupted run. |
| [Directory structure](doc/directory-structure.md) | What lives where, in the repository and in a working directory. |
| [Server architecture](doc/server-architecture.md) | How the backend is put together. |
| [Troubleshooting](doc/troubleshooting.md) | When something does not work — the Troubleshoot page, the five recovery actions, and the symptoms worth recognising. |

Published at
[skowrons94.github.io/WebDAQ](https://skowrons94.github.io/WebDAQ/index.html),
rebuilt automatically from `doc/` on every push to `main`.

---

## Development

```bash
cd server && ./tests/run_tests.sh     # server tests — no hardware needed
cd frontend && npx tsc --noEmit       # type check
cd frontend && npm run build          # required before `npm run start` sees changes
```

<details>
<summary>Running the pieces by hand</summary>

Only needed if you are not using `install.sh` or are working on the server.

```bash
conda env create -f environment.yml   # or: conda env update -f environment.yml
conda activate luna   # the environment environment.yml names; another name if WEBDAQ_CONDA_ENV was set

cd server
python scripts/users.py add <name>    # or create the administrator from the page
python main.py                        # TEST_FLAG=True for no hardware

cd ../frontend
npm install && npm run build && npm run start
```

The server brings the database schema up to date on every start, against the
database it is actually configured to use — a working directory with its own
`app.db` is upgraded too. Set `WEBDAQ_SKIP_DB_UPGRADE=1` to manage migrations
yourself.

To rebuild the acquisition module after changing the C++ (or after a `git pull`
that moves the submodule):

```bash
pip install server/native/caendaq
```

</details>

---

## License & contact

MIT — see [LICENSE](LICENSE). Contributions welcome: open an issue or a pull
request.

* jakub.skowronski@pd.infn.it
* alessandro.compagnucci@gssi.it
* gesue.riccardo@gssi.it
