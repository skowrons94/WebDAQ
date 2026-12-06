# WebDAQ — data acquisition in a browser

![GitHub commit activity](https://img.shields.io/github/commit-activity/m/skowrons94/WebDAQ) ![GitHub Release](https://img.shields.io/github/v/release/skowrons94/WebDAQ?include_prereleases) <img alt="Documentation" src="https://img.shields.io/badge/Documentation-up-green?logo=Github&link=https%3A%2F%2Fskowrons94.github.io%2FWebDAQ%2Findex.html">

![The dashboard during a run, in demo mode](imgs/dashboard.png)

Run control for nuclear-physics experiments, in a browser. Configure the
digitizers, tune the filters against a live spectrum, take runs, watch the
rates and the beam current, keep the logbook and hand the data on with its
description — from one interface, on the DAQ computer or from any PC on the
network. It is made to be installed by any laboratory — nothing about one
laboratory is built in — and it is tested at the LUNA underground accelerator
laboratory.

It is **one program that runs as a service**. The server reads the boards,
writes the run files and serves the pages itself; there is nothing else to
install next to it (no Graphite, no ELOG server, no Node.js at run time), though
it works with those where a laboratory has them.

---

## What it does

| | |
|---|---|
| **Boards** | CAEN digitizers (USB, optical/CONET, A4818, VME) through [CaenDAQ](https://github.com/skowrons94/CaenDAQ), a C++ library bound into the server; Struck SIS3316 over Ethernet ([doc/sis3316.md](doc/sis3316.md)). Other hardware is added as a **driver plug-in**: one Python file, with an example and a test kit ([doc/hardware-plugins.md](doc/hardware-plugins.md)). |
| **Runs** | One file per run across all CAEN boards, synchronised by the boards' own start mode. The parameters recorded with each run (beam energy, target, bias…) and the run types are the experiment's own, set in *Settings*. |
| **Online tuning** | Change thresholds, gates and trapezoid parameters **while the run is going**, and watch the trace and the spectrum react. |
| **Spectra** | Per-channel spectra, waveforms and PSD plots; named regions of interest with live counts; online coincidences with energy conditions, written to a file of their own or instead of the raw data. |
| **Rates and trends** | Event, pile-up, lost and saturation rates per channel, beam current and charge, and any value a laboratory sends — kept by WebDAQ itself, or on a Graphite server where there is one. |
| **Logbook** | A timeline of entries, runs and run notes: typed entries (shift summary, problem, hardware change… the experiment's own list), attachments, replies, edit history, search and export. An external ELOG can be used next to it. |
| **Alarms** | Rules on any rate, metric, beam current, run state or disk space, with severity, hold time and a preview on the last day's data; active / acknowledged / cleared; sent by e-mail, webhook (Slack, Mattermost, Teams, ntfy), Telegram or Zulip. |
| **Data out (FAIR)** | Every run carries its metadata and an RO-Crate. Runs are exported as a dataset with README, run table and checksums, and deposited on Zenodo (or another InvenioRDM repository) as a draft; the DOI comes back to the runs. |
| **People** | Accounts with roles (viewer, operator, administrator), access per experiment, API tokens for scripts ([doc/api.md](doc/api.md)), and an audit trail of who did what. |
| **Looking after itself** | A *System* page that says what is wrong and what to do, a support bundle with the secrets removed, daily backups, updates from the page with automatic going-back, and the manual inside the program. |
| **Offline analysis** | Graph workflows for converted events: conversion, calibration, ROI counts, charge-normalised yields, scan plots ([doc/analysis.md](doc/analysis.md)). |

**Stack** — Flask + SQLAlchemy on the server, React/Next.js pages built once
and served by the server, CaenDAQ (C++/pybind11) for acquisition. The CAEN run
files keep the XDAQ header layout, so they convert with
[RUReader](https://github.com/skowrons94/RUReader); ROOT is needed only for that.

---

## Install

| | |
|---|---|
| **Windows** | run `webdaq-<version>-windows-x64-setup.exe` from the [release page](https://github.com/skowrons94/WebDAQ/releases) |
| **Linux** | unpack `webdaq-<version>-linux-x86_64.tar.gz` and run `sudo ./install.sh` |
| **Docker** | `docker compose up -d` |
| **From source** | `git clone --recurse-submodules …`, then `python scripts/standalone.py setup` and `service install <working directory>` |

Each is a few steps in the [installation guide](doc/installation.md). The
installer and the Linux package carry their own Python, run as a service,
listen on this computer only unless told otherwise, and update themselves from
*Settings → Installation → Updates*. CAEN boards need CAEN's libraries on the
computer and [one more step](doc/installation.md#caen-boards).

Then open `http://localhost:5001`. The first visit creates the
**administrator**, and a short **setup guide** follows: the laboratory's name,
what it uses, the boards, the run parameters, a 10-second test run.

### Trying it without hardware

Choose *Just try it* in the setup guide, or start with `--demo`: a simulated
digitizer with detector-like spectra and a simulated beam current. Runs,
spectra, the logbook, alarms and export all work, and everything taken this way
is marked as simulated.

```bash
python scripts/standalone.py serve <working directory> --demo
```

---

## Running it

The DAQ server is a **service**: it starts with the computer, is started again
by itself if it fails or stops answering, and closes a run properly when it is
stopped. The same words on Linux and Windows (`webdaq service …` in an
installed package):

```bash
python scripts/standalone.py service install <working directory>   # once
python scripts/standalone.py service status                        # installed? running? since when? where?
python scripts/standalone.py service start | stop | restart | logs | uninstall
```

The pages neither start nor stop it. They show whether it answers, reconnect by
themselves when it comes back, and let an administrator restart it from the
*System* page. More experiments are made and opened under *Settings →
Experiments*; each is a folder with its own runs, settings and logbook. See
[Running it](doc/installation.md#running-it).

---

## How far it has been tested

Said plainly, because a DAQ is trusted with beam time:

- The automated tests (about 2,000 on the server, 300 on the pages) run on
  Linux and Windows on every push, with simulated boards.
- The acquisition is tested at LUNA with CAEN digitizers and beam, on Linux.
- **Not yet run on real hardware:** Windows with real boards, and the pieces
  added most recently — the Windows installer, updates from the page, driver
  plug-ins with a real device.
- **Not yet tried against the real service:** the Zenodo deposit (built against
  a stand-in server; try it on the Zenodo sandbox first), and e-mail and chat
  delivery of alarms beyond local stand-ins.

---

## Documentation

The manual is inside the program (*Help*, and the **?** on every page), in
`doc/`, and at
[skowrons94.github.io/WebDAQ](https://skowrons94.github.io/WebDAQ/index.html).

| Chapter | Read it for |
|---------|-------------|
| [Getting started](doc/getting-started.md) | The first hour: installing, the setup guide, the first run. |
| [Daily use](doc/daily-use.md) | For the person on shift: runs, the logbook, flags, alarms, what to do when a board drops. |
| [Administration](doc/administration.md) | Accounts, tokens, experiments, backups, updates, the System page. |
| [Installation](doc/installation.md) | The Windows installer, the Linux package, Docker, from source; running as a service; updating and uninstalling. |
| [A complete session](doc/example-session.md) | One run from a cold machine to a written logbook entry. |
| [How WebDAQ works](doc/details.md) | What happens when you press Start, what is stored and where. |
| [CAEN digitizers](doc/caen-settings.md) | Adding boards, trigger and trapezoid settings, PSD gates, synchronisation, online tuning. |
| [Other hardware](doc/hardware-plugins.md) | Writing a driver for a digitizer or a current meter. |
| [Spectra and ROIs](doc/histograms-and-rois.md) · [Coincidences](doc/coincidences.md) | The histogram dashboard, regions of interest, online coincidences. |
| [Beam current and charge](doc/current-and-charge.md) | The current modules and what the accumulated charges mean. |
| [Rates and trends](doc/metrics.md) · [Monitoring and alerts](doc/monitoring-and-alerts.md) | The built-in store, sending your own values, alarm rules and where they are sent. |
| [Run data](doc/run-data.md) · [Export and deposit](doc/export-and-deposit.md) | What a run leaves on disk, datasets, repositories and DOIs. |
| [The API](doc/api.md) | Reading runs and pushing notes or values from a script. |
| [User guide](doc/usage.md) | Screen by screen: every page and control. |
| [Troubleshooting](doc/troubleshooting.md) | When something does not work. |
| [Server architecture](doc/server-architecture.md) · [Directory structure](doc/directory-structure.md) | For developers. |

---

## Development

```bash
cd server && ./tests/run_tests.sh                                  # server tests, no hardware needed (about 10 minutes)
python server/tests/smoke_standalone.py --simulated-run            # a real server end to end, with a simulated run
cd frontend && npx tsc --noEmit -p . && npx vitest run -c tests/unit/vitest.config.mts
cd frontend && npm run build:static                                # the pages the server serves (frontend/out)
```

Work happens on the `dev` branch; `main` is what is released. For development
with the Next.js server (pages rebuilt as you edit) there is `lunadaq start`,
from a conda environment made by `./install.sh`:

```bash
git clone --recurse-submodules https://github.com/skowrons94/WebDAQ.git && cd WebDAQ && ./install.sh
```

<details>
<summary>Running the pieces by hand</summary>

Only needed if you are not using `install.sh` or are working on the server.

```bash
conda env create -f environment.yml   # or: conda env update -f environment.yml
conda activate webdaq   # "luna" on an older installation; another name if WEBDAQ_CONDA_ENV was set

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

[Apache License 2.0](LICENSE). You may use, change and redistribute WebDAQ, also inside other
products, provided the [NOTICE](NOTICE) file — which credits its authors — goes with
it. Contributions welcome: open an issue or a pull request.

* jakub.skowronski@pd.infn.it
* alessandro.compagnucci@gssi.it
