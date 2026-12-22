# For administrators

This page is for the person who looks after an installation: the accounts, the
tokens that scripts use, the backups, the experiments and the updates. It also
explains the **System** page and the support bundle, which are what to use
when something is wrong and there is nobody next door to ask.

Names in **bold** are the words you see on the screen. Everything here is under
**Settings** unless it says otherwise.

Every account opens every experiment, with its own role. The sections
**Users**, **Installation**, **Experiments** and **Backups** are shown to
administrators only. Each run records who started and who stopped it (Logbook,
and the run's `metadata.json`); **Troubleshoot**, **Who did what** lists every
change with its account.

## Accounts

Open **Settings**, **Users**.

To add someone:

1. In the card **Add an account**, type a **Username** and a password, and
   choose a **Role**: **Viewer**, **Operator** or **Administrator**.
2. Press **Add account**.
3. Give the person the password. They change it under **My account**.

In the list of accounts you can:

- change a role with the select next to the name;
- press **New password** for someone who lost theirs. Every browser logged in
  with that account has to log in again;
- press **Deactivate** to stop an account from logging in without removing it;
- remove an account with the bin icon.

Give each person their own account. The logbook, the run records and **Who did
what** on the **Troubleshoot** page all carry the name of the account.

### People making their own account

On the login page, **Create one** lets people register: a user name, their
name, e-mail, a password, and a line for the administrator (who they are, which
experiment). **Settings**, **Installation**, **New accounts** decides what
happens then:

- **People register, an administrator approves** (the default): the account
  waits. It is listed under **Settings**, **Users**, **Waiting for approval**,
  and the Overview says so to administrators. **Approve** with a role, or
  **Remove**. Until then the person cannot log in and is told why.
- **People register and are viewers at once**: they can look at everything and
  change nothing until an administrator gives them more.
- **Only administrators make accounts**: no **Create one** on the login page.

A registration never gets more than viewer by itself. Registrations from one
computer are limited to a few an hour.

## API tokens

A token lets a script read or act without a password. Each person makes their
own, under **Settings**, **My account**, **API tokens**.

1. Type a **Name** that says what the token is for.
2. Choose the **Role**: **Viewer** reads everything and changes nothing;
   **Operator** can also start and stop runs and write notes. A token is never
   more than the person who made it. Tick **Only reads** to be sure.
3. Choose **Expires after**.
4. Press **Make the token**.

The token is shown once, in a window titled **Copy the token … now**. Copy it
then; it cannot be shown again. A script sends it as
`Authorization: Bearer <token>`. The [scripting chapter](api.md) has examples.

Press **Revoke** to end a token. An administrator can revoke anyone's token
under **Settings**, **Users**, **API tokens of every account**.

A token can never manage accounts, change the installation, switch experiments
or take backups.

## Backups

Open **Settings**, **Backups**.

A backup is one archive with the run database (which holds the logbook), every
settings file, the calibrations and the small record files of each run.

```{note}
The raw data are not in a backup. Copy the `data` directory of the experiment
to another disk yourself.
```

- **Make a backup every day** keeps the automatic backups on. The server makes
  one when it starts and one a day while it runs, and keeps the newest seven.
  It skips a day on which nothing changed.
- **Back up now** makes one at once. **Leave out the passwords** makes an
  archive you can hand to someone else. **Include trends** adds the stored
  rates and trends, which can be large.
- **Download** saves an archive to your computer. Keep some copies off the DAQ
  computer: a backup on the disk that fails is no backup.

Restoring is done from a terminal on the DAQ computer, into a new directory. It
never overwrites an experiment:

```
python scripts/standalone.py backup verify  <archive.zip>
python scripts/standalone.py backup restore <archive.zip> <new directory>
```

Then copy the raw data into the new directory and start the server there. The
card **Restoring one** on the page says the same.

The accounts are copied every day too, into `backups` of the installation
directory.

## Experiments

One server works on one experiment at a time: one directory with its own run
database, settings and data. Open **Settings**, **Experiments**.

- **New experiment**: type a **Name** and press **Make the experiment**. It
  starts with the settings saved as the template, if there is one. Making an
  experiment does not open it.
- **Open**: switches the server to that experiment. The server restarts, which
  takes about half a minute. It is refused while a run is going.
- **Archive**: hides an experiment that is finished. Nothing is deleted.
  **Show the archive** lists them again.

The name of the open experiment is always at the top of the page. Check it
before starting a run.

If the page says **Another experiment cannot be opened from here**, the server
was started for one experiment only, or in a way that cannot restart itself.
The page gives the reason. Stop the server and start it in the other directory
instead.

To make new experiments start like this one, open **Settings**, **Installation**,
card **Defaults**, and press **Save this experiment as the template**.

## Installation

**Installation** holds what is the same for every experiment on this computer:

- **Identity**: the program's name and the symbol before it in the header (a
  moon, a star, an atom…), the laboratory, the accent colour, and a logo, which
  replaces the symbol.
- **Modules**: whether Monitoring (trends, Grafana) and the ELOG logbook server
  are offered. A module switched off is hidden from every page.
- **Defaults**: the time zone and date format the pages use.
- **New accounts**: whether people can make their own account, and whether an
  administrator approves it first (see [People making their own
  account](#people-making-their-own-account)).

## Entry types

**Entry types** are the kinds of logbook entry this experiment offers (Note,
Problem, To do, …). Each has a name and a colour; **Can be marked done** makes
entries of that type open items until someone marks them done. Renaming or
removing a type leaves the entries already written as they were. **Largest
attachment** limits the size of one file attached to an entry.

## Updates

Open **Settings**, **Installation**, card **Maintenance**. The
version that runs is shown there, on the System page and at the foot of every
page.

### Knowing that there is a new version

With **Check for new versions** on, the server asks GitHub once a day for the
latest release and compares it with the version that is running. The request
says nothing about your installation, and asking installs nothing. **Check
now** asks at once.

On a network without a way out, the page says it could not check. That is
normal. Switch the check off to stop it asking; switched off, nobody is
contacted, not even by **Check now**.

- **Which releases count:** *Releases only*, or *Releases and pre-releases*
  for a computer that tests new versions before the others get them.
- **Stay at one version:** write a version (`v6.1.0`) and only that one is
  offered; newer releases are not. Empty the field to follow releases again.
- A fork that publishes its own releases sets `"update_repository": "owner/name"`
  in `site.json` in the installation directory.

### Installing it

Where WebDAQ was installed with the Windows installer or the Linux package,
the card offers **Install** when a newer release exists. Nothing is ever
installed without someone pressing that button, or choosing a time for it.
**What is new** shows the notes of the release. The dialog says what happens:

1. The release for this computer is downloaded and compared with the checksum
   its release lists.
2. Backups are made: the records of the open experiment, the accounts, the
   settings of the installation ([Backups](#backups)).
3. The DAQ server restarts with the new version. The pages are away for about
   a minute. Nobody is logged out.
4. If the new version does not come up within five minutes, the version that
   ran before is started again by itself, and the card says so. The part of
   the program that decides this is the old version, not the new one.
5. The version that ran before stays on the computer.

It is **refused while a run is going**. Stop the run first.

**What is checked, and what is not.** The download is compared with
`SHA256SUMS` of the same release, fetched over HTTPS from the repository. That
shows the file arrived whole and is the one the release page lists. It does
not prove who published the release: the project does not sign its releases
yet, and the card says so. [Verifying a release](installation.md#verifying-a-release)
describes how to check a download yourself, and what changes once releases
are signed.

**At a chosen time.** Choose a day and a time next to *Install* and press
**Plan it** — for example tonight at 03:00. The time is the DAQ computer's
clock. At that time the update is installed as above **if no run is going**.
If one is, nothing is installed and the plan ends; the card says what
happened. **Cancel the plan** removes it.

**Go back.** After an update the card offers **Go back to version X**. The
server restarts with that version. Records written since the update stay as
they are.

**From a file.** On a DAQ computer without internet, open *Install from a
file* and give it two files downloaded elsewhere from the release page: the
release for this computer and `SHA256SUMS`. The file is checked against the
list and unpacked; **Install** then appears as for a downloaded one. From a
terminal: `webdaq update --from <file>`
([Updating](installation.md#updating)).

**Where the card shows commands instead.** A git checkout is updated with git,
a container by pulling the image of the new version, a portable archive by
unpacking the next one. The card shows the commands for your installation.

Each of these actions is written to the [audit trail](usage.md#71-who-did-what-the-audit-trail) with
who asked for it, and none can be done with an API token.

## The System page

**System**, in the list on the left, is the first place to look when something
is wrong. It shows every check the server makes about itself. Each line has a
colour, says what was found, and says in one sentence what to do.

| Colour | Meaning |
| --- | --- |
| Green, **OK** | Checked, and fine. |
| Amber, **Check** | Works, but needs attention soon. |
| Red, **Problem** | Something is broken or about to be. |
| Grey, **Unknown** | It could not be checked. The line says why. |

**Details** on a line shows the numbers behind it. Operators see the lines and
the buttons that fix things. Administrators also see paths, the update check
and the support bundle.

What is checked:

- **Each board**: whether its link is open, and the last failure in the alert
  history.
- **Beam-current monitor**, **Run statistics**, **Rates and trends**: whether
  each is working. Where there is a fix, its button is on the line.
- **Disk space for the data**: how much is free, and in about how many days the
  disk is full at the rate of the last runs. An administrator sets the warning
  level under **Details**: *Warn when less than this is free*. The line turns
  red below a quarter of it, or when the disk fills within a day.
- **Run database**: its size, and whether it is at the version the program
  expects. **Check the databases for damage** asks the database to check
  itself; it changes nothing.
- **Backups**: how old the newest one is, and whether the last automatic backup
  worked.
- **Version**, the acquisition modules, and **How the server runs**: how it was
  started, for how long, and whether the hardware is simulated. The server is
  meant to run as a service, so that it starts with the computer and is
  started again if it stops. Started in a terminal window (`serve`), in the
  background by a script, or by hand, the line is amber, says what is
  missing — it ends with the window, or does not come back after a power cut,
  or nothing restarts it — and gives the command that installs the service for
  this experiment ([the installation guide](installation.md#running-it)
  explains it).
- **Clock**: the time on the DAQ computer and its difference from the clock of
  the computer you are sitting at. Nothing outside the laboratory is asked. If
  the two differ, check the DAQ computer first: runs are stamped with its time.
- **Updates**: what the update check last found.
- **Recent warnings and errors**: the latest warnings and errors of the server
  log. A message that repeats is shown once, with how often it came. Under
  **Details**, operators can also read the end of the log as it is on the DAQ
  computer (**Show the end of the server log**).

When a line is red, the dot at the top of every page turns red and shows how
many problems there are.

### Restarting the server

The server is not started or stopped from the pages: it runs as a service on
the DAQ computer ([Running it](installation.md#running-it)). The one thing
an administrator of the installation can do from a browser is restart it, with
**Restart server** at the bottom of the System page — for example after a
change on the DAQ computer.

- The server stops cleanly and its service starts it again. It is away for
  about ten seconds; every open page says *The DAQ server is restarting*, waits
  and carries on. Nobody is logged out.
- **During a run** you are asked to confirm: the run is closed properly first
  (its data are kept, its end time recorded), and nothing is acquired until
  someone starts the next run.
- The restart is written in **Who did what**, with who asked for it.
- If the card says **It cannot be restarted from here**, the server was started
  by hand (`python server/main.py`): nothing would start it again. The card
  shows the command that installs the service for this experiment.

To *stop* the server and leave it stopped, or to start it, use the service
commands on the DAQ computer: `service stop`, `service start`, `service
status`, `service logs`.

## Asking for help: the support bundle

When you need help from outside the laboratory, send one file: the support
bundle. An administrator of the installation downloads it at the bottom of the
**System** page with **Download the support bundle**.

The page lists what is in it before you download. In short:

- everything the **System** page shows;
- the end of the server log;
- the settings files of the experiment and of the installation;
- the last entries of **Who did what**;
- the list of installed Python packages, and the operating system.

It never holds run data, the run database, the accounts, or any password,
token, bot key or webhook address. Those are replaced by `[removed]`, also
where one of them was written into the log. A settings file the program does
not know is left out, and the file `README.txt` in the bundle names it.

The bundle is a plain zip of text files. Open it and read it before you send
it if you wish. The program sends it nowhere by itself.

### If the server does not start

Make the same file from a terminal on the DAQ computer:

```
python scripts/standalone.py support-bundle --dir <experiment directory>
```

It needs only Python, not a working installation. Add `--print` to read the
checks in the terminal instead of writing a file. What only a running server
knows, such as the state of the boards, is marked *unknown*.
