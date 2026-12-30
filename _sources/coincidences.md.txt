# Online coincidences

The Coincidences page (sidebar → Data → Coincidences) builds spectra of
channels gated by other channels, live, while the run is going, and can write
the coincidences to a file of their own. A gate set up wrong costs nothing as
long as the raw data are saved: fix it and the gate starts over.

**Keeping only the front/back pairs of a Si detector, step by step:**

1. Calibrate the strips (Histograms page) if the match is to be in keV.
2. Coincidences → **New gate** → **Front/back pairs**. Pick the front strips
   with **Channels** and the back strips with **Partners**; set the window and
   the energy match (± keV).
3. Switch **Write to file** on and **Save gate settings**.
4. On the Overview, set **Save** (beside **Start run**) to *coincidences*
   and start the run. The Coincidences page shows the gate filling and the
   file growing.
5. After the stop: Logbook → the run → **Convert** gives `run<N>.root`, which
   the Analysis page reads like any run.

To try the gate first, save *binary and coincidences* for a run and
compare.

---

## 1. Four kinds of gate

**New gate** offers four starting points. Each fills in a gate; pick its
channels and save.

| Kind | What it gives | Example |
|---|---|---|
| Gated spectrum | The spectrum of some channels when others fire | HPGe in coincidence with a scintillator |
| Veto | The spectrum of some channels when others do not fire | HPGe with an anti-Compton shield |
| Sum of detectors | Hits close in time, their energies added | The segments of a clover, or the strips of a detector, as one detector |
| Front/back pairs | Two sides firing with matching energies | A double-sided Si strip detector, without the noise of one side alone |

They are the same gate with different settings: everything below applies to
all of them.

## 2. A gate is a sentence

Each gate reads as one sentence, filled in on its card:

> Spectrum of **[channels]** **[in coincidence with | with a veto from]**
> **[partner channels]** within ± **[window]** ns *(at least **n** of them)*

- **In coincidence with** keeps a hit of the channels when at least one partner
  (or *n* different partners, when there are several) fires within the window
  around it, before or after.
- **With a veto from** keeps a hit when *no* partner fires within the window.
  The vetoed spectrum and the coincidence spectrum of the same gate add up to
  the singles spectrum.
- A sum of detectors reads **Sum of [detectors] within ± [window] ns**: every
  hit of the detectors is kept, with whatever other hits of them fall in the
  window, and summed once per event (section 5).

Click **Channels**, **Partners** or **Detectors** to pick them from a grid of
every board's channels. Then **Save**: the gate is built from the next hit on
(or from the next run).

Optional:

- **Energy–energy matrix**: the energy of the gated channel against the energy
  of its partner, for coincidence gates.
- **Δt plot range**: how far either side the Δt spectrum reaches (below).
- **Sum spectrum**: the energy of a hit and of its partners added, in keV
  (section 5).
- **Write to file**: the gate's coincidences go to the coincidence file
  (section 6).

## 3. Energy conditions

**Energy condition** adds a line to the sentence. Each can be removed with its
×; a bound left empty is open.

| Condition | Applies to |
|---|---|
| Energy of the channel from … to … (keV or ADC) | The gated hit itself. *Each hit* in a sum of detectors. |
| Energy of a partner from … to … (keV or ADC) | Each partner: one outside it does not count, so it neither makes a coincidence nor vetoes. |
| Partner energy close to the channel's, ± … keV | Each partner: it counts only when its energy is within that much of the gated hit's. This is the front/back match of a Si strip detector, where both sides see the same particle. |
| Sum of the energies from … to … keV | The hit plus the partners that count (all of them, or the nearest of each channel, as the sum spectrum is set). |

A veto takes the first two only. Conditions in keV need an energy calibration
of the channels involved (from their cards on the Histograms page); until they
have one, the gate says so and lets nothing through. In ADC no calibration is
needed. A calibration changed during the run starts the gate over, since what
it holds was selected on the old one.

All the gate's outputs see the conditions, except the Δt spectrum, which keeps
every pair inside the energy windows so that it still shows where to put the
time window.

## 4. What a gate shows

- **Counts and rates**: how many hits of the channels passed, the fraction of
  all their hits, and the rate over the last few seconds against the singles
  rate.
- **The gated (or vetoed) spectrum** of each channel of the gate (not for a sum
  of detectors, read off its sum spectrum), with the same
  energy calibration and rebinning as on the Histograms page.
- **The Δt spectrum**, t(partner) − t(channel), for all partners together or one
  by one. Real coincidences make a peak; the flat floor under it is chance. Set
  the window so it covers the peak, and not much more.
- **The matrix**, if switched on.
- **The sum spectrum**, if switched on, with the number of sums and how many
  fell above its range.

## 5. Sum spectrum

For a coincidence gate, **Sum spectrum** adds up, for every hit of the gate's
channels that passes the gate, its calibrated energy and that of its partners
within the window, and fills one spectrum per gate with the total (keV). A
cascade whose gammas land in different detectors shows up as a peak at the
energy of the level it started from.

- **Partners: all in the window** adds every partner hit within ± window, on
  any partner channel. **Nearest of each channel** adds only the hit of each
  partner channel nearest in time, which keeps a second, unrelated hit on the
  same detector out of the sum.
- The fold is the gate's own condition: a hit is summed when at least *n*
  partner channels fired (*at least n of them*), the same hits that go into
  the gated spectrum.
- **Each event is summed once.** When the channels and the partners are
  different detectors, the sum is built from each gated hit to its partners.
  When a detector is on both sides (channels A, B in coincidence with A, B),
  the event A+B would otherwise be summed twice, once from A and once from B.
  It is summed only from its earliest hit, the *anchor*: a hit is skipped when
  an earlier hit within the window, on a channel that is both gated and a
  partner, would have summed it. Hits at exactly the same time are ordered the
  same way every time. In a long chain of hits each closer than the window to
  the next, the later ones are skipped too; at the rates where that happens
  the sum is dominated by chance anyway.
- **Every channel of the gate needs an energy calibration**, on both sides,
  since energies from different detectors can only be added in keV. Until they
  have one, the gate's card says which channels lack it and the sum stays
  empty; the rest of the gate works. Calibrate them from their cards on the
  Histograms page. The calibrations are read when the gate starts and checked
  every second: a new calibration of one of the gate's channels during the run
  empties the sum spectrum and starts it again (the card says when), because
  its bins would otherwise mix two energy scales.
- **Range and bin width** (default 0 – 16384 keV in 1 keV bins). Sums above the
  range are counted as **Above … keV** on the card, never dropped silently;
  sums below 0 keV (a negative calibration offset) are counted too.

**Chance coincidences under the sum peak.** A partner hit that fired by chance
within the window adds its energy to the sum like a real one and moves the
event out of its peak, or a chance pair makes a sum where there is no real
event. Judge how many there are from the Δt plot: the flat floor is chance,
so the floor level per ns × 2 × window, compared with the counts in the
peak, is the fraction of summed events that are chance. Narrow the window to
the Δt peak (after **Align in time**) to keep it small; *nearest* helps when
one detector fires often.

## 6. The coincidence file

A gate with **Write to file** on puts its coincidences in
`run_<N>_coinc.wdqc`, in the run's directory, when the run is saved.

- **An event** is the hits of every accepted coincidence: the gated hit and
  the partners that counted. Coincidences that overlap in time, of one gate or
  of several, are one event, and each hit is written once. Two front strips
  sharing one back strip are one event of three hits.
- **Each hit** keeps what the board recorded: time stamp (ps), energy (ADC; the
  long charge for PSD), PSD short charge, board, channel, pile-up and
  saturation flags, plus its energy in keV and a bit for each gate it passed.

The format follows the one of driver boards: the text line `WDQC1`, one line of
JSON, then 32-byte little-endian records until the end.

```
offset  type     field
0       uint64   event         the same for every hit of one event
8       int64    time_ps       as recorded (the header's offsets_ns not applied)
16      float32  energy_kev    NaN when the channel has no calibration
20      uint16   energy        ADC channel
22      uint16   energy_short  PSD short charge, 0 otherwise
24      uint16   gates         bit i: the hit passed the header's gate with "bit": i
26      uint8    board         index into the header's "boards"
27      uint8    channel
28      uint8    flags         bit 0 pile-up, bit 1 saturated, bit 2 lost triggers
29      3 bytes  zero
```

The header names the boards, the gates as they were set, the time offsets and
the calibrations. A change of gates, offsets or calibrations during the run
starts a new part (`run_<N>_coinc_0001.wdqc`, …) whose header describes it; so
does the size limit. Reading it needs numpy only:

```python
import json, numpy as np

dtype = [('event', '<u8'), ('time_ps', '<i8'), ('energy_kev', '<f4'),
         ('energy', '<u2'), ('energy_short', '<u2'), ('gates', '<u2'),
         ('board', 'u1'), ('channel', 'u1'), ('flags', 'u1'), ('reserved', 'u1', 3)]
with open('run_42_coinc.wdqc', 'rb') as f:
    assert f.readline().strip() == b'WDQC1'
    header = json.loads(f.readline())
    hits = np.fromfile(f, dtype=dtype)

starts = np.flatnonzero(np.diff(hits['event'].astype(np.int64))) + 1
for event in np.split(hits, starts):
    ...
```

`coincidences_summary.json`, written at the stop, gives the number of events
and hits and the hits that could not reach the gates. A file without it was
not closed (the server stopped): its last event may miss hits. When
coincidences chain without end (a window too wide for the rate), an event is
written once it holds a million hits, and counted as `events_cut`.

## 7. What a saved run keeps

**Save**, beside **Start run** on the Overview, decides what a run keeps:

- **off**: the run is not saved (to look at spectra, or tune).
- **binary**: the raw data files (`.caendat`, SIS3316 `.h5`), as always.
- **binary and coincidences**: both. The coincidence file is a filtered
  copy; anything it misses is still in the raw data.
- **coincidences**: no raw data files for the CAEN and SIS3316 boards.
  Choose this when the raw data are mostly noise, such as Si strips where only
  front/back pairs matter. Boards in no written gate then keep only their
  spectra.

The last two appear once a gate that is on has **Write to file**; the gates
with it on are the ones in the file. The top of the Coincidences page says
what is set, with a link to change it.

With the coincidence file only, the file is the run's record, so no hit may be
lost on the way to it: when the computer falls behind, the readout of the
boards waits rather than dropping a hit, and the boards' own memory fills (it
shows as dead time). Hits that still miss the gates are counted, shown in red
on the page as *hits lost*, and listed in `coincidences_summary.json`: hits
that arrived later than **Wait for slower channels** (raise it), and hits given
up when the readout had waited 30 s for a server that no longer took them. It
needs CaenDAQ 1.4 and the matching SisDAQ.

A run that cannot keep only the coincidence file does not start: no gate that
writes can run, its keV conditions lack an energy calibration, or the drivers
are too old. The run panel says why before **Start run**; fix it, or set
**Save** to *binary*.

Convert (Logbook) turns the coincidence file of such a run into `run<N>.root`
for the Analysis page, with RUReader as any run ([Run data](run-data.md),
section 3).

**Save** is chosen between runs; **Write to file** of each gate can be changed
during one.

## 8. Aligning channels in time

Cables, detectors and shaping put each channel's signal at its own delay, so
the Δt peak of a real coincidence is rarely at 0. Once a gate has collected a
peak, **Align in time** shifts each partner's time offset so its peak sits at
0 against the gate's first channel. The gate then starts over with the new
offsets, and a narrow window is enough.

The offsets are listed, and can be edited, under **Timing settings**. They are
per channel and shared by every gate.

## 9. Only channels on one clock

Two hits can only be compared if they were timed by the same clock. That is
the case for the channels of one board, and for the CAEN boards of a
synchronised chain (see the CAEN settings) that also share one clock: every
board but the first takes its clock from CLK-IN (Acquisition Control 0x8100,
bit 6). Boards started together but each on its own oscillator are not on one
clock. Boards that run on their own
clocks — two independent CAEN boards, or a CAEN board and an SIS3316 — drift
apart by microseconds within seconds, so no gate can mix them. The channel
picker greys out the boards that do not share a clock with what is already
picked, and a saved gate that mixes them says so on its card.

## 10. Time between hits

At the bottom of the page, pick any channel to see the time between its
consecutive hits, on a log time axis from 1 ns to 10 s. A random source gives
one smooth bump at 1/rate. Look for:

- a cut on the left of the bump: the dead time;
- a spike at short times: double triggering, or ringing;
- sharp lines: a pulser, or periodic noise.

## 11. How it works, and what it costs

The boards involved in a gate export their hits (16 bytes each; boards not in
any gate export nothing). Every quarter of a second the server collects them,
sorts them in time per clock and evaluates the gates.

A board does not deliver its hits in time order: a channel's events wait in the
board until its buffer is read out, and a quiet channel waits longer. So a hit
is only evaluated once every active board of its clock has delivered data at
least **Wait for slower channels** later (Timing settings, default 2 s of data
time). A hit arriving after its time has already been evaluated is counted as
**late** in the page header and left out of the gates and the coincidence file (it is still in the
singles spectra and the raw data). If late hits appear, raise that latency; it
costs only display delay and a little memory.

Memory stays bounded: the pending hits are shown in the header in MB, and are
capped (about 100 MB per clock) whatever the rate. Each gate's outputs are
fixed-size arrays, made when the gate starts and never grown: 4 bytes per bin
of each gated channel's spectrum (128 kB for a 32768-bin channel), 4 kB per
Δt spectrum (one per channel–partner pair), 1 MB for the energy–energy matrix
when it is on (512 × 512), and for the sum spectrum 4 bytes per bin, 64 kB at
the default 16384 bins and at most 256 kB (65536 bins). With the most of
everything (16 gates of 32 + 32 channels) that is about 200 MB; a
usual setup of a few gates over a few channels stays within a few MB. Hits the online decoder had to
skip because it was behind are shown as **not seen**: the coincidence rates miss
them, the raw data do not. With the coincidence file only, the decoder is never
allowed to skip (section 7).

**Rates.** The gates run on one processor core. Measured with 32 Si strips
(16 front, 16 back), one front/back gate with an energy match writing the file:
1 MHz of hits uses 60 % of a core and about 300 MB, and the limit is near
1.6 MHz. Above it, with the coincidence file only, the boards' readout waits
(dead time, no hit lost); with the raw data, the gates count late hits. More
gates, and wide windows, cost more.

The configuration is stored in `conf/coincidences.json` in the working
directory, like the other dashboards, so it is the same for everyone and
survives a restart.
