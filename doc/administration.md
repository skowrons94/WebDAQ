# For administrators

This page is for the person who looks after an installation: the accounts, the
tokens that scripts use, the backups, the experiments and the updates. It also
explains the **System** page and the support bundle, which are what to use
when something is wrong and there is nobody next door to ask.

Names in **bold** are the words you see on the screen. Everything here is under
**Settings** unless it says otherwise.

There are two kinds of administrator. An **administrator of the installation**
manages the accounts, the experiments, the backups and the installation's own
settings. An **administrator of one experiment** only decides who may open that
experiment. The sections **Users**, **Name, modules and template**,
**Experiments** and **Backups** are shown to administrators of the installation
only.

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

### Who may open an experiment

By default every account can open every experiment. To keep one experiment to a
group, open **Settings**, **Access** in that experiment:

1. Switch on **Only members can open this experiment**.
2. In **Add a member**, choose the **Account** and its **Role in this
   experiment**, and press **Add member**.

A person can be an operator in one experiment and a viewer in another.
Administrators of the installation always have access.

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

To make new experiments start like this one, open **Settings**, **Name, modules
and template** and press **Use this experiment's settings as the template**.

## Updates

Open **Settings**, **Name, modules and template**, card **Updates**.

With **Check for new versions** on, the server asks GitHub once a day for the
latest release and compares it with the version that is running. The request
says nothing about your installation. Nothing is downloaded and nothing is
installed. **Check now** asks at once.

On a network without a way out, the page says it could not check. That is
normal. Switch the check off to stop it asking.

Installing a new version is done by hand, on the DAQ computer, between runs
and never during one. The [installation guide](installation.md#7-updating-an-installation)
gives the commands. Make a backup first.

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
  this experiment ([the installation guide](installation.md#4-running-it)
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
the DAQ computer ([Running it](installation.md#4-running-it)). The one thing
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
