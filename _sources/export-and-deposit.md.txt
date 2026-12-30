# Exporting data and depositing it in a repository

A run directory describes one run. What is handed to a collaborator, put on an
archive disk or deposited in a repository is several runs together, and it has
to say of itself what it is. This chapter is about getting data out: a
**dataset** of chosen runs, the run table as a file, how to cite, and a deposit
in Zenodo (or another repository) that gives the data a DOI.

---

## 1. Exporting runs

**Logbook → Runs**: tick the runs and press **Export N runs…** — or, with
nothing ticked, **Export data…** to export the runs the table shows with its
filters, or to choose by date, run type and quality flag. On a run's own page the button is
**Export…**. Operators and administrators can export; viewers cannot.

The dialog asks what goes in, and shows the size of each part and of the whole
before anything is written:

| | |
|---|---|
| Raw data files | `.caendat`, `.h5`, `.wdlm` (list-mode events of a board read through a driver, and of demo runs) — most of the size |
| Converted files | the ROOT file of each run that was converted |
| Run records | `metadata.json` and `ro-crate-metadata.json` of each run |
| Calibration | the `.cal` files and `calib_history.jsonl` |
| Board configuration | the register dumps, histogram and coincidence settings, regions of interest |
| Beam current and statistics | `current.txt`, `stats.csv` |
| Logbook entries | what was written about these runs, with the attachments |
| Run report | a summary of each run to read |

It is written as one zip, one zip per run, or a directory, on the acquisition
computer in `exports/` of the experiment, in the background: the dialog shows
how far it is, **Logbook → Exports** shows it after the page was closed or
reloaded, and it can be stopped. Data files are stored in the zip as they are
unless *Compress the data files* is ticked (smaller and much slower).

What protects the measurement:

- an export is refused when it would leave less than 1 GB free on the disk;
- the run being taken is left out;
- exports are removed after 14 days (*Settings → Data repository*), and are not
  part of the backups: an export is a copy and can be made again.

A zip up to 1 GB can be downloaded from the page. A larger one stays in the
folder; **Exports** shows where, and a `curl` command that fetches it with an
API token and goes on after an interruption.

**Another folder.** An administrator of the experiment can have a dataset
written somewhere else — an archive disk — but only to a folder whoever looks
after the computer has allowed, in `export_locations.json` of the installation
directory:

```json
{"locations": [{"name": "Archive disk", "path": "/mnt/archive/webdaq"}]}
```

(or in the environment variable `WEBDAQ_EXPORT_LOCATIONS`). The page sends the
name, never a path. What is written there is not removed after 14 days.

## 2. What a dataset is

```
ro-crate-metadata.json   the dataset for programs (RO-Crate 1.1): the experiment, its
                         people and licence, every run as a nested dataset, every file
                         with its size and SHA-256
README.md                the same for a person: what the experiment is, the table of
                         runs, the layout, how to read the files, the licence, how to cite
runs.csv, runs.json      the run table with every run parameter
manifest-sha256.txt      the checksums once more, for `sha256sum -c`
verify.py                checks every file against the crate; needs only Python
logbook/                 logbook.md, logbook.json and the attachments
runs/run<N>/             the files of the run, metadata.json, ro-crate-metadata.json, report.md
```

A dataset written as one zip per run unpacks into the same directory.

`metadata.json` and `ro-crate-metadata.json` of each run are written anew for
the dataset: they list the files that are in it, with their checksums, and name
under `"Not In This Dataset"` the files of the run that were left out.

**Checking a copy.** In the dataset's directory, `python verify.py` (or
`sha256sum -c manifest-sha256.txt`) compares every file with its checksum. For
an export still on the acquisition computer, **Check** under *Logbook → Exports*
does the same and also checks that the dataset is the RO-Crate it says it is.

**The run table alone**, without an export: the links *runs.csv* and *runs.json*
at the bottom of the dialog, or

```
GET /exports/run-table?format=csv            every run
GET /exports/run-table?format=json&runs=41,42,50-53
GET /exports/run-table?from=2026-03-01&to=2026-03-31&run_type=longrun&flag=good
```

## 3. How to cite

A run's page shows **Cite this** with a copy button, deposit or not. Before the
data have a DOI the sentence ends with the run's permanent identifier:

> Maria Rossi; Luca Bianchi (2026). Run 41 of Alpha capture on 14N [Data set]. LUNA 400 kV. urn:uuid:…

and once the run is part of a published deposit, with the DOI of that deposit.
The same sentence is `"Citation"` in `metadata.json` (schema version 5) and the
`citation` of the run's RO-Crate. Fill in *Settings → Experiment description*
(title, creators with ORCID iDs, licence) first: it is what all of this is made
of.

## 4. Depositing in a repository

A repository keeps a copy for good and gives it a DOI. WebDAQ talks to
**Zenodo** and to any other repository that runs InvenioRDM.

**Setting it up** (*Settings → Data repository*, administrators of the
experiment):

- **Which repository.** The Zenodo *sandbox* until you choose otherwise: it
  works like Zenodo, but its records are not kept and its DOIs are not real. Do
  the first deposit there. Zenodo itself, or another repository by its address,
  is an explicit choice.
- **Access token.** Made in your account on the repository (on Zenodo:
  *Applications → Personal access tokens*, scopes `deposit:write` and
  `deposit:actions`; the sandbox has accounts and tokens of its own). It is
  kept in `conf/repository_settings.json`, never shown again, never sent to
  another address, and is in a backup only when the backup includes passwords.
  **Try the token** asks the repository whether it works.
- **Community** (optional) and a default licence.

**Making a deposit** — administrators of the experiment only, and never an API
token:

1. Choose the runs and what goes in, as for an export, and press **Deposit in a
   repository…**.
2. The form is filled in from the experiment description: title, description,
   creators with ORCID iDs, keywords, licence, the dates the data were taken,
   related works. Correct what needs it.
3. **Create draft.** The repository makes a draft record and reserves a DOI.
   The dataset is then written with that DOI in its README, its crate and each
   run's record, and sent: `README.md`, `runs.csv` and `ro-crate-metadata.json`
   to read on the record's page, and the dataset as one zip per run. *Logbook →
   Exports* shows how far it is. If the connection breaks or the server is
   restarted, **Go on** sends what has not arrived; files that arrived are not
   sent again.
4. **Read the draft on the repository.** Nothing is public yet.
5. **Publish** — there, or with **Publish…** here, which asks you to confirm
   that it cannot be undone. WebDAQ never publishes by itself. With a community
   set, publishing sends the record to its curators instead.
6. The DOI is written to each run: its `doi`, its `metadata.json`, its RO-Crate
   (as identifier and citation), and it is shown on the run's page. A record
   published on the repository itself is noticed when an administrator opens
   *Logbook → Exports*.

A draft can be discarded. A published record cannot be removed; a **new
version** of it can be deposited (*New version…*), which is another record of
the same family with a DOI of its own. A deposit made on a test repository can
be taken off the list again, which gives the runs back the DOI they had before.
Simulated runs (demo mode) are only accepted by a test repository.

Zenodo takes 50 GB and 100 files in one record: deposit a large campaign in
several parts, or without the raw data.

Everything here is recorded in the audit trail (*kind: Exports and deposits*).
