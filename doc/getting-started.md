# Getting started

This page is for someone who sits down in front of the program for the first
time. It takes you from the login screen to a first run. It assumes the program
is already installed and the server is running; the [installation guide](installation.md)
covers that.

Names in **bold** are the words you see on the screen.

## Logging in

Open the address of the DAQ computer in a browser. You see the **Log in** screen.

1. Type your **Username** and **Password**.
2. Press **Log in**. You land on the **Overview**.

The small coloured dot at the top says whether the DAQ server answers. Green
means it does. If the server does not answer, the whole page says so — **The
DAQ server is not answering** — and tries again by itself every few seconds.
The server runs as a service and normally comes back within seconds; you do not
need to do anything, and you stay logged in. If the message stays for more than
a minute, ask whoever looks after the DAQ computer: the message has a section
**What to do on the DAQ computer** with the commands to type there.

If the screen says **Create the administrator** instead of **Log in**, nobody
has an account yet. See [The very first start](#the-very-first-start).

If your session ends, you are sent back to **Log in**. The run is not affected:
the server keeps taking data with nobody logged in.

## What your account can do

There are three kinds of account.

| Account | What it can do |
| --- | --- |
| **Viewer** | Sees everything, changes nothing. |
| **Operator** | Runs the experiment: starts and stops runs, writes in the logbook, changes settings. |
| **Administrator** | An operator who also manages the accounts. |

A viewer sees the line *Read-only account: you can follow the experiment, not
change it.* at the top of every page. The buttons that would change something
are disabled.

Your name and your role are in the round account menu at the top right. **My
account** in that menu is where you change your password.

## Finding your way

The list on the left is the whole program. On a phone it is behind the menu
button at the top left.

| Group | Pages |
| --- | --- |
| **Run** | **Overview** (start and stop runs), **Channel rates**, **Monitored trends** |
| **Data** | **Histograms**, **Waveforms**, **PSD**, **Coincidences**, **Logbook**, **Analysis** |
| **DAQ** | **Boards**, **Board health**, **DAQ settings**, **Tuner**, **Slow control** |
| **System** | **Alerts**, **Troubleshoot**, **System status**, **Settings**, **Help** |

Some pages are missing if your laboratory does not use them.

Three things are always at the top of the page:

- the name of the experiment that is open, next to the program's name;
- the run state: **Running** with the elapsed time, **Stopped**, or **Board failure**;
- the bell, with the alerts nobody has read yet.

**Search…** (or Ctrl+K) jumps to any page by name.

The small **?** at the top opens the help for the page you are on, without
leaving it. Each section of **Settings** has its own.

## Your first run

1. Open **Overview**. The run card at the top shows **Next: run N**.
2. Type a **Run name** and choose a **Run type**. Both are optional, but the
   logbook is easier to read with them.
3. Choose what **Save** keeps on disk. A new experiment starts at **off**: nothing is
   written to disk and the run number is used again. Choose **binary** to keep
   the raw data.
4. Press **Start run**.
5. Watch the spectra fill under **Histograms**, and the counting rates under
   **Channel rates**.
6. Press **Stop run**, then confirm with **Stop run N**.

The run is now in the **Logbook**, with its name, type, start and end.

[Daily use](daily-use.md) explains each of these steps, the logbook, the alerts
and what to do when a board stops.

## Trying the program without hardware

An experiment in demo mode has simulated boards. Every page then shows *Demo
mode: simulated data, nothing is measured.* You can start runs, write
logbook entries, convert and analyse runs, and try every button without touching
real hardware. An
administrator switches demo mode on and off under **Settings**, **Demo mode**.

## The very first start

A new installation has no account. The first person to open the page creates
the administrator.

1. The screen says **Create the administrator**. Type a **Username** and a
   **Password** (at least 8 characters), and the password again.
2. If you are not sitting at the DAQ computer, the page also asks for a **Setup
   code**. The code is on the DAQ computer: in `server.log` of the experiment
   directory, and in `setup.code` in the installation directory (`server/instance/`,
   or `WEBDAQ_HOME` when it is set).
3. Press **Create administrator**.

The **Setup guide** opens next. It has seven steps: **Names**, **Modules**,
**Hardware**, **Run record**, **Data**, **People** and **Test**. Each step can be
skipped with **Skip**, and the guide can be left with **Not now**.
Everything it sets can be changed later under **Settings**. The last step,
**Start a 10-second test run**, checks that data arrives; nothing is saved and
no run number is used.

The [administrator's guide](administration.md) continues from there.
