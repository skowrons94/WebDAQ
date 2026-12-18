# 12C+12C: from the LabVIEW Vacuum Controller to WebDAQ

The cDAQ-9185 (192.168.100.44) answers to one computer at a time. Today the
LabVIEW Vacuum Controller on the Windows PC holds it. These are the steps to
move it to WebDAQ on the 12C12C PC (192.168.100.14) without moving a valve or
stopping a pump by surprise. Do them with someone at the setup.

## What LabVIEW does (from its block diagrams, decoded)

- Interlocks (`Main.vi`, event cases): the cryo valve, open or close, only
  with "Bypass Valve CLOSED"; the venting valve, open or close, only with
  "Bypass Valve CLOSED" and then "IBF OK". Nothing else is interlocked. The
  setup has the same, plus two of WebDAQ's own: venting only with the cryo
  valve closed, and the TetrAMM not switched off during a run.
- Each button flips one element of a relay array kept in memory (DO0, 1, 2,
  3, 5, 6, 7; DO4 never) and writes the task `Switches`. WebDAQ writes the one
  line asked, on or off.
- Starting and stopping the program write no relay: its start-up and shutdown
  only open and close the serial ports and clear the DAQmx tasks.
- The 4-20 mA inputs (Inlet I1/I2, Outlet I1/I2) are shown 0-25
  (1562.5 x I - 6.25); p_backing and p_beamline come from the Maxi Gauge.
- "IBF OK" is element 15 of the inputs of `Switches`.

## Before the day

1. From NI MAX on the Windows PC (the VIs only name the tasks): the tasks
   `Switches`, `Current_inputs`, `RTD_sensors` with their channels in order,
   RTD type and wiring, and the module in each slot. Correct `12C12C.json`
   with them; check in particular that element 15 of `Switches` is DIO15
   (IBF OK) and what DIO16-21 and DIO31 are.
2. Whether the two interlocks LabVIEW also puts on closing (cryo valve,
   venting valve) are wanted: they can stop a valve from closing.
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
