# Daily use

This page is for the person on shift. It covers what you do every day: start
and stop runs, write in the logbook, mark runs as good or bad, understand an
alert, and recover when a board stops. If you have never used the program,
read [Getting started](getting-started.md) first.

Names in **bold** are the words you see on the screen.

## Starting a run

Runs are started on **Overview**, in the run panel at the top.

1. Check the first line: **Next: run N** is the number the run will get.
   Click it to change it. While the page is still asking the server, it says
   **Checking run state** and **Start run** waits.
2. Check **Save** beside **Start run**: *binary* keeps the raw data;
   *off* keeps nothing, and says so in red. Once a coincidence gate writes
   to a file, it also offers *binary and coincidences* and *coincidences*
   ([Online coincidences](coincidences.md), section 7).
3. Fill in **Run name** and **Run type** (both optional: an empty name is
   recorded as *Untitled run*). If your experiment records more with each run
   (a voltage, a target), those fields are below them. The name and type of
   the last run are filled in for you.
4. Press **Start run**.

The run state at the top of every page changes to **Running**, with the time
since the start.

If run N already has data, the program asks **Overwrite run N?** before it
starts. Choose **Start as run M instead** to keep the earlier run. Choose
**Overwrite run N** only if the earlier run is worthless.

On a phone, a bar at the bottom of every page shows the run. Its **Start…**
button takes you to the same card.

```{note}
A run with **Save** set to *off* leaves nothing on disk, and its number is used
again by the next run. Use it to look at spectra, not to measure.
```

## Stopping a run

1. Press **Stop run**.
2. The program asks **Stop run N?** and says how long the run has been going.
   Confirm with **Stop run N**.

With saving on, the run is closed, its files are kept, and the run number moves
on by one. Starting again makes a new run.

If the run does not stop, a red box says **The run did not stop.** Press **Stop
run** once more. If it still fails, press **Force reset acquisition** in that
box, then start a new run.

If a board did not stop, the run ends all the same: the Stop message and the
run's notes say so ("V1730 0 still acquiring"), read from the board, and its card
shows **Still acquiring**. Press **Reset** on that board's card (Boards page), or
**Reset** next to **Reset the boards** on Troubleshoot.

## While a run is going

- **Histograms**: the energy spectrum of each channel, filling as the data arrives.
- **Channel rates**: counts per second for each channel.
- **Board health**: what each board has read, written and lost during this run.
- **Add note** in the run panel: one line into the notes of this run,
  without leaving the page.
- Beside **Save** the panel shows what is actually written
  (**Writing 23 kB/s**). **On, but nothing is being written** means the run is
  saving but no data reaches the disk: look at the boards.
- **ROI integrals** lists every region of interest under the run its counts
  belong to (**Run 7, since start**; after the stop, **Run 7, completed**).
  **Counts/µC** is the yield so far; an arrow beside it means it is moving.
  Click a row for its counts against the charge.
- A monitored value shows the time of its sample. **Stale** means the source
  has stopped updating, not that the value is zero.

You can close the browser. The server keeps taking data with nobody logged in.

## Writing in the logbook

Open **Logbook**. The **Timeline** tab shows what was written and what was run,
in the order it happened.

To write an entry:

1. Press **New entry**.
2. Choose the **Kind of entry**: **Note**, **Shift summary**, **Problem**,
   **Hardware change**, **Calibration**, **Beam tuning** or **To do**. Your
   laboratory may have changed this list.
3. Type a **Subject** in a few words, and the **Text**. A screenshot can be
   pasted into the text; **Attach files** adds pictures or files. **Run table**
   puts a table of runs where the cursor is: type the runs (`12, 15-18`), or
   leave it empty for the entry's run, or the latest one. One row per run: start,
   duration, type, target, your experiment's run parameters, charge, and the
   counts of each ROI at the end of the run.
4. **About run** ties the entry to a run. It is filled in with the current run.
5. Press **Add to logbook**.

**Problem** and **To do** entries stay **Open** until someone presses **Mark
done** on them. Open entries are listed at the top of the timeline, so the next
shift sees them.

Other things you can do with an entry: **Answer** it, **Edit** it (your own
entries; an administrator can edit any), and look at its **History**.

The **Search** box finds words in subjects, texts and run notes. **Export** saves
the timeline as a text file, as JSON, or as a zip with the attachments.

**Quick entry** on the **Overview** does the same in one small window.

### Notes of a run

Each run has its own notes.

- In **Logbook**, **Runs**: click the **Notes** cell of the run, type, and press
  **Save**.
- On the run's own page: the **Notes** tab, then **Save notes**.

To open a run's page, click its number in the **Run #** column. The page has the
tabs **Overview**, **Notes**, **Beam current**, **Stats**, **Boards**, **Convert**
and **History**.

## Flagging runs

Every run has a flag that says whether its data can be trusted. It is set by
the shift, in **Logbook**, **Runs**, column **Flag**:

| Flag | Meaning |
| --- | --- |
| **Good** | The run is fine to analyse. |
| **Bad** | Something went wrong; do not use it without checking. |
| **Not flagged** | Nobody has judged it yet. |

Flag a run when you stop it, while you still remember what happened. If the
flag is **Bad**, say why in the run's notes.

A run that was stopped by an automatic restart after a board failure is flagged
**Bad** by the program, and its notes say why.

## What the alerts mean

An alert appears in three places: on the **bell** at the top, in the history on
**Troubleshoot**, and, if your laboratory set it up, as a message on Telegram or
Zulip.

| Alert | What happened | What to do |
| --- | --- | --- |
| **Boards N stopped answering** | WebDAQ gets only read errors from them. No data is coming. | See [A board stops answering](#a-board-stops-answering). |
| **Board failure** | A board raised its FAIL flag during a run. The data from that moment may have holes. | See [When a board drops](#when-a-board-drops). |
| **Board stopped producing data** | A board has read nothing new for a while, without raising FAIL. | Check the board, its link and the trigger. Look at **Board health**. |
| **No board is producing data** | A run is going but no board reports anything. | The acquisition may have stopped. Stop the run, then use **Troubleshoot**. |
| **Beam current** (or the name your laboratory gave it) | The beam current left its range for longer than allowed. | Check the beam. The run keeps going. |
| A monitored value, by its name | A value such as a voltage or a pressure left its range. | Check that instrument. The run keeps going. |

Each alert is sent once when the problem starts. A second message, such as
*Board is producing data again*, may follow when it ends.

Press the **bell**, then **Mark read**, when you have seen the alerts. That
marks all of them as read for everyone.

If the bell shows **!**, something on **Troubleshoot** needs attention even if
no alert was sent.

```{note}
Alerts reach a phone only if notifications are set up. The bell and the overview say **No alert destination configured** when they
are not. An administrator sets them up under
**Settings**, **Notifications**.
```

## When a board drops

A board can fail in three ways. The screen tells you which.

### The run state turns red: Board failure

The board raised its FAIL flag during the run. Its data has holes from that
moment. The boards cannot be reset during a run, so:

1. **Stop the run**.
2. Open **Troubleshoot** and press **Reset** next to **Reset the acquisition**.
3. **Start a new run**.
4. Flag the stopped run **Bad** if the failure matters for the measurement, and
   write what happened in its notes.

If your laboratory switched on **Auto-restart on board failure**, the program
does steps 1 to 3 by itself after a short delay: it stops the run, flags it
**Bad**, writes the reason in its notes and starts the next run with the same
name and type. The alert says whether auto-restart is on.

### A board stops answering

The alert names the boards and their link, and the boards read *Disconnected*.
WebDAQ tries to reconnect a few times in the first two minutes, then leaves them
alone. Auto-restart does not act: a new run could not open them either.

1. **Stop the run**.
2. Check that the crate is on and the cable is in.
3. If every board on the link is gone, switch the crate off and on: a VME bridge
   can hang, and then only that frees it. Check first that no other module in
   the crate is in use, such as a high-voltage supply.
4. On **Troubleshoot**, press **Reset** next to **Reset the boards**, then start
   a new run.

If the boards come back by themselves, still start a new run: their times start
again from zero.

### A board is disconnected

**Troubleshoot** says *Board(s) N are disconnected*, and the **System** page shows
that board in red. No run can read it.

1. Check that the crate is powered and the optical or USB link is plugged in.
2. If a run is going, stop it.
3. On **Troubleshoot**, press **Reset** next to **Reset the boards**.

If the board stays disconnected, tell whoever looks after the hardware. The
[troubleshooting chapter](troubleshooting.md) has more.

## Troubleshoot and System: where to look

Two pages answer the question "is something wrong?".

- **Troubleshoot** is for the run in front of you. It lists the recovery
  actions (**Reset the boards**, **Reset the acquisition**, **Reconnect the
  current monitor**, **Restart the statistics**, **Re-check the trend store**) and the
  history of every alert. Nothing there runs by itself; you press what you want
  to happen.
- **System** is for the computer and the installation. Each line is green,
  amber or red and says what to do: free disk space and how long it will last,
  the database, the backups, each board, the clock, and the recent errors of
  the server.

The dot at the top of the page turns red, with a number, when a line of the
**System** page is red. Click it to see which.

## Keyboard

There is one shortcut that works everywhere:

| Keys | What it does |
| --- | --- |
| Ctrl+K (⌘K on a Mac) | Opens **Search**, to jump to any page. |

A few text boxes have their own:

| Where | Keys | What it does |
| --- | --- | --- |
| Logbook entry, quick note | Ctrl+Enter | Saves the entry. |
| **Notes** cell in the runs table | Ctrl+Enter, Esc | Saves, cancels. |
| Run notes editor | Ctrl+S, Ctrl+B, Ctrl+I | Saves, bold, italic. |

## At the end of a shift

- Stop the run, or leave it running if the next shift takes over; say which in
  the logbook.
- Flag the runs you took.
- Write a **Shift summary** entry: what was measured, what went wrong, what is
  still open.
- Mark the **Problem** and **To do** entries you solved as done.
