# CAEN digitizers: settings, filters and synchronisation

This chapter covers what the digitizer does with a detector pulse, which
register controls which part of that, how to set them from WebDAQ, and how to
make several boards share one time origin.

Everything here is per board. A board is identified by the **board ID** you gave
it when adding it; that ID names its configuration file (`conf/<model>_<id>.json`),
labels its data inside the run file, and decides which board is the master of a
synchronised chain.

The registers differ between digitizer families, and for the x724 between
firmware generations. The CAEN register manuals this chapter follows:

| Boards | DPP | Manual |
|--------|-----|--------|
| x725, x730 | PHA | UM5678 rev. 5 |
| x725, x730 | PSD | UM4380 rev. 7 |
| x724, x781, x782 (AMC firmware 128.64 and later) | PHA | UM6769 rev. 4 |
| x724, x781 (AMC firmware 128.x, x < 64: "legacy") | PHA | UM5407 rev. 3 |
| x720 (and DT5790) | PSD | UM4855 rev. 1 |

Keep the PDFs in `doc/caen-manuals/`; they are not in the repository.
Register addresses below are the x725/x730 ones unless a family is named.

---

## 1. Adding a board

Settings → Boards.

**Scan first.** Press *Scan for boards*. The server probes the links the way
CoMPASS does — it opens each candidate, asks the board what it is, and closes it
again — then lists what answered: model, serial number, channel count, ADC bits
and firmware. When the firmware is known, *Add this board* adds the result in one
step with the suggested ID. To check or change the ID or the DPP firmware first,
press *Use these settings*: the add form is filled in for you, then press
*Add board*.

What the scan covers, from *Options*:

| Link | What is probed |
|------|----------------|
| USB | Link 0…N, node 0. Desktop boards (DT5720, DT5724, DT5781). |
| Optical (CONET) | Link 0…3 × node 0…7. Follows a daisy chain of boards on one A2818/A3818. |
| A4818 | The adapter's PID, taken from the USB bus; type it in if it is not detected. |
| VME | A range of base addresses through a V1718/V2718 bridge. Off by default. |

The VME range is limited to 1024 addresses. A board's base address comes from
two rotary switches that set bits 31…16, so only multiples of `0x10000` can hold
a board — scanning `0x32000000`–`0x32FF0000` in steps of `0x10000` is 256 probes
and takes seconds. Keep the range near the addresses you actually use: a probe
reads the configuration ROM at every address it tries.

Two things the scan will not do: it refuses to run while a run is in progress
(during a run the boards belong to the acquisition), and it reports a board that
is already added rather than probing it again.

**Adding by hand** works too — fill in ID, VME address (`0` for USB/desktop),
link type, link number and DPP firmware. Get one field wrong and the board will
not open; the scan exists so you do not have to guess.

When a board is added, WebDAQ reads every acquisition register out of it and
writes them to `conf/<model>_<id>.json`. That file is the source of truth from
then on: the dashboard displays it, the tuner edits it, and the acquisition
replays it into the board at the start of every run.

---

## 2. The signal chain

A pulse from your preamplifier goes through these stages inside the board:

```
detector → preamp → [ analogue input: DC offset, dynamic range, polarity ]
                  → ADC
                  → [ trigger filter: RC-CR2 (PHA) or CFD/leading edge (PSD) ]
                  → [ energy filter: trapezoid (PHA) or gated charge integration (PSD) ]
                  → histogram + optional waveform
```

You set up the stages in that order. Getting the analogue input wrong makes
every later stage impossible to tune.

### 2.1 Analogue input

| Setting | Register | What it does |
|---------|----------|--------------|
| Input polarity | `0x1n80` bit 16 ("Invert Input") | Set it when the preamp delivers **negative** pulses. Get this wrong and nothing triggers. |
| DC offset | `0x1n98` | Moves the baseline inside the ADC range. The Tuner shows the 16-bit DAC value in % (value / 65535). |
| Input dynamic range | `0x1n28` | `0` = 2 Vpp, `1` = 0.5 Vpp, x725/x730 only. The smaller range gives finer ADC steps for small pulses. The x724 and x720 have a fixed range. |

Set the DC offset from the *direction* of the pulses: positive pulses need the
baseline near the bottom of the range (10–20 %), negative pulses near the top
(80–90 %). Watch the waveform in the Tuner while you change it: the trace must
sit inside the window with the full pulse amplitude visible and no clipping at
either rail. (The register manuals say a higher DAC value moves the baseline
down, UM5678 p.31; this is to be checked on a board. Trust the trace.)

### 2.2 Trigger

The trigger decides *when* an event exists. It runs on a filtered copy of the
input, not the raw samples, so its threshold is in counts of the filtered
signal, not millivolts.

**DPP-PHA** uses an RC-CR² filter:

| Setting | Register | What it does |
|---------|----------|--------------|
| Trigger Threshold | `0x1n6C` | Level the filtered signal must cross. |
| Input Rise Time | `0x1n58` | Rise time of your preamp signal; the trigger filter is matched to it. |
| RC-CR2 Smoothing Factor | `0x1n54` | Number of samples averaged in the trigger filter. More smoothing = less noise, slower response. |
| Trigger Hold-Off Width | `0x1n74` | Dead time after a trigger before the next one is accepted. Use it to stop one pulse triggering several times. 80 ns steps on the legacy x724. |
| Rise Time Validation Window | `0x1n70` | Rejects triggers whose rise time does not match a real pulse. x725/x730 and the legacy x724 only. |
| Baseline Hold-Off | `0x1n7C` | Time after a pulse before the baseline is averaged again. x724/x781/x782 only. |

**DPP-PSD** triggers on a leading edge or a CFD:

| Setting | Register | What it does |
|---------|----------|--------------|
| Trigger Threshold | `0x1n60` | Level above baseline that starts an event (x720: 0.49 mV per LSB). |
| CFD Settings | `0x1n3C` | Delay (samples), fraction and interpolation points of the constant-fraction discriminator, when CFD timing is enabled in `0x1n80`. x725/x730 only: the x720 triggers on a leading edge. |
| Trigger Hold-Off Width | `0x1n74` | Same meaning as for PHA. On the x720 it is board-wide, `0x8074`, in 8 ns steps. |

**How to set a threshold.** Put the board in a quiet state (beam off, source
off if you can), open the Tuner on the channel, and lower the threshold until
the trigger rate climbs steeply — that is the noise floor. Then set the
threshold roughly 20–30 % above it. Check the rate again with the source on: it
should follow the source, not the noise.

### 2.3 Energy: the trapezoidal filter (DPP-PHA)

A preamplifier pulse is a fast step followed by a slow exponential decay. The
trapezoidal filter turns that step into a trapezoid whose height is proportional
to the deposited energy, and averages away noise while doing it.

```
preamp     ___/‾‾‾‾‾-.__          trapezoid      ___/‾‾‾‾‾\___
signal    /            ‾‾‾--.__                 /  k   m   \
                                               rise  flat  fall
```

| Setting | Register | What it does | How to choose it |
|---------|----------|--------------|------------------|
| Trapezoid Rise Time | `0x1n5C` | Length of the rising edge — this is the noise-averaging time. | Longer = better resolution, worse pile-up at high rate. HPGe: 3–6 µs. Silicon/scintillator at rate: 0.5–2 µs. |
| Trapezoid Flat Top | `0x1n60` | Length of the flat part. | Must be longer than the spread in charge collection time, otherwise large events lose amplitude (ballistic deficit). HPGe: ~1 µs. Fast detectors: 100–300 ns. |
| Peaking Time | `0x1n64` | Where inside the flat top the height is sampled. | ~80 % of the flat top. It must be shorter than the flat top. |
| Decay Time | `0x1n68` | Compensates the preamp decay (pole-zero cancellation). | **Set it to your preamplifier's decay constant.** Too short and the flat top droops downwards; too long and it slopes up. Tune it by watching the trapezoid trace until the top is flat. |
| Peak Hold-Off | `0x1n78` | Pile-up rejection window around the peak. | Roughly rise + flat top. Counts 80 ns steps on the x724/x781/x782. |
| Trapezoid Rescaling | `0x1n80` bits 5:0 | Divides the trapezoid by 2^SHF before the 15-bit energy is taken. | Together with Fine Gain it sets the energy scale; work both out with the calculator (below). |
| Fine Gain | `0x1nC4` | Digital gain on the trapezoid height, FG / 65536. | Use it to move the spectrum into the histogram range without touching the analogue chain. |

Rise time plus flat top may not exceed 16 µs on the x725, 8 µs on the x730,
40 µs on the x724/x781/x782 and 15 µs on the legacy x724; the Tuner warns past
it.

The order that works: polarity and DC offset → decay time (flat top actually
flat) → rise time and flat top (resolution) → peaking time → rescaling and
fine gain (spectrum in range, see below) → threshold and hold-off (rate right).

**Resolution against rate.** The rise time is the trade. Doubling it improves
the signal-to-noise of the energy measurement but doubles the time the filter is
busy, so pile-up starts at half the rate. Set it as long as your rate allows,
not as long as possible.

#### The energy scale: Trapezoid Rescaling and Fine Gain

The trapezoid's height grows with the rise time *and* the decay time, so the
same pulse gives a very different number depending on the shaping, and the
energy word is only 15 bits (0–32767). Measured on the V1725S (14-bit,
250 MS/s) with a pulser of known height:

```
E ≈ C · A · k · M · (FG / 65536) / 2^SHF        C ≈ 0.153
```

- `A` is the pulse height in ADC LSB (above the baseline);
- `k` and `M` are the rise time and the decay time **in ADC samples**: one
  register unit is 4 samples on the V1725 (16 ns) and the V1730 (8 ns), so
  rise 200 and decay 5000 are k = 800, M = 20000; on the x724/x781/x782 one
  unit is one 10 ns sample;
- `FG` is the Fine Gain register and `SHF` the Trapezoid Rescaling.

The dependence on FG and SHF is exact (doubling FG or lowering SHF by one
doubles every energy); the `k · M` part and `C` are good to about 10 % when the
decay time matches the preamplifier and the flat top covers the signal's rise.
With decimation on (`0x1n80` bits 9:8), the energy filter runs on averages of
2, 4 or 8 samples and a register unit is still 4 of them: the same rise, flat
top and decay values last 2, 4 or 8 times longer, `k` and `M` do not change,
and the decimation gain (bits 11:10) multiplies the result. That part has not
been checked on a board. The current x724 firmware has no decimation. The constant
was measured on a V1725S only: check it on other models. The calculator's own
proposals were checked on that board with the pulser, fine gain 0x8000–0xFFFF
included: rescaling 21 / FG 0x8000 gave 1126.0 (predicted 1124.5), 20 / 0xA4EF
gave 2902.6 (2898) and 17 / 0xAED5 gave 24619 (24575), so nothing saturates
inside the board at high fine gain.

The trap everybody falls into: SHF = 0 with FG = 0xFFFF and rise 200 / decay
5000 gives E ≈ 5 × 10⁹ for a 1932 LSB pulse. That overflows the 15-bit word,
and the board then reports energy 0 for every event — the histogram card warns
"…have energy 0 — check Trapezoid Rescaling…". The same pulse with SHF = 18,
FG = 0x1000 lands at 1124.

**The calculator.** In *DAQ settings → Channel settings*, a DPP-PHA channel
has a *Calculate…* button next to Trapezoid rescaling (and one by the energy
filter heading in Advanced mode); the energy warning on a histogram card links
to it with *Fix it*. It works two ways:

- *From the shaping times*: takes the channel's rise time, decay time and
  decimation, the largest pulse you expect (in ADC LSB or mV; the mV
  conversion uses the input dynamic range) and where on the scale it should
  land (75 % by default, leaving room for the 10 % model error). It proposes
  SHF and FG, and says what the current settings give for that pulse ("far
  beyond 32767: every energy comes out 0", "1 % of the scale: squeezed at the
  bottom").
- *From a measured peak* (exact, preferred once a run shows a line): where a
  known line sits now (typed, or picked with *Find peaks in the live
  spectrum*) and where you want it. Since the energy is linear in FG and
  2^-SHF, the new values are exact; if the rise or decay time on the page also
  differs from the one the peak was measured with, the `k · M` ratio is
  applied and the result is marked approximate.

FG is always chosen in 0x8000–0xFFFF (half to all of its range) and SHF as
the matching power of two, for the finest steps. *Apply to this channel* or
*Apply to all channels* saves both registers to `conf/<board>.json`, like the
rest of the page, for the next run. The peaks move: re-check the energy
calibration of the channel afterwards. DPP-PSD has no trapezoid, so no
calculator.

### 2.4 Energy: charge integration (DPP-PSD)

DPP-PSD integrates the pulse over two windows and reports both charges. The
ratio separates particle types in a scintillator, since a slow component that
differs between particles shows up in the long gate but not the short one.

| Setting | Register | What it does |
|---------|----------|--------------|
| Short Gate | `0x1n54` | Integration window over the fast part of the pulse, in ADC samples. |
| Long Gate | `0x1n58` | Integration window over the whole pulse, in ADC samples. |
| Gate Offset | `0x1n5C` | How far **before** the trigger the gates open, in ADC samples — enough to include the leading edge and a bit of baseline. |
| Threshold for the PSD cut | `0x1n78` | The PSD value × 1024 (0.12 → 122). It cuts only with `0x1n80` bit 27 (cut gammas, below) or bit 28 (cut neutrons, above) on. |
| Fixed Baseline | `0x1n64` | Used when the baseline mean in `0x1n80` is "Fixed". |
| Charge Zero Suppression | `0x1n44` | Drops events below a charge threshold, only with `0x1n80` bit 25 on. x725/x730 only. |
| PUR-GAP Threshold | `0x1n7C` | Pile-up rejection sensitivity. |
| Charge Sensitivity | `0x1n80` bits 2:0 | fC per energy channel: 5 fC … 5.12 pC at 2 Vpp, four times finer at 0.5 Vpp. x720: bits 1:0, 40 fC … 2.56 pC. |

`PSD = (Q_long − Q_short) / Q_long`. Set the short gate to cover the fast
component only, and the long gate to cover the full tail. Check on the waveform
that the gates sit where you think they do — the gate offset is the setting that
is most often wrong.

### 2.5 Time units

Most DPP time registers count in the board's DPP clock; the DPP-PSD gates and
the CFD delay count single ADC samples:

| Model | ADC | DPP time step | PSD gates, CFD delay |
|-------|-----|---------------|----------------------|
| x730 (V1730, DT5730) | 500 MS/s | 8 ns | 2 ns |
| x725 (V1725, DT5725) | 250 MS/s | 16 ns | 4 ns |
| x724, x781, x782 | 100 MS/s | 10 ns; peak hold-off 80 ns (legacy firmware: trigger hold-off 80 ns too) | — |
| x720 (V1720, DT5720, DT5790) | 250 MS/s | 8 ns (hold-off, shaped trigger, latency) | 4 ns |

With decimation, the trapezoid rise, flat top and decay count 2, 4 or 8 times
longer. The Tuner converts for you: it shows time settings in ns and writes back
the register value. Trapezoid Rise Time = 3 µs on a V1730 means 375 in the
register.

### 2.6 Waveforms

Waveforms are for tuning, not for physics data — they multiply the data volume.
Enable them per board on the dashboard card, use them to check polarity, offset,
gates and the trapezoid shape, then switch them off before a production run.

| Setting | Register | What it does |
|---------|----------|--------------|
| Record Length | `0x1n20` | Length of the saved trace, in units of 8 samples (x725/x730). Board-wide `0x8020` on the x724/x781/x782 (units of 2 samples) and the x720 (units of 8). |
| Pre Trigger | `0x1n38` | How much of the trace is *before* the trigger, in units of 4 samples (x725/x730), single samples on the x724 (2 on the legacy firmware), board-wide `0x8038` in samples on the x720, where it must exceed the gate offset by 32 ns. Leave enough to see the baseline. |
| Dual trace, trace 1/2, digital probe | `0x8000` | Which internal signals the trace shows — input, RC-CR², trapezoid, baseline, threshold, peaking, pile-up, trigger hold-off. Applies from the next run. |

The Tuner's trace selectors are the fastest way to see what a filter is doing:
draw the trapezoid over the input and the shape of the decay-time error is
obvious.

---

## 3. Two worked examples

### HPGe detector, DPP-PHA, low rate, best resolution

| Setting | Value | Why |
|---------|-------|-----|
| Input polarity | as the preamp | Ge preamps are usually positive; check the trace. |
| DC offset | 15 % | Positive pulses, baseline near the bottom. |
| Input dynamic range | 2 Vpp | Full range for the whole energy span. |
| Decay Time | preamp τ, typically 45–50 µs | Flat top actually flat. |
| Trapezoid Rise Time | 6 µs | Rate is low; take the resolution. |
| Trapezoid Flat Top | 1 µs | Covers the charge collection spread in a large crystal. |
| Peaking Time | 800 ns | 80 % of the flat top. |
| Trigger Threshold | just above noise | Set it as described above. |
| Trigger Hold-Off | ~10 µs | Longer than rise + flat top, so one pulse triggers once. |
| Record Length / Pre Trigger | 1 µs of trace, 30 % before the trigger, while tuning | Then switch waveforms off. |

### Plastic or liquid scintillator, DPP-PSD, high rate

| Setting | Value | Why |
|---------|-------|-----|
| Input polarity | inverted | PMT pulses are negative. |
| DC offset | 85 % | Negative pulses, baseline near the top. |
| Input dynamic range | 0.5 Vpp | Small pulses, finer steps. |
| Gate Offset | 30–50 ns before the trigger | Include the leading edge and some baseline. |
| Short Gate | 30–60 ns | Fast component only. |
| Long Gate | 300–500 ns | Full tail. |
| Trigger Hold-Off | 200–500 ns | Short, to keep the rate capability. |
| Threshold for the PSD cut | only to cut a particle type | The PSD value × 1024; switch on the gamma or neutron cut with it. |

Both tables are starting points. Take a spectrum, look at it, change one setting
at a time.

---

## 4. Synchronising several boards

There is no "sync" switch in WebDAQ. Whether a board joins the chain is decided
by that board's own **Acquisition Control** register (`0x8100`), bits [1:0],
which you edit in the CAEN dashboard:

| Value | Start mode | Meaning |
|-------|------------|---------|
| 0 | SW controlled | The board starts on the software command. It is **not** in the chain. |
| 1 | S-IN / GPI | Armed; runs while the S-IN (VME) or GPI (desktop) input is asserted. |
| 2 | First trigger | Armed; starts on the first rising edge on TRG-IN. |
| 3 | LVDS | Armed; driven by the LVDS RUN signal (VME only). |

A board in any mode other than 0 is **armed** instead of started, and then waits.

### How a run starts a chain

1. Every board is opened and configured from its JSON file.
2. Boards with start mode ≠ 0 are armed. Their readout threads are already
   running, so nothing is missed when the start arrives.
3. The **master** — the board whose register ID is 0, otherwise the first
   synchronised board — fires a software trigger.
4. That pulse leaves the master on TRG-OUT, enters the next board's TRG-IN,
   which starts it and passes the pulse on, and so on down the chain.

All boards therefore share one time origin, and timestamps can be compared
across boards.

### Cabling

```
   board 0 (master)        board 1              board 2
   start mode = 2          start mode = 2       start mode = 2
   TRG-OUT ───────────────> TRG-IN
                           TRG-OUT ───────────> TRG-IN
```

Use equal-length cables where the propagation delay matters, and remember the
chain adds a small fixed delay per hop. `Run/Start/Stop Delay` (`0x8170`) exists
to compensate it: give the earlier boards a delay so every board starts at the
same instant.

Leave a board in SW controlled mode to keep it out of the chain. It will start
on its own and its timestamps will not be comparable with the rest — which is
fine for a monitor detector, and wrong for coincidences.

The dashboard reads the registers back from each board and does the checking for
you. It shows the role of every board, the order the cable has to run in, the
start sequence, and — per board — whether each required switch is actually set:
*needed — on*, *needed — off* or *not needed here*.

What each position requires is not the same, which is where the time goes when a
chain does not start:

| Board | Needs |
|---|---|
| The master | **On first trigger** mode, and its software trigger routed to TRG-OUT (0x8110 bit 31) when any board follows it. It does **not** need TRG-IN → TRG-OUT: no trigger arrives on its TRG-IN, it makes its own. |
| A board in the middle | TRG-IN → TRG-OUT (0x8110 bit 30), so the pulse walks on, and TRG-OUT carrying the trigger rather than a probe (0x811C[17:16] = 0). |
| The last board | Nothing on its TRG-OUT. The chain ends there. |

Anything missing is listed with a ⚠ against the board that causes it, in words
rather than register numbers — *"the software trigger is not routed to TRG-OUT, so
the boards after this one will never start"*.

The master itself is identified from the board register ids the hardware reports,
which is how CaenDAQ picks it. Those are only readable while the boards are open,
so between runs the panel says the master is assumed from the configuration.

---

## 5. Tuning while the beam is on

Settings changed in the Tuner normally go into the JSON file and reach the board
at the next run start. That is safe, and slow: to see the effect of a threshold
you would stop, edit, start.

Switch **Online** on in the Tuner and each change is *also* written straight to
the board. With a run in progress, the spectrum and the trace react immediately.

Not every register may be changed on a live board. WebDAQ keeps a list of the
ones that may:

* **Written live** — thresholds, gates, shaping and trapezoid times, decay time,
  DC offset, fine gain, hold-offs, veto width. Anything that changes how a
  channel processes a pulse.
* **Saved for the next run** — record length, pre-trigger, the aggregate
  organisation, the channel enable mask, acquisition control, board
  configuration (with the trace and probe selection), board ID. These describe
  the *shape* of the readout: changing one underneath a running acquisition
  produces buffers the decoder cannot read.

Each field in the Tuner is marked **live** or **next run** while Online is on, so
you know before you type.

During a **production run** Online asks first: switching it on shows *Online
during a production run?*, and only *Online for this run* turns it on (for that
run only). Saved changes then reach the run's data at once, but not the register
file stored with the run at its start. Online left on in the browser is not
carried into a production run: it comes back off. A Tuner run (data saving off)
needs no confirmation. Everything is saved to the JSON either way — the
configuration and the board never drift apart.

A register that is not on the list is refused by default. That is deliberate: a
new register added to the dump later cannot silently become live-writable.

**Requirements.** Online writes during a run go through `caendaq`, which needs
the register API — rebuild it (`pip install server/native/caendaq`) if the tuner
reports that the installed module has none.

---

## 6. Where the settings live

| File | Contains |
|------|----------|
| `conf/settings.json` | The board list — ID, model, link, VME address, DPP firmware, channel count — plus the run number, data saving, the size limit and the auto-restart setting. |
| `conf/<model>_<id>.json` | Every acquisition register of that board, with address, channel and value. |
| `calib/<model>_<id>.cal` | Two calibration coefficients per channel (offset, gain) for the energy axis. |

If a board is listed in `settings.json` but its register file is missing, the
server rebuilds it at startup — reading the registers back from the board, or
generating defaults in test mode. A board that cannot be reached is reported in
the log; the Tuner and the CAEN dashboard will have nothing to show until it is.

To start from scratch on one board: remove it in Settings → Boards, then add it
again. Its register file is rewritten from what the hardware reports.
