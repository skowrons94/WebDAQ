# Slow control

Vacuum gauges and pumps on serial ports (RS-232, RS-485 adapters, USB-serial,
or a serial device server as `socket://host:port` or `rfc2217://host:port`), and
NI CompactDAQ chassis (relays, valves, digital inputs, 4-20 mA inputs, RTDs),
read and commanded from the **Slow control** page. The Overview shows one line per
device.

| Device | What WebDAQ reads | What it can do | Protocol from |
|---|---|---|---|
| Pfeiffer MaxiGauge TPG 256 | pressure of each of the 6 gauges | switch a gauge on or off | general MaxiGauge documentation: check on the unit |
| Pfeiffer ActiveLine TPG 361/362/366 | pressure of each gauge | switch a gauge on or off | Pfeiffer BG 5510 / BG 5511 |
| Pfeiffer HiPace turbo (TC 110/400, DCU) | state, speed, drive current and power, motor and bearing temperature | start, stop, standby on/off | general Pfeiffer Vacuum protocol: check on the pump |
| Edwards nXDS scroll pump | state, speed, motor current and power, pump and controller temperature, run hours | start, stop, standby speed, full speed | Edwards A73501860 |
| Edwards nEXT turbo | state, speed, motor power, motor and controller temperature | start, stop | assumed object numbers: check on the pump |
| Leybold COOLVAC cryopump (COOL.DRIVE) | state, first and second stage temperature, pressure, cold head, forevacuum valve | cool down, off (warm up), total regeneration, quit regeneration | Leybold 300373558 (RS 232) |

A Moxa NPort in Real COM mode (the one Moxa's Windows driver uses) also
works: its first port is `socket://<NPort>:950`, the second `:951`, and so
on, with the serial settings stored in the NPort. One computer at a time
uses a port.

A gauge reads in the unit set on its controller. Switching works only for gauges
that can be switched (cold cathode, BA); a Pirani is always on.

The nXDS takes serial commands only with *serial enable* linked in its cable
(pin 5 to pin 2), and a pump started from its front panel can only be stopped
there.

## Adding a device

Administrators press **Add device** (on an empty page, **Find devices**).

- **Find** asks every free serial port what answers, with a harmless read-only
  question. Name what was found and press **Add**. A port already used by a
  device or a current monitor is left alone.
- **By hand**: choose the device, the port, the address (RS-485 devices) and the
  baud rate when it is not the device's default. If nothing answers, it says so;
  **Add anyway** keeps it, for a device that is switched off now.

**Simulated devices** (always on in demo mode) offers made-up ports with simulated gauges and pumps that
speak the real protocols, to try the page without hardware.

## Setup files

A setup file lists the devices of one laboratory: drivers, ports, names and,
for a cDAQ chassis, every channel and interlock. Nothing in WebDAQ is
particular to one setup; an experiment opts in by loading the file and opts
out by removing the devices.

In **Setup** (administrators), **Load** lists the setup files on the DAQ
computer: the ones saved there (in `slow_control_setups/` of the installation
folder) and, in a checkout, the examples in `doc/examples/slow_control/`.
**From this computer…** takes one from the browser's computer instead.
Loading adds the file's devices, or updates the ones with the same name (same
driver and port; the alert rules on them stay, and a device reading now keeps
reading). A file with one bad device changes nothing. A new device the file
has enabled starts reading once the whole file is in. With **Simulated**
ticked, every device goes on a simulated port, to try a setup before the
hardware is there. **Save on the DAQ computer…** keeps the experiment's
devices there under a name; **Download** gives them as a file. An example is
`12C12C` (the 12C+12C beamline at the IBF).

### Scheme

A setup file can carry a `scheme`: a drawing of the setup whose valves,
pumps, relays, gauges and values show their devices' live readings. The
Slow control page then opens on it (**Scheme | Devices**). A click on a
valve, pump or relay shows its commands, the same buttons, confirmations and
interlocks as on its device card. Nothing is sent from the drawing itself. A
valve the device moves by itself (a cryopump's forevacuum valve, as its
`valve` reading) is shown with no buttons.

**Edit scheme** (administrators; **Draw scheme** when there is none) edits
the drawing on the page: drag items on a 10-unit grid, add valves, pumps,
relays, gauges, values, boxes and text, draw a pipe by clicking its points
(Enter ends it) and drag a pipe's round handles to move a point. A click on
an item sets its device, reading, name and turn beside the drawing; Delete
removes it. Nothing changes until **Save**.

```json
"scheme": {"size": [1200, 700], "background": "data:image/png;base64,…",
  "items": [{"type": "pipe", "points": [[40, 300], [880, 300]], "width": 8},
            {"type": "valve", "at": [300, 420], "device": "cDAQ", "reading": "bypass_valve", "label": "Bypass", "rotate": 90},
            {"type": "pump", "at": [300, 640], "device": "Scroll pump", "reading": "state"},
            {"type": "gauge", "at": [470, 200], "device": "Maxi Gauge", "reading": "p1", "label": "Beamline"},
            {"type": "box", "at": [880, 220], "size": [200, 160], "label": "Target chamber"},
            {"type": "text", "at": [40, 40], "text": "Beamline", "size": 20}]}
```

Types: `pipe` (`points`, `width`), `valve`, `pump`, `relay`, `gauge`, `value`
(`at`, `device` and `reading` by their names in the setup, `label`, `rotate`
0/90/180/270), `box` (`at`, `size`), `text` (`at`, `text`, `size`). The
background is optional: a PNG, JPEG or WebP picture inside the file (at most
3 MB), so the file stays one file. A valve is green when open, grey when
closed, amber while moving, red on an error, dashed when not known; a device
not answering is greyed; an item naming a device or reading that is not here
says so. Loading a setup without a scheme keeps the experiment's;
`"scheme": null` removes it.

### NI CompactDAQ chassis

The port is `daqmx:<IP address or NI device name>`, e.g.
`daqmx:192.168.100.44`. It needs the NI-DAQmx driver and `pip install nidaqmx`
on the server's computer. Channels are named by slot, as on the chassis:
`Mod2/port0/line3`, `Mod3/ai0`. The device's `config`:

| Part | Each entry | Shows | Commands |
|---|---|---|---|
| `outputs` | `id`, `label` (each its own), `line`; `on`/`off` button names; `invert`; `feedback` (`{"on": input, "off": input}`) and `travel_s`; `cycle_s` (at most 10 s); `danger` (any of `on`, `off`, `cycle`) | a valve with end switches: Open, Closed, Moving (asked, not there yet), an error when it does not arrive in `travel_s` or both switches are on; a side without a switch is never guessed: a valve with one switch shows that side or "Not open"/"Not closed", and no rule may test it (one switch cannot tell a valve still moving from one arrived, nor a broken switch from the other side). For a rule, a valve moving, between its switches, or driven away from the side its switches show is surely not a clean side ("is not" any side holds) and is taken as on the side it is driven to ("is Open" holds for a valve driven open), so a trip acts at once; an interlock refuses. Without feedback: the relay read back from the chassis; with `by_relay` true (a valve whose end switches are not wired) that is taken as the valve's place, after "Moving" for `travel_s`, and rules may test it: a valve that sticks is not seen | on, off, and Power cycle (off, `cycle_s`, on; it obeys the on and the off rules) when `cycle_s` is set |
| `inputs` | `id`, `label`, `line`; `on`/`off` words; `invert`; `show` | the input's word | |
| `currents` | `id`, `label`, `channel`; `unit`, `kind`; `scale` `[A, value, A, value]`; `log` (the value is a decade) | the scaled value; a broken wire below 3.5 mA, a transmitter fault from 3.5 to 3.8 mA and from 21 mA (NAMUR NE43, on a 4-20 mA scale); past the scale's end within those, that end, under or over range | |
| `rtds` | `id`, `label`, `channel`; `rtd_type` (`PT_3851`…), `wires`, `r0`, `min_c`, `max_c` | °C | |
| `requires` | `action` (`<output>_on`, `_off`, `_cycle`), `when` (conditions), `message` | | the command is refused unless every condition holds |
| `read_only` | `true`: connected and read, no commands at all (the supply lines are still held) | | |
| `supply` | lines held high while WebDAQ holds the chassis: the supply of end switches wired between such a line and an input; only on a module with inputs and no relays; a line taken out is set low | | |
| `protect` | trips: `action`, `when` (conditions), `lost_s`, `message` (see Trips) | | sent by WebDAQ itself |
| `watchdog_s`, `watchdog_network` | the chassis's own watchdog (see Trips); 0 and false unless set | Watchdog: OK or Expired | Clear watchdog |

`true` and `false` are written as such: `"false"` in quotes is refused.

A relay without end switches shows its state as the chassis reports it (read
back, nothing written). `invert` is for a relay that does its "on" when
released, such as a supply cut while the relay is on.

A condition is `{"reading": id, "is": "Closed"}`, `"is_not"`, `"below"` or
`"above"` a number, with `"device": "<name>"` for another device's reading
(`{"device": "Maxi Gauge", "reading": "p1", "below": 1e-3}`), or
`{"run": "stopped"}` (no run going, starting or stopping). A condition that
cannot be checked refuses: a device off or silent, a value Unknown or Moving,
a run state that cannot be told, a reading older than a minute. Words match
without case, numbers as numbers (1 is 1.0); a pump that reports itself
stopped or off can be asked for (`"is": "stopped"`). A device renamed takes
its rules and its scheme items along. Commands go one at a time across all devices,
and after each one the device is read again, so the next command's interlocks
see what it did. A dangerous chassis command asks for the valve's or relay's
name typed, not the chassis's.

**Interlocks** (beside Scheme and Devices, with a chassis) lists every
command with its conditions, a tick or a cross for each as it holds now, and
the value it sees. Administrators change a command's conditions there (the
pencil): device, reading, is / is not / below / above and a value, or "the
run", each with the reason shown when it refuses. Saved changes are checked
as a setup file's and kept in the audit log. Any device with commands has
interlocks (a gauge, a pump: `"config": {"requires": [...]}` in its setup).

### An older stored setup

A setup the server stored before a stricter check still loads, and is
written back as it was except where said here:
- **Two trips on one output** are made one, with all their conditions; a
  different wait for a lost reading is said.
- **A rule on a release** is dropped.
- **A word its own reading cannot show** stays as written. Such a condition
  cannot be told: an interlock on it refuses, and a trip on it fires after
  its lost wait, until the rule is changed. Only these old conditions are
  spared when other rules are saved; any other word a reading does not show
  is refused, also when a device's words change or another device's rule
  names it (on its own device, on others, on adding or loading a device).
  An old condition stops being spared once it is changed, removed, or its
  word is shown; going back to it is then refused.
- **What a rule may test.** A word ("is", "is not") on a reading told by
  words, a number ("below", "above") on a measured number, on the device's
  own readings and on another's alike. A valve needs both end switches: a
  relay without them is only what was written to it, one with a single
  switch cannot tell moving from arrived; no rule may name either, but an
  output its setup says is told by its relay (`by_relay`). A stored
  rule on a valve with one switch (an older version) is kept and said, and
  judged on that switch until it is changed: while the switch is off it is
  not known, so its trip acts only after its lost wait (with 0, never).
- **A rule naming a device that is not here** is refused when saved (a typo
  would otherwise make a trip close its output after its lost wait). A setup
  file is judged once it is all in, so a device may come later in the file.
  A stored rule naming a device that is not here (one that cannot load, say)
  is spared and said, as an old word is; that device is not taken out of the
  file while rules name it.

Each of these is listed at the top of the Slow control page.

**A stored device that cannot load at all** is said there and announced. It
stays in the file and in a downloaded setup as it was, and its name, port
and latched trips are kept for when it loads again. An administrator can
take it out of the file there, to add or load a corrected one.

### Trips

What WebDAQ does by itself when the vacuum breaks. A chassis's `protect`
rules each name a command and the conditions that fire it:

```json
"protect": [{"action": "cryo_valve_off", "lost_s": 10,
             "when": [{"device": "Maxi Gauge", "reading": "p1", "above": 0.01},
                      {"device": "Cryopump", "reading": "t2", "above": 20}],
             "message": "The cryopump is protected."}]
```

- **One per output.** Each output has at most one trip, with all its
  conditions together.
- **When.** A trip fires when any one condition holds, checked every second
  by the server whether or not the page is open. It also fires when a
  condition cannot be told for `lost_s` seconds (a gauge silent, off or in
  error, or past the end of its range without deciding the test: a gauge
  over range at 1e-2 is above 1e-3, but "above 2e-2" cannot be told); each
  condition counts its own time, so two short gaps of two
  readings do not add up. With `lost_s` 0, a lost reading is only announced
  and nothing closes.
- **Only releasing.** A trip only releases a relay (the "off" of an output,
  the "on" of an inverted one): the state the setup has without power. For
  a valve that closes without power, it closes; for one that opens without
  power (the 12C12C cooling water), it opens. It is sent only when the
  output is not already there, without the typed name and past the
  interlocks, since closing is always allowed. It is sent again if the relay
  is found energised, and announced if the valve does not reach Closed. A
  read only chassis is not written and does not latch: what it would
  release is announced once. A release is never refused by an interlock
  (one on it is dropped from a setup), so a person can always close.
- **Not read.** One analog module failing spoils only its readings; the
  valves and their trips go on. A danger while the chassis cannot be read
  for 10 s is announced: the trip cannot act. When the chassis answers again,
  the lost counts start again. A device that interlocks or trips name
  cannot be removed until those rules change.
- **Latching.** A trip latches and is kept over a restart. The output's other
  commands are refused until an operator acknowledges it on the Interlocks
  tab, which they can only do once every condition is known and none holds.
  While a trip's conditions hold, or cannot be told, the output's other
  commands are refused even when there is nothing to release (a valve already
  closed cannot be opened into the danger).
- **A network drop.** A reading of the chassis itself does not count as lost
  while the chassis is not read (it could not be released anyway). A trip
  fired only for a lost reading, that could not be sent, is withdrawn when
  the readings come back with no danger: nothing is released.
- **Not behind people's commands.** A trip judges no interlock, so it does not
  wait for a person's command to finish, only for the chassis line, long
  enough for a power cycle.
- **Each told once.** A trip that cannot be sent is tried again every 10 s,
  and said once. A chassis whose reading is switched off is said to have
  its trips not watched.
- **Telling.** Each trip goes to every alert destination that is set up,
  the alert history, the log and the audit log.
- **Editing.** Administrators add, change and remove trips on the Interlocks
  tab: what a trip releases, its conditions, how long a lost reading waits,
  and its reason.

The 12C12C setup comes with two trips:
- the cryo valve closes when the beamline is above 1e-2 mbar, the cryopump's
  second stage above 20 K, the cryopump is not ready, or the venting valve is
  not closed;
- the bypass closes when the venting valve is not closed.

**Watchdog** (`watchdog_s`, 2 to 60 s; 0, off, unless set). The chassis
releases every relay by itself if WebDAQ stops reading it for that long: a
frozen computer, a stuck server, and also a network down for longer than
that, since the resets come over the network. `watchdog_network` makes a lost
network release them at once. Both are off unless set: a network that drops
does not mean the vacuum is in danger. A watchdog that cannot be armed is
shown (Watchdog: Not armed) and reading goes on. Some facts to know before
switching it on:
- The chassis must be read at least twice within the time.
- A power cycle's wait keeps it fed.
- Closing the link on purpose disarms it: switching reading off, Release,
  stopping the server.
- When it expires, the relays stay released and **Clear watchdog** is
  needed before they can be switched again.
- If the WebDAQ process ends, NI-DAQmx removes the watchdog with it.

A chassis's channels are edited from its settings (the cog, **Channels…**):
relays with their end switches, polarity, travel and power cycle; inputs;
4-20 mA inputs and their scale; RTDs; supply lines; read only. A channel
keeps its id once saved (interlocks and the scheme name it); one that an
interlock still names cannot be removed.

WebDAQ does not take a chassis from another computer by itself. A chassis
this computer holds already is used as it is; only when NI says it is not
reserved here is it reserved, without override. If another computer holds the chassis (LabVIEW), the
card says **In use elsewhere** with NI's message and WebDAQ stops there: no
retries. **Connect** (operators) tries once more, for when it has been freed.
A reservation stays on the chassis after the program that made it closes
(free it in NI MAX there: Unreserve Chassis). **Take over** (administrators,
confirmed) reserves it with override, once: the other computer's tasks stop.
**Release** (administrators, confirmed) gives it back: WebDAQ stops reading
and drops its reservation, so LabVIEW can reserve it; **Connect** or **Take
over** takes it again. A serial device on a Moxa NPort is given back by
switching its reading off. Nor does it write when it connects or reads (but for its `supply` lines), reset it, or switch anything
by itself. A command writes one line, in a task of its own. NI may reset
a network chassis when a computer reserves it (WebDAQ or LabVIEW): every relay
goes off until switched again, which closes spring-return valves. So a
reconnect or a restart of WebDAQ does not reserve it again: the reservation
stays with the computer and the relays stay as they are. (To check on the
hardware.) Taking the chassis from another computer the first time,
**Connect** and **Take over** do reserve it (the last two ask first): do it
with the setup in a state that is safe with every relay off, and start with
`read_only` to compare its readings with what is there.

## Reading

Each device is read on its own cadence (2 s unless set otherwise in its
settings). A device that stops answering shows **No answer**; its last values
stay greyed until it answers again. Pressures are written as `3.2e-6 mbar`. A
gauge that is off, under or over range or not connected says so instead of a value.
A gauge under or over its range is recorded (trends, stats.csv) at the end of its
range, the bound it reports; alert rules know it is out of range and never take
that bound for the pressure.

In a device's settings (the cog, administrators), each reading can be renamed,
kept with the monitored values (the experiment's metric store or Graphite, as
`slowcontrol.<device>.<reading>`; on for pressures, speeds and temperatures)
and recorded in the run's `stats.csv` (which keeps it too). In alert rules,
choose **A slow-control reading**; while its device does not answer, the rule
neither fires nor clears.

## Commanding

Operators and administrators see a device's commands; viewers do not. Most
commands ask first; switching a gauge on does not. Stopping a pump, warming up
the cryopump and starting a regeneration ask for the device's name to be typed,
and the server refuses them without it. A device that has not answered recently refuses commands. A lost
connection never switches anything, and nothing is sent again by itself. Every
command is in the audit log with who sent it. A chassis's valve and relay
buttons are on their own rows; a command its interlocks refuse says which
condition failed and sends nothing.
