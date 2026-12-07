# Slow control

Vacuum gauges and pumps on serial ports (RS-232, RS-485 adapters, USB-serial),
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
command is in the audit log with who sent it.
