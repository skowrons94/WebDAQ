# User guide

Every page, what it shows and what you can change from it. For the workflow of a
single run from start to logbook entry, read [A complete
session](example-session.md) first; this chapter is the reference you come back
to.

The navigation is the same on every page: **Dashboard, Logbook, Stats, DAQ,
Tuner, Troubleshoot, Alerts, Settings**. The header carries four things worth
knowing about:

* the **run status** — the run badge (see the table in §1.1) with an elapsed
  clock;
* the **server dot**: green and *DAQ server connected* while the DAQ server
  answers, red with a number when its own checks found a problem. It leads to
  the **System** page. Nothing is started or stopped from it: the server runs
  as a service on the DAQ computer and comes back by itself (see *When the
  server does not answer* below);
* the **bell**, which counts alerts nobody has looked at yet and turns amber when
  something was raised that reached nobody;
* **Search**, a command palette that jumps to any page, any dashboard tab or any
  settings section.

Logging in is per browser, and the session does not expire on its own. If it is
cleared you are told plainly that the run is unaffected: the DAQ server keeps
taking data with nobody logged in.

### When the server does not answer

Every page then shows the same message instead of its content: **The DAQ
server is not answering. If it runs as a service it restarts by itself — this
page reconnects automatically.** Under it is a countdown to the next try, a
**Try now** button, and — folded away — what to type on the DAQ computer to see
whether the service runs and to start it, for Linux, Windows and Docker.

You do not have to do anything. A server that crashed is back within seconds,
and the page carries on by itself; you are not logged out. If a run was going,
the new server closes it properly when it starts (its data are kept), and the
next run has to be started by hand. If the message stays for more than a
minute, look at the DAQ computer, or at the network between it and yours.

While an administrator restarts the server on purpose (the System page, or
opening another experiment) the message reads **The DAQ server is
restarting** instead.

---

## 1. Finding your way

Every page is in the sidebar on the left (on a phone, in the menu behind the ☰
button), grouped by what it is for:

| Group | Pages |
|---|---|
| **Run** | Overview, Channel rates, Monitored trends |
| **Data** | Histograms, Waveforms, PSD, Coincidences, Logbook, Analysis |
| **DAQ** | Boards, Board health, DAQ settings, Tuner |
| **System** | Alerts, Troubleshoot, System status, Settings, Help |

Each page has its own address (the Dashboard views as `/dashboard?tab=…`), so a
bookmark opens it directly. The sidebar folds down to icons with *Collapse* at
its foot, remembered per browser. Histograms, Waveforms and PSD can be switched
off in Settings → Appearance, and the sidebar follows. The search box (or
Ctrl-K) jumps to any page or setting by name.

## 2. Dashboard

### 2.1 Overview — taking the run

From the top:

| Block | What it tells you |
|---|---|
| **Run panel** | First line: the run (**Run N**, or **Next: run N** while stopped — click it to change the number), the run badge and the time since the start. Second line: **Save** (*off*, *binary*, and with a coincidence gate writing to a file *binary and coincidences* or *coincidences*) with what is actually written (*Writing 23 kB/s*, or *On, but nothing is being written*) and the one action, **Start run** or **Stop run**. While stopped, **Run name** and **Run type** (optional) and the experiment's run parameters; while running, the same as one line. At the foot: what else is written (beam current, stats.csv, waveforms), **Acquisition settings** and **Maintenance**. |
| **Beam control** | The current on target, live, the charge of this run (or of the completed run, named by its number) and the lifetime charge since the last reset. |
| **Boards and readings** | One card per board (*Ready*, *Running*, *Board failure*, *Disconnected*, its rate, a waveform switch locked during a run), the picoammeter, and the monitored values you chose, each with the time of its sample (*Stale* when the source stopped updating). A board that fails during a run is pinned above the others. Drag the handle beneath it to show one row more or less; the height is remembered per browser. |
| **ROI integrals** | One table: detector, ROI, window with its unit, counts, and during a run the run average, under the run the counts belong to. A detector name opens its spectrum. |
| **Recent runs** and **Logbook** | The last runs and entries, one click from their pages. |

The **run badge** says the same thing in the header, the phone run bar and the
run panel (where, until the server has answered, it reads *Checking run state*
and **Start run** waits):

| Badge | Colour | Meaning |
|---|---|---|
| *Running* | green | a production run is acquiring |
| *Stopped* | grey | no run |
| *Tuning* | amber | the Tuner's own acquisition, with data saving off ("not saved" in its tooltip); the run bar and the card say *Tuner session* instead of a run number |
| *Board failure* | red | running, and a board reported a FAIL flag this run |
| *No answer* | amber | the last run-status request got no answer: the state is unknown until it does |
| *Unknown* | grey | waiting for the first answer |

The green buttons start (**Start run**, **Start**); **Stop run** is red and
always asks first.

If the directory for that run number already exists, WebDAQ asks before using it
again rather than quietly overwriting. If the run number is not set at all, it
refuses and says so.

A run starts even when something next to it fails: if the current module or the
statistics cannot be started, the run still starts and the toast names what is
missing — *"Run 1276 is acquiring, but beam current is not being recorded"*. A
run without its current log is worth more than no run.

The **Maintenance** section at the foot of the run panel holds the things you need rarely: connect
the current module, refresh the board connections (not while running), and reset
the acquisition. **Reset total charge** clears the lifetime charge counter and is
deliberately outside that section, because it is a bookkeeping action rather than
a repair.

**Acquisition settings** opens the dialog with the file size limit, the current
device's address and **Auto-restart on board failure** with its delay.

**Beam control** plots the current on target with the charge beside it: *Run N
charge* and *Lifetime charge*. While a
run is going the plot covers the run from its start; while stopped you can pick a
30 s to 5 min window. The **Position** button moves the panel to one of four
places on the Overview.

### 2.2 Board Health — what the boards are actually doing

One card per board with the readout counters CaenDAQ keeps for the run: **data
blocks** read, **events decoded**, **bytes read** and **bytes sent to file**, each
with its rate, and then the three numbers that matter when something is wrong:

| Counter | Read it as |
|---|---|
| **FAIL blocks** | The board could not sustain the readout for that block — a full buffer or a lost link. Data from that point may be incomplete. |
| **Dropped** | Blocks the write queue refused because it was full. **This is lost data** and should always be zero. |
| **Read errors** | CAEN read errors on the link. |

The badge on each card is the quick answer: *Reading*, *No data for n s*, *FAIL
flag*, *No answer* (the last request to the server failed, so the numbers are the
last known ones) or *Not reported* (this CaenDAQ build does not publish that
counter). A dash in a counter means the same thing.

Every counter belongs to the run. They start at zero when a run starts and are
gone when it ends, which is why the tab says so plainly between runs instead of
showing zeros.

### 2.3 Channel rates — counts per second, per channel

One line at the top says whether the acquisition is fine: *All 2 channels OK ·
1.55 kHz · writing 24 kB/s*, or the problems first, the worst first: *ch 1: no
events for 40 s · ch 0: 12 % pile-up*. It is green, amber or red by the worst
channel.

Below it, one row per channel of every board: rate, pile-up (% of the events),
lost events, saturated (% of the events) and the run average. With more than one
board, each board has a header row with its total rate and how much it has
written in this run. A cell that is not normal is coloured, and the row says why
in one word:

| Word | When |
|------|------|
| **dead** | No events for 10 s while the run is going and another channel counts. |
| **falling** | The last 10 s average is below half the run average (after the first minute, for a channel above 1 Hz). |
| **lost** | Any lost events: the board's buffer filled faster than it was read. |
| **pile-up** | Pile-ups above 10 % of the events. |
| **saturated** | Saturations above 1 % of the events. |

Between runs the table shows the last run's averages, and the top line names the
run (*Run 7, completed*).

Clicking a row adds its channel to the plot (or takes it away); a row of another
board starts a new plot for that board.

The plot shows one metric for up to six channels of one board, over the whole
run: the server keeps the rates from the start (and after the run stops, until
the next one starts), so a reload or a late arrival loses nothing. A long run is
thinned by averaging neighbouring points, which keeps it light without
changing the mean. Three controls sit above it:

* **Sampling** — the sampling cadence, from 0.5 s to 60 s. This is not a display
  setting: one CaenDAQ tick samples the counters, differences them and publishes
  them, so the same number sets the refresh rate, the averaging window and the
  resolution of what reaches the metric store.
* **Show** — the whole run, the last 10 minutes or the last minute.
* **Rate** — which of the four rates is drawn. All four are recorded, so
  switching keeps the history you already have.

A run that stops leaves its trace on screen; a run that starts begins a new one.

### 2.4 Histograms, Waveforms and PSD

The histogram dashboard is covered in [Spectra and
ROIs](histograms-and-rois.md): which spectra are shown, their ROIs, zoom,
rebinning and the per-run `roi.json`. It belongs to the experiment rather than to
your browser — the layout lives on the DAQ server, so every screen in the control
room shows the same thing.

**Waveforms** and **PSD** are tabs on the same dashboard. Waveforms also carries
the board-configuration controls that decide what the board digitises into a
trace — dual trace, what trace 1 and trace 2 carry, and the digital probe. They
apply from the next run.

---

## 3. Logbook

Two logbooks live here: the run metadata WebDAQ records itself (**Runs**) and the
collaboration's ELOG (**ELOG**).

### 3.1 Runs

A table of every run, newest first. Search covers run numbers, targets, notes and
voltages; the type and flag filters narrow it; **Columns** chooses what is shown
and **Export CSV** writes out exactly the rows you have filtered to.

Two columns are editable in place: the **Flag** (good, unknown, bad) and the
**Notes**. **Actions → Edit entry…** corrects the run name, voltages and type of
a run already taken — useful when a shift realises the target was mistyped.

The run number is a link to the run's own page.

### 3.2 One run

Six tabs, reading the database and the run directory together:

* **Overview** — the notes, the timeline, the run conditions, the data products
  with their sizes, and the acquisition provenance (which WebDAQ, which CaenDAQ,
  which platform, and whether the data came from real boards or from the mock).
* **Notes** — a Markdown editor with a preview. It warns you before leaving with
  an unsaved draft.
* **Beam Current** — `current.txt` plotted, with the charge integrated over every
  sample rather than over the drawn points.
* **Stats** — one plot per monitored metric from `stats.csv`, each labelled with
  the name and unit you gave it on the Stats page.
* **Boards** — the register dump each board ran with, copied into the run
  directory at start. This is what makes the run reproducible.
* **Convert** — RUReader, offering only the options the installed converter
  advertises. See [Run data and conversion](run-data.md).
* **History** — who started and stopped the run, and who has edited its notes,
  flag and parameters since (operators and administrators). See
  [the audit trail](#71-who-did-what-the-audit-trail).

A run still in progress is marked *in progress* and its duration reads *still in
progress*; nothing on the page pretends the run is finished.

### 3.3 ELOG

Read and write the collaboration logbook without leaving run control: the entry
list with search, the reading pane with attachments, and a composer whose fields
come from the logbook's own form definition, so required attributes are required
here too.

**Write up a run** fills a new entry from the run's own record — timing, beam
current, ROIs, board configuration — and tells you if some of that was missing.
Everything stays editable before you post. See [ELOG](elog.md).

---

## 4. Stats

The Graphite values this experiment watches. Each card is one metric, with its
latest value, a sparkline, and buttons to rename it, stop reading it or remove it.
*N/A* means no reading came back; the light at the top says whether Graphite is
answering at all, so "server down" never looks like "metric with no data".

**Add metric** browses the metric tree or searches it by name, which beats typing
a path from memory. The **name and unit** you give a metric are not cosmetic:
they become the column heading in every run's `stats.csv`.

The **pin** on a card keeps that metric in a row of larger cards at the top of
the page, with as many decimals as you choose. Which metrics those are is up to
the experiment; none are pinned to begin with (see
[Monitoring](monitoring-and-alerts.md#2-the-stats-page)).

The **Graphite server** card holds the host, the port and the **metric prefix**
for this experiment. Give each campaign its own subtree — `daq.rates.12c12c`
— and no campaign ever shares a series with another. A live run picks up a change
at its next stats interval.

---

## 5. DAQ

Three tabs: **Configuration**, **Calibration** and **Hardware Info**.

### 5.1 Configuration

**Board Settings** is the whole register set of one board, grouped by function and
in the order the signal is processed. **Advanced** shows every register rather
than the tuned ones; **Binary** shows bit fields. Registers carry their CAEN
manual description, and values are shown in the units you think in — per cent for
the DC offset, nanoseconds for the time registers.

Changes saved here during a run apply from the next run; between runs they apply
at once. To change a register while the boards acquire, use the
[Tuner](#6-tuner), which knows which registers are safe to move then.

**Synchronization** is the daisy chain: which board is master, which are slaves,
what each board's TRG-OUT carries, and whether the start pulse can actually walk
the cable. Each switch is annotated *needed — on*, *needed — off* or *not needed
here* for that board's position in the chain, and anything that would stop the
chain starting is listed with a ⚠ next to the board that causes it. The page also
draws the cable order and the start sequence. [CAEN
digitizers](caen-settings.md#4-synchronising-several-boards) explains the
mechanism.

Energy calibration is no longer here: it is made where the spectrum is, from
each histogram card (the ruler button, see [Spectra, ROIs and the histogram
dashboard](histograms-and-rois.md)).

### 5.2 Hardware Info

What the boards report about themselves — model, serial number, firmware, DPP
licence, connection, and the acquisition registers as actually programmed — plus
the software versions recorded with every run. The CAEN API only answers while
the digitizers are open, so this page is populated during a run and says so when
there is none.

---

## 6. Tuner

The place to change thresholds and shaping with beam on target. The page starts
acquisition with **data saving switched off**, so nothing you do here lands in a
run directory; the amber *Tuning* badge (and *Tuner session* in the run bar)
says that the Tuner is holding the run. The Tuner has no automatic scans: you
change a setting, save it, and judge it on the trace, the rates and the fitted
peak; the *Tune this channel* checklist gives the order.

The **Online** switch decides where a change goes:

| Online | While a run is going | Effect |
|---|---|---|
| on | yes | Registers that are safe to move are written to the board as you save them. Each field is marked *live* or *next run*, so you know before you touch it. |
| on | no | Written to the board anyway — the next run applies the whole configuration regardless. |
| off | either | Saved to the board's configuration only, and applied at the next run. |

During a **production run** (started from the Dashboard), Online is never
carried over: it comes back off, and switching it on asks first (*Online for
this run*), because saved changes then reach the data of the run being taken at
once, while the run's stored register file does not show them.

The allowlist of live-writable registers comes from the server per firmware and
channel, and a write the board refuses is reported as *saved, not sent to the
board* with the reason. The configuration and the hardware therefore cannot drift
apart: the save always happens, and you are told whether the board took it.

Beneath the controls are a waveform panel (with the trace and digital-probe
selectors) and the energy spectrum of the channel you are tuning.

---

### Adaptive tuning

Open **Adaptive tuner** to optimize a selected channel of an x724 DPP-PHA
board, or run a queue of board/channel targets. The engine requires a Linux
or WSL backend. Configure the board and check an input waveform in the manual
tuner before starting an automatic scan.

Choose a photopeak and its ROI, or enable the initial one-minute automatic ROI
measurement. Select the parameters allowed to change, their bounds, maximum
measurement durations and required net peak counts. The statistical optimizer
tracks the same line across gain changes; it does not use an external AI service.
Unselected parameters remain fixed.

**Live fit** shows the measured spectrum, fitted peak, background and residuals.
The remaining tabs show parameter history, sampled waveforms, individual trial
results and sensitivity estimates. Optional FPGA shape checks acquire the real
trapezoid probe in a separate run. Low-energy continuum alone is not treated as
noise. Timing overlays remain nominal without digital Trigger and Peaking probes.

The lowest valid score is independently checked before the final settings are
applied. Stop waits for acquisition cleanup and report generation. **Freeze scan**
saves a single adaptive target without repeated queue cycles; resume checks the
saved configuration and a fresh reference before reusing its observations.
Queues and guided shape scans cannot be frozen. Session reports include
HTML/PDF plots and CSV/JSON parameter changes.

## 7. Troubleshoot

The page to open when something looks wrong, and the one to read the morning
after. It has two halves: **Recovery** at the top and **History** below.
[Troubleshooting](troubleshooting.md) is the chapter that goes with it.

**Recovery** lists five actions, each with its current state — whether that part
of the system answers right now — and a button that says what it does (for
example *Restart the server*, *Reset acquisition*). Nothing here runs by
itself. An action that would cost data while a run is in progress is refused
before you press it, with the reason on the page.

**History** is every alert and recovery, newest first, kept on the server across
restarts. Filter it by *Everything*, *Problems*, *Recoveries* or *Actions*. Each
row carries the board or value it was about, the run it belonged to, and which
destinations received it — including the badge **reached nobody**, which is the
one you want to notice. *Mark all read* clears the bell.

### 7.1 Who did what: the audit trail

The History above is what the DAQ did by itself. The second view of the page,
**Who did what** (the switch is beside the page's name), is what people asked of
it, by account: "who changed the threshold on Tuesday night?", "who stopped run
412?". Operators and administrators see it; a viewer does not, since it names
people and the addresses they connected from.

**What is recorded.** Every request that changes something: starting, stopping
and resetting a run; a run's notes, flag and parameters; the run number and data
saving; adding and removing boards and every register write; the current module;
calibrations; the histogram dashboard and its ROIs; the settings of ELOG,
monitoring, notifications and alert rules; run fields and the experiment's
description; backups; accounts and the installation's settings; stopping the
server from the page. Also every login and failed login (with the name that was
tried), the first-run setup, password changes, and the server itself starting
(with the directory) and stopping. Each entry has the time, the account and its
role, the address it came from, a sentence (*Started run 412*), the outcome, and
— under *Show details* — what was asked for.

Refusals are recorded too, marked in the list with what the server answered: a
viewer who pressed Start, a register write refused during a run, a wrong
password. "Who tried" is part of the answer. Requests from nobody logged in are
recorded up to twenty a minute per address, so that someone without an account
cannot push the real history out of the file.

**What is deliberately not.** Looking: no page view, plot or download is
recorded, nor the few requests that only read although they are not plain reads
(fitting or solving a calibration before it is saved, searching runs for an
analysis, probing for a board, testing the connection to ELOG or Grafana, a
plot's zoom and the pages' own view preferences, marking alerts as read). And
secrets: the value of anything called a password, token, secret, key or
authorization is replaced by `[removed]` before the entry is written, wherever
it sits in the request; long values are cut (a note's full text is in the run,
not here). What the DAQ does without being asked — an automatic restart, a
size-limit stop — is in the History, not here.

**Filters.** Person, kind of action, a period, any text (a register name, a run
number), and *only what was refused*. **Export** saves what the filters match as
a CSV file named after the experiment and the period. A run's own entries are
also on its page in the logbook, under **History**: who started it, who stopped
it, who has edited its notes, flag and parameters since.

**Where it is kept.** Two files, one JSON object per line:

| File | What | Who reads it |
|---|---|---|
| `conf/audit.jsonl` in the working directory | everything about the experiment | operators, administrators |
| `audit.jsonl` in the installation directory (`server/instance/`, or `WEBDAQ_HOME`) | logins, accounts, backups, installation settings | administrators (the *Installation* switch) |

The experiment's file travels with the experiment and is in its backups; the
installation's stays with the accounts it speaks of, readable only by the
account the server runs as. Both record the server starting and stopping.

**How long.** Nothing is deleted by date. A file that reaches 4 MB (some ten
thousand entries) is set aside as `audit.jsonl.1`, and five such generations
are kept, so each trail holds the most recent fifty thousand actions or so — for
a laboratory running shifts, years — in at most about 24 MB. The page reads
across all of them. There is no button that clears the audit trail.

**A shared account cannot say who.** The trail records the account, not the
person. If the shift logs in as one account, every entry says that account, and
the question "who" stops at "someone on shift". Give each person their own
under **Settings → Users** (an administrator can; it takes a minute), and keep
shared accounts for viewers.

---

## 8. Alerts

The Grafana alert rules, managed from here so you do not have to open Grafana
during a shift: pause or activate a rule, edit its threshold, and mark rules as
**auto-managed** with the ⚡ button.

An auto-managed rule is activated when a run starts and silenced when it stops,
which is the answer to a "beam current too low" rule that is right during a run
and pure noise while you are setting up. The marks are stored per browser, so set
them on the control-room screen.

This page talks to Grafana through the DAQ server; the address and token are in
Settings → Monitoring.

---

## 9. Settings

Grouped by what each section is about. Each section says under its heading
what a change there reaches: this experiment, the whole installation, your
account, or (**Appearance**) this browser only. The boards are set up under DAQ → **Boards**
(scan, add, live status) and **DAQ settings** (their registers).

| Group | Section | What it holds |
|---|---|---|
| Hardware | **Current monitors** | The beam-current instruments (TetrAMM, RBD 9103, a monitored Graphite value), each with a label, and which one the charge is integrated from. |
| Services | **Monitoring** | The Graphite server — host, web port (where the Stats page reads metrics), Carbon port (where the DAQ rates and the beam current are written) and the metric prefix of the experiment — and the Grafana address with a service-account token. **Detect** finds both on this PC and on the hosts already named there. The DAQ server makes the requests, so the addresses have to be reachable from the server machine. |
| Services | **External logbook (ELOG)** | The logbook URL, the shared account, default attributes, and whether WebDAQ may post at all. |
| Alerts | **Notifications** | Telegram and Zulip credentials, and the alert rules. See [Monitoring and alerts](monitoring-and-alerts.md). |
| Interface | **Appearance** | Theme, which dashboard views and cards are shown, and whether current acquisition is enabled at all. Browser-local. |

```{note}
`conf/telegram_settings.json`, `conf/zulip_settings.json`,
`conf/elog_settings.json` and `conf/grafana_settings.json` hold credentials in
plain text on the DAQ machine. The interface never shows them again once saved —
it masks them — but the files themselves are readable by anyone with an account
on that machine, so do not copy a working directory between sites without
emptying them.
```

---

## 10. What is refused, and when

A short list of the places WebDAQ says no, so the refusal is not a surprise:

| Action | Refused when |
|---|---|
| Start a run | No run number set; a run is already going; no boards configured. |
| Overwrite a run directory | Always asked first. |
| Change the run number, saving, the size limit, the run name, type or voltages | While a run is in progress. |
| Refresh the board connections | While a run is in progress. |
| Reset the boards, reset the acquisition | While a run is in progress (from Troubleshoot). |
| Scan for boards | While a run is in progress. |
| Switch the current module | While the current module is acquiring. |
| Restart the statistics | With no run active, or when the run saves no data, or when the existing `stats.csv` cannot be moved aside. |
| Write a register to a live board | When it is not on the firmware's safe list — it is saved to the configuration and applied at the next run instead. |
