# Run data and conversion

What a run leaves on disk, what each file is for, and how to turn it into
something an analysis can read. The run directory is the unit of data: a copy of
`data/run1276/` is a complete, self-describing measurement, with the board
configuration it was taken with and a record of the beam that produced it.

---

## 1. The run directory

Everything a run writes goes into `data/run<N>/`, relative to the working
directory the server was started from. The directory is created when the run
starts, and only when **Save data** is on — a run with saving off still decodes,
fills spectra and publishes rates, it just writes nothing.

| File | Written | What it is |
|---|---|---|
| `run_<N>_0000.caendat` | during | The data. One unified binary stream for every board, with the same header layout the XDAQ-era files had, so the same converter reads old and new runs. |
| `run_<N>_0001.caendat`, … | during | The next parts, when a size limit is set. The header is written once, in the first file. |
| `run_<N>_<board>_<id>.wdlm` | during | The list-mode events of a board read through a driver that is not CAEN or SIS3316 — a laboratory's own digitizer, or the simulated board of demo mode: one file per board, 16-byte records after a one-line JSON header. [Adding your own hardware](hardware-plugins.md) gives the format and a three-line reader. Its settings are `<board>_<id>.json`, as for any board. |
| `run_<N>_coinc.wdqc` | during | The coincidence file: the hits of the gates set to **Write to file** on the Coincidences page, grouped into events, 32-byte records after a one-line JSON header ([Online coincidences](coincidences.md) gives the format). Written when **Save** (beside **Start run**) is *binary and coincidences* or *coincidences*; with *coincidences* it is the run's only event file and no `.caendat` is written. |
| `coincidences_summary.json` | at stop | What the coincidence file holds (events, hits, parts) and how many hits could not reach the gates, by cause. |
| `<model>_<id>.json` | at start | The board's complete register dump, copied out of `conf/` (with time stamp and energy recording switched on if a dump had them off). This is what makes the run reproducible: thresholds, gates, trapezoid parameters, start mode, as they were. |
| `<model>_<id>.cal` | at start | The board's energy calibration (offset and slope per channel), copied out of `calib/`. |
| `calib_history.jsonl` | on change | One line per calibration changed during the run: time, board, channel, new and previous coefficients, and the peaks it came from. |
| `coincidences.json` | at start | The coincidence gates and per-channel time offsets the online spectra used. |
| `histograms.json` | at start | The histogram ranges, rebinning and regions of interest in force. |
| `register_history.jsonl` | on change | One line per register written to a board during the run (Tuner, online settings): time, board, address and value. |
| `coincidences_history.jsonl` | on change | The coincidence gates and time offsets each time they were changed (or aligned) during the run. |
| `settings_history.jsonl` | on change | The same for an SIS3316: its complete settings each time they were changed during the run. A new histogram divider also restarts that board's spectra. |
| `current.txt` | during | The beam current, one row per sample, with the time relative to the start of the log. The first two lines name the start time and the columns. |
| `stats.csv` | during | The accelerator readings you selected on the Stats page, one row per sampling tick. |
| `stats.csv.part1`, … | during | Earlier rows of the same run, kept aside when the statistics were restarted mid-run (see [Troubleshooting](troubleshooting.md)). |
| `metadata.json` | at every change | The run's record — times, name, type, the experiment's run parameters with their units, charge, flag, notes, who started it, the boards and the software versions — written again whenever anything changes. |
| `ro-crate-metadata.json` | with `metadata.json` | The same record in the form repositories and other people's tools read (an RO-Crate): the run's identifier, creators and licence, every file with its size and what it is, every parameter with its unit. See [Identifiers, licence and RO-Crate](#identifiers-licence-and-ro-crate). |
| `roi.json` | at stop | Every region of interest defined at the time, with its counts. |
| `roi_history.csv` | during | The counts of each region of interest shown on the Overview, every 10 s, with the time and the charge accumulated in the run (see [Spectra and ROIs](histograms-and-rois.md)). |
| `run<N>.root` | on request | The converted file, produced by RUReader from every `.caendat` in the directory. Besides the data it holds the run record (`RunMetadata`, and each field under `Run/`), every configuration file above verbatim (`RunFiles/`), the beam current and the charge (`Current/`) and the monitored metrics (`Stats/`): the file alone says how its data was taken. |

**The database is the live record; `metadata.json` is the copy that travels.**
SQLite (`app.db`) is what the Logbook reads and writes. After every change the
same information is written into the run directory, so a directory copied to
another machine still knows its target, its charge and the firmware that took it.

---

### Run types

The kinds of run an experiment tells apart are its own too, in the same place
(*Settings → Run types and parameters*): a label, the value a run records, and
whether such a run is taken with beam on target — switched off for a
background, which the ELOG entry of the run then states. A new experiment has
long run, scan, background and calibration. A run keeps the type it recorded
when the list later changes.

### Run parameters

Every run has a name and a type. What else is recorded with it is the
experiment's own choice — a terminal voltage at an accelerator, a gas pressure
or a source position somewhere else — and is set under *Settings → Run types
and parameters*. The list belongs to the working directory (`conf/run_fields.json`),
so each experiment has its own. A new experiment starts with none: choose a
ready-made set in the setup guide (an accelerator's beam, an electrostatic
accelerator's terminal and probe voltage, a detector test) or define your own.
An experiment taken over from before the list existed keeps the terminal and
probe voltage every run then had.

A parameter is defined, not just named:

| | |
|---|---|
| Key | what files and programs call it; fixed once saved, because runs carry it |
| Label | what people call it |
| Type | number, text, or a choice from a list |
| Unit | for a number |
| Description | what exactly is meant, and where it is measured |
| Vocabulary term | optional: the address (URI) of the quantity in a shared vocabulary |
| Carry over | start the next run with the last value |

The parameters are asked for when a run starts, can be corrected afterwards
from the Logbook (*Edit entry…*), and are columns of the Logbook table (off by
default; switch them on under *Columns*).

**A value is stored with the definition it was entered under**, in the database
and in `metadata.json`:

```json
"Parameters": [
    {"Key": "gas_pressure", "Label": "Gas pressure", "Value": 0.35, "Type": "number",
     "Unit": "mbar", "Description": "Target chamber pressure",
     "Term": "https://…"}
]
```

So a copy of the run directory alone says what its numbers are, and a run keeps
what it recorded when the list later changes: renaming a parameter, changing
its unit or removing it never rewrites runs already taken. This is what makes
the run metadata reusable by someone who was not there (the *I* and *R* of
FAIR); filling in descriptions and, where one exists, a vocabulary term is what
makes it so in practice.

`metadata.json` carried `"Schema Version": 2` since the parameters were added,
`3` since the identifiers were (next section) and `4` since the logbook
entries of a run are in it. Since version `5`:

- `"Terminal Voltage"` and `"Probe Voltage"` (both in kV) are written at the
  top level, for readers of version 1, **only for a run that recorded them**.
  An experiment without those parameters has no such keys; every parameter of
  every run is under `"Parameters"`, with its unit.
- `"Start Time"`, `"Stop Time"` and `"Updated At"` carry their offset from UTC
  (see *Times* below).
- `"Citation"` is the sentence to cite the run by (see
  [Exporting data and depositing it](export-and-deposit.md)).
- `"Installation"` names the installation the run was taken with, and its
  laboratory or institute where one is set.

`"User"` is the name of the account that started the run.

### Times

One rule for everything that leaves the server — the pages, `metadata.json`,
`stats.csv`, a logbook draft, the run list saved as CSV: **a time is written
with its offset from UTC** (`2026-10-22T09:45:00+02:00`), so it means the same
moment wherever it is read. Any program reads that form
(`datetime.fromisoformat`, `pandas.to_datetime`, a browser).

What is kept inside is of two kinds, for historical reasons:

| | Kept as |
|---|---|
| A run's start and end, the dates of accounts and API tokens, the histories of settings (calibrations, coincidence gates) | the DAQ computer's local wall-clock time. The run's own files are aligned on that clock: the first line of `current.txt` (`### Start time: … ###`) is local time **without** an offset, as RUReader and the analysis read it. |
| The logbook's entries, the audit trail, the backups, the built-in metric store | UTC |

Nothing already stored was changed when the offsets were added. Two things to
know when the DAQ computer's time zone is changed, or an experiment is moved
to a computer in another zone: its earlier run times are then read on the new
computer's clock, and the hour that is repeated when summer time ends cannot
be told apart in a local time. Run the DAQ computer on a fixed zone if either
matters.

How the pages *show* a time — each person's own time zone, UTC, or one zone
for everybody, and the order of a date — is set under *Settings →
Installation → Dates and times* and changes nothing that is stored or
exported.

### Identifiers, licence and RO-Crate

A run number means something only inside one measurement directory: every
experiment has a run 12. To be found, cited and reused by someone else, data
need a name that means the same everywhere, the names of the people who took
them, and a statement of what others may do with them. That is the *F* and the
*R* of FAIR, and it is three things here.

**Identifiers.** Each run gets an identifier when it starts, and the experiment
— the working directory — gets one the first time it is needed. Both are UUIDs,
written as `urn:uuid:…`; they are made once and never change, whatever is
edited afterwards. Runs taken before this existed were given theirs when the
database was brought up to date. The run's is on its page (Run details →
Overview, with a copy button) and in its files; the experiment's is under
**Settings → Experiment description**.

- What it buys you: a run can be referred to in a paper, a logbook or another
  dataset without ambiguity, and a file that has travelled can be traced back
  to the run and the experiment it came from.
- Starting a run under a number that already has one makes a new identifier:
  new data are another dataset. A copied or restored working directory keeps
  its experiment identifier (it is the same experiment); a new experiment made
  from the installation's template gets its own.
- A UUID is not a link: nobody can look it up on the web. That is what a DOI
  is for, below.

**The experiment description** (Settings → Experiment description; kept in
`conf/experiment.json`). A title, a description, keywords, the facility, the
funding, and the **creators** — the people to be named when the data are cited,
each optionally with an [ORCID iD](https://orcid.org) and an affiliation with
its [ROR](https://ror.org) id. The ORCID iD is checked to its last digit, so a
typing mistake cannot credit somebody else. All of it is copied into every run
directory, so a single run that reaches a colleague still says whose it is.
It is written the next time the run's record changes (start, stop, a note, a
flag, a label), not into all old runs at once.

**The licence.** Under what terms others may reuse the data. Four are offered
by name — CC-BY-4.0 (reuse with attribution; the usual choice for research
data), CC0-1.0 (no conditions), CC-BY-SA-4.0, CC-BY-NC-4.0 — or you can enter
the web address of another licence, or a sentence ("embargoed until 2028").
**None is chosen by default, and data without a licence may not be reused by
anyone but their creators**, however openly they are stored: the page says so
until one is chosen, and the run's files say so in words. Choosing a licence is
a decision of the collaboration (and sometimes of the funder or the
laboratory); WebDAQ only records it.

**`ro-crate-metadata.json`.** `metadata.json` is complete, but in WebDAQ's own
words. Next to it, every run directory gets the same content as an
[RO-Crate](https://www.researchobject.org/ro-crate/) (version 1.1): a JSON-LD
file in the schema.org vocabulary. It states the run (identifier, name,
description, start and stop, creators, licence, the experiment it is part of,
the funding), every file in the directory (name, size, format, what it is),
each run parameter as a value with its unit and — where you gave one — its
vocabulary term, and how the run was taken (who started it, the boards with
model, serial number and firmware, the software versions).

- What it buys you: the directory is a research object as it stands. Zenodo,
  Dataverse, WorkflowHub and RO-Crate tools read this file, so a run zipped and
  uploaded describes itself there, and a script can find "the beam-current
  file" or "the gas pressure and its unit" without knowing WebDAQ.
- It is rewritten whenever `metadata.json` is, from the same content, so the
  two cannot disagree. You never need to edit it.

```json
{ "@id": "./", "@type": "Dataset",
  "identifier": "urn:uuid:3f0c8a4e-6f1d-4c58-9d6b-0e2a51c7b9aa",
  "name": "Run 1276 — TaN #3",
  "creator": [{ "@id": "https://orcid.org/0000-0002-1825-0097" }],
  "license": { "@id": "https://creativecommons.org/licenses/by/4.0/" },
  "isPartOf": { "@id": "urn:uuid:156cdf07-a588-4341-88ce-5f84572c6849" },
  "hasPart": [{ "@id": "run_1276_0000.caendat" }, { "@id": "current.txt" }],
  "variableMeasured": [{ "@id": "#parameter-gas-pressure" }] }
```

**What WebDAQ does not do.** It does not publish anything, does not upload
anything, and does not make DOIs. Nothing leaves the acquisition machine
because of these settings. Depositing is yours:

1. Choose a licence and name the creators, before the data leave the machine.
2. Deposit the run directories (or the whole experiment) in a repository that
   keeps data and gives DOIs — [Zenodo](https://zenodo.org), or the one your
   institution or funder asks for.
3. The repository gives you a DOI. Record it here: for the experiment as a
   whole under Settings → Experiment description, for a single run on that
   run's page (Overview → DOI). It is checked for its shape only
   (`10.5281/zenodo.1234567`), not looked up. From then on `metadata.json` and
   the crate carry it, so later copies of the run point at the published one.

In `metadata.json` (version 3) this is `"Identifier"`, `"DOI"` (only once the
run has one) and an `"Experiment"` block with the experiment's identifier,
title, creators, licence, DOI and funding.

## 2. The data file

`.caendat` is the raw CAEN aggregate stream with a small header in front of it.
The header names the boards — sampling period, time-tag period, DPP version,
channel count and register id for each — and then the aggregates follow as the
boards produced them. There is no trailer, which is deliberate: a run killed by a
power cut is still readable up to the point where it stopped.

Two consequences worth knowing on shift:

* **One file holds every board.** The boards are interleaved in one stream rather
  than written side by side, which is what makes a synchronised run a single
  object with one time origin.
* **Nothing is ever overwritten.** Starting a run in a directory that already has
  data writes `_1`, `_2`, … rather than replacing what is there, and the dashboard
  asks before reusing a run number at all.

---

## 3. Converting to ROOT

Conversion is offline and does not touch the run: it reads the `.caendat` files
and writes `run<N>.root` next to them, using RUReader.

Open **Logbook → the run → Convert**. The tab shows what the installed RUReader
can do, because the options are read from the converter itself rather than
assumed; a build that does not offer a flag does not show it. Start the
conversion and leave the page if you like — it runs on the server, in the
background, and the tab reports progress and the last lines of the converter's
log when it finishes.

A conversion that fails leaves the `.caendat` files untouched. The log tail is
the first thing to read; a truncated final aggregate from an interrupted run is
the usual cause, and `--ignore-fail` (passed automatically when the installed
converter supports it) is what gets the rest of the data out.

A run saved with *coincidences* has no `.caendat`: Convert then
gives its coincidence file to RUReader, which recognises it (by its first line,
`WDQC1`) and writes the same tree as for a `.caendat` with the same boards, with
the same run record, current and charge, plus three branches: `Event`,
`EnergyKeV` and `Gates`. The header of each part is kept as
`CoincidenceHeader`. RUReader converts such a file from the command line too:
`RUReader -i data/run42 -o run42.root`. With an older RUReader, WebDAQ converts
the file itself (with uproot): the same branches, without the run record.

A run saved with *binary and coincidences* has both files. **Convert to ROOT**
converts the `.caendat`; **Convert coincidences** converts the coincidence file
to `run<N>_coinc.root`, beside it. A run cannot be converted while it records.

---

## 4. Checking a run that was interrupted

```bash
cd server
python scripts/check_run_integrity.py data/run1276
```

The script walks the file structure without converting anything and says whether
the header, the board definitions and the aggregate chain are consistent. Use it
after a crash, a full disk or a power cut, before deciding whether a run is worth
converting.

---

## 5. Reading the run back in the Logbook

**Logbook → the run** opens the run's own page, which reads the directory rather
than only the database:

* **Overview** — times, duration, target, voltages, run type, accumulated charge,
  the flag, and the file inventory with sizes.
* **Notes** — the free-text record, editable after the fact.
* **Beam Current** — `current.txt` plotted, with the charge integrated over the
  whole run (start to stop, see [current and charge](current-and-charge.md)),
  from every sample rather than the drawn points.
* **Stats** — one plot per metric from `stats.csv`, each labelled with the alias
  and unit you gave it on the Stats page. A final row still being written is
  dropped rather than plotted, because half a number drawn as a value looks like
  a cliff that never happened.
* **Boards** — the register dumps copied in at run start, so you can see what the
  run was taken with without opening the files.
* **Convert** — section 3 above.

---

## 6. Housekeeping

**Run numbers** live in `conf/settings.json` and advance on Stop, only when
saving. Set the number by hand on the dashboard when a campaign needs to continue
an older series — the dashboard warns before reusing a directory that already
holds data.

**Disk.** A rate of a few MB/s is normal for a busy chain; the dashboard shows
the current write rate, and **Board Health** shows the bytes each board has
handed to the writer. If the write queue cannot keep up, the blocks it refuses
are counted as *Dropped* on Board Health — that counter is lost data, and it is
the one number on that page that should always be zero.
