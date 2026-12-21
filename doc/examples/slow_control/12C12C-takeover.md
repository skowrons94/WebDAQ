# 12C+12C: from the LabVIEW Vacuum Controller to WebDAQ

The cDAQ-9185 (192.168.100.44) answers to one computer at a time. Today the
LabVIEW Vacuum Controller on the Windows PC holds it. These are the steps to
move it to WebDAQ on the 12C12C PC (192.168.100.14) without moving a valve or
stopping a pump by surprise. Do them with someone at the setup.

## What LabVIEW does (from its block diagrams, decoded)

- Interlocks (`Main.vi`, event cases): the cryo valve, open or close, only
  with "Bypass Valve CLOSED"; the venting valve, open or close, only with
  "Bypass Valve CLOSED" and then "IBF OK". Nothing else is interlocked: not
  the bypass, inlet, outlet, TetrAMM or the pumps. The cRIO version before it
  (March 2026) has the same.
- "Bypass Valve CLOSED" is not an end switch (`update.vi`): it is the bypass
  relay read back and inverted, in both versions. The bypass switches (DIO4,
  DIO5) are never read. The cryo, venting and IBF lamps are their inputs.
- Each button flips one element of a relay array kept in memory (DO0, 1, 2,
  3, 5, 6, 7; DO4 never) and writes the task `Switches`. WebDAQ writes the one
  line asked, on or off.
- Starting and stopping the program write no relay: its start-up and shutdown
  only open and close the serial ports and clear the DAQmx tasks.
- The 4-20 mA inputs (Inlet I1/I2, Outlet I1/I2) are shown 0-25
  (1562.5 x I - 6.25); p_backing and p_beamline come from the Maxi Gauge.
- "IBF OK" is element 15 of the inputs of `Switches`.

## The setup's rules against LabVIEW's

| Command | LabVIEW | WebDAQ |
|---|---|---|
| Open the cryo valve | bypass closed (its relay) | the same, after the bypass's travel time; plus the beamline below 1e-2 mbar and the second stage below 20 K |
| Open the venting valve | bypass closed (its relay), IBF OK | the same; plus the cryo valve closed |
| Close the cryo or the venting valve | as to open | always allowed: a close is never refused |
| Open the bypass | nothing | not while the venting valve is not closed (its trip) |
| Close the bypass, inlet, outlet, pumps | nothing | nothing |
| TetrAMM off | nothing | not during a run |
| By itself | nothing | two trips: the cryo valve and the bypass close when the vacuum or the cryopump is in danger |

## Before the day

1. From NI MAX on the Windows PC (the VIs only name the tasks): the tasks
   `Switches`, `Current_inputs`, `RTD_sensors` with their channels in order,
   RTD type and wiring, and the module in each slot. Correct `12C12C.json`
   with them; check in particular that element 15 of `Switches` is DIO15
   (IBF OK) and what DIO16-21 and DIO31 are.
2. Whether the bypass valve has end switches at all: they read neither. If
   they are wired one day, give them to it in Channels instead of its relay.
3. On the 12C12C PC: the NI-DAQmx driver for the running kernel and
   `pip install nidaqmx` in the WebDAQ environment; a reboot test.
4. Decide where the three serial lines (Maxi Gauge, scroll, cryo) go on the
   12C12C PC, and put their ports in `12C12C.json`.

## On the day

1. Write down the state LabVIEW shows: every valve, relay, pressure and temperature.
2. Bring the setup to a state where all relays off is safe (pumps and valves
   as agreed), since reserving the chassis may set the outputs to their
   power-up states.
3. Stop the LabVIEW program and unreserve the chassis in NI MAX on Windows.
   Note anything that changed.
4. In WebDAQ, Slow control, Setup, Load `12C12C.json` (the cDAQ is read only),
   and switch the cDAQ on. If it says **In use elsewhere**, the chassis is
   still reserved on Windows: free it there, then press **Connect**. Compare
   every reading with step 1.
5. Only if everything agrees: set `read_only` to false, load again, and try
   the TetrAMM power cycle (no run going). Then each valve once, with its
   interlock checked first while it should refuse.
6. Switch the serial devices on one by one and compare with step 1.

To go back: switch the cDAQ off in WebDAQ, then reserve the chassis again in
NI MAX on Windows and start LabVIEW. Reserving it there takes it from WebDAQ.

## What WebDAQ does when something fails

LabVIEW never switched anything by itself. WebDAQ does one thing: its trips
close the cryo valve or the bypass (never open anything), and only with
commands allowed; read only, they are announced.

| What happens | What WebDAQ does |
|---|---|
| The beamline or the cryopump leaves its limits, or is not read for 10 s | The cryo valve closes and stays closed until the trip is acknowledged. The scroll pump stopping only shows (an alert rule can warn). |
| A serial device stops answering | "No answer" after three reads; its commands, and every interlock that needs its reading, refuse. |
| The cDAQ network drops | The same; when it answers again it is read again, not reserved again. Relays without end switches show Unknown until set. |
| The cDAQ loses power | Its outputs go to their power-up states (hardware). When NI says the chassis is no longer reserved, WebDAQ reserves it again without override; relays show Unknown. (To check on the hardware.) |
| LabVIEW takes the chassis (override in NI MAX) | "In use elsewhere"; nothing more is sent, no retries, until Connect. |
| The DAQ PC or WebDAQ restarts | The relays stay as they are: the chassis stays reserved for this computer and is not reserved again, and nothing is written at start but the supply lines. (To check on the hardware.) During a TetrAMM power cycle (5 s) the relay could stay off: switch it on from its row. |
| Two people press buttons at once | One command at a time; each is checked against the interlocks with the latest reading. |
| A valve does not reach its end switch | "Moving" for its travel time, then red "Closed (asked open)"; interlocks on it refuse meanwhile. |

Worth adding as alert rules once it runs: scroll pump not running, cryopump
second stage above its working temperature, beamline pressure above its
usual value, cDAQ not answering. Check during the read-only stage that "IBF
OK" matches LabVIEW's lamp: the venting interlock depends on it.

