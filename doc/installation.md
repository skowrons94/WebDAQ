# Installation

Four ways to put WebDAQ on a computer. Pick by what the computer is for.

| Way | For | What you get |
|---|---|---|
| [Windows installer](#windows-the-installer) | a DAQ or office computer with Windows | a service that starts with Windows, a Start menu entry, updates from the page |
| [Linux package](#linux-the-package) | a DAQ computer or server with Linux | a systemd service, the `webdaq` command, updates from the page |
| [Docker](#docker) | trying it, simulated set-ups, instruments reached over the network | one container; no CAEN boards on USB or optical link |
| [From source](#from-source-developers) | developers, and installations with ROOT and the ELOG client | a git checkout you build and update yourself |

The installer and the package contain everything WebDAQ needs, including its
own Python: nothing else has to be installed first, and the computer needs no
internet connection during the installation. They do **not** contain CAEN's
libraries, which the project may not pass on: a new installation runs
simulated boards, the demo mode and Struck boards at once, and CAEN boards
after [one more step](#caen-boards).

If WebDAQ is already installed and you want to know how it runs, go to
[Running it](#running-it).

---

## Windows: the installer

Windows 10 or later, 64-bit. You need to be an administrator of the computer.

1. From the [release page](https://github.com/skowrons94/WebDAQ/releases),
   download `webdaq-<version>-windows-x64-setup.exe` and `SHA256SUMS`.
2. Check the download ([Verifying a release](#verifying-a-release)). The
   installer is not code-signed, so Windows says "unknown publisher" and may
   show "Windows protected your PC": choose **More info**, **Run anyway** once
   the checksum matches.
3. Run it. It asks three things:
   - the **port** of the pages (keep 5001 unless something else uses it);
   - the **folder for experiments** — choose a disk with room for the data;
   - **Reachable from other computers** — leave it unticked to use WebDAQ on
     this computer only. Ticked, other computers on the network can open it,
     and a rule for the port is added to the Windows firewall.
4. Press **Finish** with *Open WebDAQ in the browser* ticked. The first visit
   creates the administrator. From another computer the page also asks for the
   **setup code**, which the last page of the installer shows.
5. Follow the checklist the first page shows ([Getting started](getting-started.md)).

WebDAQ now runs as a service: it starts with Windows, with nobody logged in,
and is started again if it stops. The Start menu, **WebDAQ**, has *Open WebDAQ*,
*Stop* and *Start WebDAQ service*, *Documentation* and *Uninstall*. In a
Command Prompt opened as administrator the command is
`"C:\Program Files\WebDAQ\webdaq.cmd"` — `service status`, `users add <name>`,
`backup create`, `update status`.

**Installing on many computers, without questions:**

```bat
webdaq-v6.1.0-windows-x64-setup.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART ^
    /PORT=5001 /EXPERIMENTS="D:\experiments" /LAN=1 /LOG="C:\webdaq-install.log"
```

`/PORT`, `/EXPERIMENTS`, `/DATA` (default `C:\ProgramData\WebDAQ`) and `/LAN`
(1 = reachable from other computers; default 0) are all optional. What the
set-up did is in `C:\Program Files\WebDAQ\install.log`.

**Upgrading:** run the installer of the newer version over the old one. It
stops the service (a run in progress is closed properly — better to stop it
yourself first), puts the new version next to the old one, and starts the
service again. Accounts, settings, experiments and the choices above are kept.
Or update from the page: [Updating](#updating).

**Without installing:** `webdaq-<version>-windows-x64.zip` is the same program
as an archive. Unpack it anywhere and run `webdaq.bat serve C:\experiments\test --demo`.
It does not start with Windows and does not update itself.

---

## Linux: the package

A 64-bit Linux with systemd and glibc 2.28 or later (RHEL, Alma or Rocky 8 and
later, Debian 10 and later, Ubuntu 20.04 and later). You need `sudo`.

1. From the [release page](https://github.com/skowrons94/WebDAQ/releases),
   download `webdaq-<version>-linux-x86_64.tar.gz` and `SHA256SUMS` into one
   folder.
2. Check the download: `sha256sum -c --ignore-missing SHA256SUMS`
   ([Verifying a release](#verifying-a-release)).
3. Unpack it: `tar -xzf webdaq-<version>-linux-x86_64.tar.gz`
4. Install it: `sudo ./webdaq-<version>/install.sh`
   Add `--lan` to make it reachable from other computers, `--port 8080` for
   another port, `--experiments /data/experiments` to keep experiments on
   another disk. `./install.sh --help` lists everything.
5. Open the address it prints (`http://localhost:5001`) on that computer. The
   first visit creates the administrator. From another computer the page also
   asks for the **setup code**, which the installer printed.
6. Follow the checklist the first page shows ([Getting started](getting-started.md)).

Steps 1 to 4 as one script, which downloads, checks the checksum and installs
— download it, read it, then run it:

```bash
curl -fLO https://github.com/skowrons94/WebDAQ/releases/latest/download/get-webdaq.sh
less get-webdaq.sh
sh get-webdaq.sh              # or: sh get-webdaq.sh v6.1.0 --lan
```

WebDAQ now runs as the systemd service `webdaq`, as an account of its own
(`webdaq`, no login), and starts with the computer. The command is `webdaq`:
`webdaq service status`, `sudo webdaq service stop`, `sudo webdaq users add <name>`,
`webdaq update status`. Its log is `journalctl -u webdaq` and `server.log` in
the experiment's folder.

- **A firewall** on the computer is not changed. With `--lan`, open the port
  yourself, for example `sudo firewall-cmd --add-port=5001/tcp --permanent && sudo firewall-cmd --reload`.
- **Serial instruments** (a picoammeter on USB): the account `webdaq` is put in
  the group `dialout` where there is one.
- **Upgrading:** unpack the newer release and run its `install.sh` the same
  way, with no options: it keeps the port, the folders and the `--lan` choice.
  Or update from the page: [Updating](#updating).
- There is no `.deb` or `.rpm`: the archive carries its own Python and binary
  packages and works the same on both families, which a package for each
  would only repeat.

---

## Docker

For trying WebDAQ, for simulated set-ups, and for instruments reached over the
network (Struck SIS3316, a TetrAMM). CAEN boards on USB or optical link need
the installer or the package instead.

1. Install Docker with the compose plug-in.
2. Get `docker-compose.yml` from the repository (or clone it).
3. To use a released image instead of building one, set in `docker-compose.yml`:
   `image: ghcr.io/skowrons94/webdaq:<version>` and remove the `build:` block.
4. Start it: `docker compose up -d` (with `--build` when building from a clone).
5. `docker compose logs webdaq` shows the **setup code** of a new installation.
6. Open `http://localhost:5001` and create the administrator with that code.

The accounts and the experiments are on named volumes and survive a new image.
**Updating** is pulling the image of the new version and `docker compose up -d`;
the Updates page says which. More, including a folder of the computer as the
experiment: [Running it](#running-it).

---

## From source (developers)

A git checkout that you build. This is the way to work on WebDAQ, and the one
that gives ROOT (the conversion of runs to ROOT files) and the PSI ELOG
client, which only conda provides.

**With conda, on Linux or macOS** — everything, including the CAEN module
built against CAEN's libraries when they are installed:

1. `git clone --recurse-submodules https://github.com/skowrons94/WebDAQ.git && cd WebDAQ`
2. `./install.sh` — it installs the build tools and Miniforge if missing,
   creates the `webdaq` environment, builds RUReader and the `caendaq` module,
   builds the web interface and adds the `LunaDAQ` launcher to `~/.bashrc`.
   It is safe to run again after every update.
3. Open a new terminal, then `LunaDAQ start`
   ([For development](#for-development)).

**Without conda, on any system** — Python 3.10 or later and, to build the
pages, Node.js 20:

1. `git clone --recurse-submodules https://github.com/skowrons94/WebDAQ.git && cd WebDAQ`
2. `python scripts/standalone.py setup` (Windows: `webdaq setup`) — a `.venv`,
   the server's packages, the acquisition modules that can be built, the pages.
3. `python scripts/standalone.py serve <working directory> --demo` and open
   `http://localhost:5001`.
4. To start it with the computer:
   `python scripts/standalone.py service install <working directory>`
   ([Running it](#running-it)).

**Updating a checkout** is git, and the Updates page shows the same commands:

```bash
git fetch --tags && git checkout <tag>        # or: git pull
git submodule update --init --recursive
./install.sh                                  # or: python scripts/standalone.py setup
LunaDAQ restart                               # or restart the service
```

The tests: `cd server && ./tests/run_tests.sh`, and in `frontend/`
`npx tsc --noEmit -p . && npx vitest run -c tests/unit/vitest.config.mts`.

### What a computer built from source needs

| | |
|---|---|
| **Operating system** | Linux for a DAQ machine; macOS works for development. |
| **CAEN libraries** | CAENVMElib, CAENComm and CAENDigitizer, for real hardware. Without them WebDAQ still runs in test mode with simulated boards. |
| **Build tools** | `git`, `cmake`, `make`, a C++ compiler, `curl`. The installer puts them in place on a fresh machine. |
| **conda** | Miniforge, installed by the installer if no conda is present. Everything lives in an environment called `webdaq` (`luna` on an older installation). |
| **ROOT** | Comes from the `webdaq` environment. It is needed for the offline converter (runs to ROOT files); the spectra are drawn without it too. |

A DAQ computer needs no Docker: acquisition happens inside the server process
through CaenDAQ. (There is a container image for trying WebDAQ and for
simulated or network-only set-ups; see [Docker](#docker).)

```{note}
Versions before 4.0 ran acquisition as XDAQ inside a Docker container, with a
separate spy server on port 6060. If a procedure tells you to start a container
or to check port 6060, it predates 4.0 and does not apply.
```


**The API address is baked into the Next.js interface at build time** (the
launcher's two-process set-up only). `frontend/.env` holds
`NEXT_PUBLIC_API_URL`; if the DAQ server is reached from other machines, set
it to an address they can resolve — not `127.0.0.1` — and run `npm run build`
in `frontend/` again. Forgetting the rebuild is the most common mistake there:
the interface loads and then fails every request. An installation that runs as
one process has no such address.

---

## What is where

An installation made by the installer or the package keeps the program and the
data apart. Nothing is ever written into the program folder while WebDAQ runs.

| | Windows | Linux |
|---|---|---|
| The program | `C:\Program Files\WebDAQ` | `/opt/webdaq` |
| … one folder per installed version | `…\versions\<version>` | `…/versions/<version>` |
| … the version in use | `…\current` (a junction) | `…/current` (a link) |
| … what was built on this computer (the CAEN module) | `…\local` | `…/local` |
| Accounts, settings, the session key (`WEBDAQ_HOME`) | `C:\ProgramData\WebDAQ\home` | `/var/lib/webdaq` |
| Experiments (asked at installation) | `C:\ProgramData\WebDAQ\experiments` | `/var/lib/webdaq/experiments` |
| What the installer was told | `…\webdaq.json` | `…/webdaq.json` |
| The service | the task **WebDAQ** in the Task Scheduler, run as SYSTEM | the unit `webdaq.service`, run as `webdaq` |

Each version carries its own Python and packages, so two versions never share
a file. An update puts the new version next to the old one and re-points
`current`; the old one stays for going back.

On Windows the accounts folder can be read by the system and by administrators
only. The experiments folder follows the folder it is in.

---

## CAEN boards

The installer and the package contain the CAEN acquisition module **built
without CAEN's libraries**: it reads simulated boards. The System page says so
under *CAEN acquisition module*. Demo mode, Struck SIS3316 boards and
everything else work as they are. To read real CAEN boards:

1. Install CAEN's libraries on the DAQ computer, from caen.it: **CAENVMELib**,
   **CAENComm** and **CAENDigitizer**, with their headers (and the driver of
   your link: USB, A3818, A4818 …).
2. Install a C++ compiler: on Linux `gcc-c++` (or `g++`) and `make`; on
   Windows the *Build Tools for Visual Studio* with "Desktop development with
   C++".
3. Build the module against them:
   `sudo webdaq caen build` (Windows, in a Command Prompt opened as
   administrator: `"C:\Program Files\WebDAQ\webdaq.cmd" caen build`).
   It needs internet access once, to fetch CMake and pybind11, unless they are
   installed already.
4. Restart the service: `sudo webdaq service stop && sudo webdaq service start`.
5. The System page now reads *Installed, with the CAEN libraries*; add the
   boards under **Settings → Boards** (**Scan for boards** finds them).

The module is built into the installation's `local` folder, outside the
versions, so **an update keeps it**. Build it again after an update whose
release notes say that the CAEN module changed, and after a new Python (the
System page then shows the module as built for simulated boards only again).

*Why it is not included:* the module links against CAEN's proprietary
libraries, which only CAEN may distribute, and it must be built for the
library versions that are on the DAQ computer. A release cannot carry either.
The module that is included is built in the release workflow from the same
source with the vendor part switched off.

---

## Verifying a release

Every release carries `SHA256SUMS`, the SHA-256 checksum of each of its files,
and a GitHub *build provenance attestation*: a signed statement that the files
were built by the project's release workflow from the tagged source.

```bash
# Linux: the files in one folder
sha256sum -c --ignore-missing SHA256SUMS
```

```bat
rem Windows: compare the output with the line of that file in SHA256SUMS
certutil -hashfile webdaq-v6.1.0-windows-x64-setup.exe SHA256
```

```bash
# Who built it, with GitHub's command-line tool (any system):
gh attestation verify webdaq-v6.1.0-windows-x64-setup.exe --repo skowrons94/WebDAQ
```

The checksum shows that the file arrived whole and is the one the release
page lists. A checksum downloaded from the same place as the file does not
show who published the release: that is what the attestation is for.

**What WebDAQ itself checks when it updates** (from the page or with
`webdaq update --from`): the downloaded file against `SHA256SUMS`, fetched over
HTTPS from the repository the installation is set to. It cannot check GitHub's
attestation. Releases are **not signed** with a key of the project yet; the
Updates page says so. The mechanism exists: a release that carries
`SHA256SUMS.sig` is checked against the keys in `server/release_keys.json` of
the installed version, and an installation that has a key there refuses any
release not signed with it (`.github/workflows/release.yml` says how a fork or
the project switches signing on).

The Windows installer is **not code-signed**: that needs a certificate the
project does not have. Download it only from the project's release page, and
check its checksum.

The pages alone, for a checkout without Node.js:
`python scripts/standalone.py pages --from webdaq-pages-<version>.zip --sums SHA256SUMS`.

---

## Updating

How an installation is updated depends on how it was installed. The page
**Settings → Installation → Maintenance** shows the right way for
yours ([Updates](administration.md#updates)).

| Installed with | Updated by |
|---|---|
| the Windows installer, the Linux package | **Install** on the Updates page; or the newer installer or `install.sh` over the old one; or `webdaq update --from <file>` |
| Docker | the image of the new version: `docker pull …`, `docker compose up -d` |
| a git checkout | git, then `./install.sh` or `standalone.py setup` ([From source](#from-source-developers)) |
| the portable archive | unpacking the next one in its place |

Never during a run: every way restarts the DAQ server, and the page refuses
while one is going.

**From a file, on a DAQ computer without internet.** On another computer,
download the release for the DAQ computer and `SHA256SUMS`. Then either upload
both on the Updates page (*Install from a file*), or copy them to the DAQ
computer, into one folder, and run:

```bash
sudo webdaq update --from webdaq-v6.1.0-linux-x86_64.tar.gz     # Windows: webdaq.cmd update --from …zip
webdaq update status
sudo webdaq update --go-back                                    # back to the version before
```

The command checks the file against `SHA256SUMS`, makes a backup of the open
experiment, unpacks the version next to the one in use, restarts the service
and reports whether the new version came up. If it did not, the version
before is running again.

The database of an experiment and the accounts are brought to the new
version's layout when the server starts; there is nothing to migrate by hand.
`migrations/` is part of the program — do not delete it, and do not run
`flask db init`.

---

## Uninstalling

**Windows:** Start menu → WebDAQ → *Uninstall WebDAQ*, or *Apps* in the
Windows settings. It stops and removes the service and the firewall rule and
deletes the program folder. It asks whether to delete the accounts and
settings too; the answer *No* is the default. **The experiments are never
deleted.** Silent: `"C:\Program Files\WebDAQ\uninstall\unins000.exe" /VERYSILENT /SUPPRESSMSGBOXES`
(add `/PURGE=1` to delete the accounts and settings).

**Linux:** `sudo /opt/webdaq/current/uninstall.sh` removes the service, the
`webdaq` command and `/opt/webdaq`. `/var/lib/webdaq` — accounts, settings and
experiments — stays; with `--purge` the accounts and settings go, the
experiments still stay. The account `webdaq` is left (it owns the data):
`sudo userdel webdaq` when the data is gone too.

Installing WebDAQ again finds what was kept, as it was.

---

## The working directory

**The working directory is the experiment.** Everything the server reads and
writes is relative to the directory it was started in: `conf/` (board
configurations, the histogram dashboard, credentials), `calib/`, `data/` and the
`app.db` database. Two working directories are two independent experiments that
share one installation.

You do not have to create any of it by hand. The first launch creates the
directories and brings the database schema up, so an empty directory is a valid
starting point for a new campaign.

### Accounts

Accounts belong to the installation, not to a working directory: whoever can
log in for one experiment can log in for the next. There is no built-in
account. The first time the page is opened it asks you to create the
**administrator**, who then adds everyone else under *Settings → Users*.

| Role | May |
|------|-----|
| Viewer | see everything, change nothing — for a colleague following a run |
| Operator | run the experiment: start and stop runs, change settings |
| Administrator | everything an operator may, and manage the accounts |

- Creating the administrator from the DAQ computer itself needs nothing more.
  From another computer the page also asks for a **setup code**, so that the
  first visitor on the network cannot claim a new installation: it is printed
  in the DAQ server log (`server.log` in the working directory) and stored in
  `server/instance/setup.code`.
- Without a browser, or when the administrator password is lost, use the
  terminal — it does not disturb a running acquisition:

  ```bash
  lunadaq users list
  lunadaq users add <name> [--role viewer|operator|admin]
  lunadaq users passwd <name>
  ```

- Changing or resetting a password, deactivating or removing an account ends
  the sessions that account had open. The installation cannot be left without
  an active administrator.
- The accounts (`accounts.db`) and the key that signs the sessions
  (`secret.key`) are in `server/instance/`; set `WEBDAQ_HOME` to keep them
  somewhere else. Keep that directory private; the accounts are copied to its
  `backups/` every day (see *Backups* below).
- Sessions do not expire by default (a control-room browser stays logged in
  for a campaign). Set `WEBDAQ_SESSION_HOURS` to make them expire.
- **Wrong passwords are slowed down, not locked out.** After 8 wrong passwords
  for one name from one address within 5 minutes, further attempts for that
  name from that address are refused (`429`, with the time to wait) until the
  oldest of them is 5 minutes old. It is counted per name *and* address, so a
  mistyped password in the control room never locks the same account out
  elsewhere, and nothing is ever locked for good. The count is kept in the
  server's memory only: restarting the server clears it (so does a correct
  password), and it is not shared between two servers. It slows guessing
  down; it does not replace a good password — and from outside the
  laboratory network, HTTPS in front of the server. Wrong API tokens are
  slowed down the same way, per address.

#### Keeping an experiment to its members

An installation shared by several groups can say "this experiment is ours".
Under *Settings → Access*, switch on **Only members can open this experiment**
and list who belongs to it, each with a role *in this experiment*: someone can
be an operator here and only a viewer — or nothing — in the experiment next
door. The list is `conf/access.json` in the working directory. It is not part
of the experiment template: the next experiment starts open, with no members.

- While the switch is off (every experiment made before this existed, and
  every new one) nothing changes: every account gets in, with its own role.
  The list is kept but decides nothing.
- While it is on, an account gets in only if it is listed, with the role the
  list gives it. A name can be listed before its account exists; removing an
  account needs nothing done to the lists.
- There are two kinds of administrator:

  | | Decides | Gets into |
  |---|---|---|
  | **Administrator of the installation** (the account's own role) | the accounts, the installation's name, modules and template, the backups — and everything below | every experiment, as administrator, whatever its list says |
  | **Administrator of an experiment** (the role the list gives a member) | who may open that experiment, and everything an operator may in it | that experiment |

  An administrator of an experiment cannot take their own role away (leave
  the list, lower their role, or switch the restriction off): another of its
  administrators, or one of the installation, does that. Restricting an
  experiment is for an administrator of the installation, who can also always
  repair a list that locks everyone out.
- Someone who logs in with a good account that is not on the list sees one
  screen: *"You have an account on this installation, but not access to the
  experiment … Ask …"*, naming the experiment's administrators. They can log
  out and change their own password, nothing else; every other request is
  refused (`403`, code `not_member`).
- If `conf/access.json` is edited by hand into something that cannot be read,
  the experiment is treated as restricted with no members — only
  administrators of the installation get in — until one of them saves the
  list again from the page (the damaged file is kept beside the new one).
  Deleting the file opens the experiment to every account.

### Backups

The server keeps copies of an experiment's records, so that a failed disk or a
mistake does not cost the logbook of a campaign.

**What is saved.** One zip archive holding

- the run database (`app.db`: every run, its labels, notes and parameters),
  copied with SQLite's own backup so that it is consistent even in the middle
  of a run;
- `conf/` and `calib/` in full;
- from each `data/run<N>/` the small record files — `metadata.json`,
  `roi.json`, `current.txt`, `stats.csv` and any other `.json`, `.csv` or
  `.txt` file up to 5 MB;
- `logbook/`: the attachments of the logbook's entries (see below for where
  the automatic archives keep them);
- `manifest.json`: when it was made, by which WebDAQ version, for which
  experiment, what is in it, and a SHA-256 of every file.

**The trends are saved only when asked for.** `metrics.db`, the built-in store
of rates and monitored values, is large and changes every second, and what a
run needs of it is already in the run's `stats.csv` and `current.txt`. Tick
"Include trends" (or `--with-trends`) for an archive that holds it too; see
[Rates and trends](metrics.md).

**What is NOT saved: the raw data.** The data files of the runs (`.caendat`,
`.h5`, `.root`) are never in an archive — they are thousands of times larger
than everything else together. Copy them with whatever the laboratory uses
for its data (rsync to a file server, tape). An archive is what makes those
files an experiment again: which run was what, taken with which settings.

**Where and when.** Archives are written to `backups/` in the working
directory, named `backup-<UTC time>-auto.zip` or `-manual.zip`. The server
makes one when it starts and one a day while it runs; one that would be
identical to the last archive is not written. The newest 7 automatic ones are
kept. An administrator can make one at any time under **Settings → Backups**
("Back up now"), download it there, and remove it; those are kept until
removed. From a terminal, in the working directory (safe during a run):

```bash
lunadaq backup create                        # or: python scripts/standalone.py backup create
lunadaq backup create --without-credentials  # without the logbook/Grafana/Telegram/Zulip settings
lunadaq backup create --with-trends          # with metrics.db (the Stats page's history; can be large)
lunadaq backup list
```

**The logbook's attachments are kept once.** Photographs and files attached
to logbook entries never change once they are there, and a campaign's worth is
soon gigabytes. Seven daily archives each holding all of them would be seven
copies, written again every day. So:

- an **automatic** archive does not hold the attachments. They are kept once,
  next to the archives, in `backups/attachments/` (each file under its
  SHA-256), and the archive's manifest lists which ones belong to it. Each
  day only the attachments added since are copied there. A file is removed
  from that folder when no archive that is kept names it any more;
- a backup made **by hand** ("Back up now", `backup create`) holds everything
  in the one file, attachments included. That is the one to hand to someone
  or to carry to another computer.

Copy `backups/` as a whole (the `rsync` line below does) and every archive in
it can be restored. An automatic archive copied on its own restores everything
except the attachments: `restore` then refuses and says so, and
`restore --without-attachments` restores the rest. `verify` checks the
attachments next to an archive as well.

An archive normally contains the passwords and tokens stored in `conf/`; it is
written readable by its owner only, and only administrators can list or
download archives. Use `--without-credentials` (or "Leave out the passwords"
on the page) for one that is handed to someone else.

On the same schedule the accounts database, the list of experiments and the
installation's own settings (`site.json`, the logo) are copied to `backups/` in the
installation directory (`server/instance/`, or `WEBDAQ_HOME`), newest 7 kept.
To get the accounts back, stop the server and copy the newest
`accounts-<time>.db` over `accounts.db`. The session key (`secret.key`) is
not copied: without it everybody simply logs in again.

**Keep them off the DAQ computer.** `backups/` is on the same disk as the
experiment, so on its own it protects against a mistake, not against a dead
disk. Copy it elsewhere regularly, for instance from cron on the file server:

```bash
rsync -a daq-pc:/path/to/experiment/backups/ /srv/daq-backups/experiment/
```

or download archives from the page. They are a few megabytes each (a backup
made by hand is as large as the logbook's attachments make it).

**Restoring.** From a terminal, into a directory that does not exist yet (or
is empty) — never over an experiment, so a restore cannot overwrite anything.
This is also how an experiment is moved to another computer:

```bash
lunadaq backup verify  backup-20260301T080000Z-auto.zip    # checks every checksum
lunadaq backup restore backup-20260301T080000Z-auto.zip /data/experiment-restored
lunadaq backup restore <archive> <new directory> --without-attachments   # an automatic archive without its attachments folder
```

The archive is checked against its manifest first; one that is damaged or was
altered is refused and nothing is written. The restored experiment is marked
as not running. Then copy the raw data into its `data/run<N>/` directories
and start the server in the new directory. If the archive was made without
credentials, enter the logbook and notification settings again under Settings.

### Making it yours

Nothing about one laboratory is built into the program: no instrument address,
no server name. What a laboratory sets is in three places, all in the pages.

**For the installation** — *Settings → Installation*
(administrators; stored in `server/instance/site.json`):

- **Name**: what the header, the browser tab and the login page call the
  program (`WebDAQ` until you choose one). It also signs a drafted logbook
  entry and a test notification.
- **Laboratory or institute** (optional): shown under the name on the login
  page, and named as the publisher of a run packaged for a data repository
  (`ro-crate-metadata.json`) and in each run's `metadata.json`.
- **Logo and colour**: an image shown next to the name — PNG, JPEG, GIF, WebP
  or SVG, at most 512 kB, stored as `site-logo.<type>` next to `site.json` —
  and the colour of links and buttons (`#rrggbb`). The logo is on the login
  page, so anybody who can reach the server can fetch it. What is stored is
  decided by the file's content, not its name. An SVG is accepted only when it
  is a plain drawing: one with scripts, event handlers, styles, links, other
  documents or embedded images is refused with the reason (nothing is
  "cleaned" silently), and the logo is served with a policy under which a
  browser runs nothing from it.
- **Dates and times**: the time zone the pages show — each person's own (the
  default), UTC, or one zone for everybody such as `Europe/Rome` — and the
  order of a date (the browser's, `2026-10-22 15:45`, `22/10/2026 15:45`, or
  `10/22/2026 3:45 PM`). This changes only what is *shown*. See
  [Run data](run-data.md#times) for what is stored and exported.
- **Modules**: Monitoring (Graphite, Grafana), the ELOG logbook, Struck SIS3316
  boards, online coincidences, Analysis, the Tuner. A module that is switched
  off is not offered anywhere in the pages. Nothing it stored is removed.
- **What a new experiment starts with**: set up one experiment the way your
  set-up is (the current module and its address, the monitoring server, the
  logbook, the notification channels, the run types and parameters, the alert
  rules), then press *Save this experiment as the template*. Every
  experiment started in a new working directory then begins with those
  settings. The boards, the run number, the calibrations, the dashboard layout
  and the accumulated charge are never part of it, and an experiment that
  already has its own settings keeps them.

**For an experiment** — in its working directory's `conf/`:

- *Settings → Run types and parameters*: the kinds of run the experiment tells
  apart, and what it records with each run (see
  [Run data](run-data.md#run-parameters)).
- *Settings → Current module*: a TetrAMM, an RBD 9103, a value monitored in
  Graphite, or **None** for a set-up that measures no beam current — runs are
  then taken without a current log and the pages show no current. A new
  experiment starts with None unless the template says otherwise.
- *Settings → Monitoring*, *External logbook (ELOG)*, *Notifications*: the servers and
  channels, where those modules are in use.
- *Stats*: the metrics to monitor, and which of them are **pinned** to the top
  of the page — no accelerator's readings are built in. They are part of the
  template (see [Monitoring](monitoring-and-alerts.md#2-the-stats-page)).
- The conda environment `install.sh` makes is called `webdaq` unless
  `WEBDAQ_CONDA_ENV` names another. An older installation keeps its `luna`
  environment as long as there is no `webdaq` one. Set the variable before
  `./install.sh` and wherever `lunadaq` is started
  (`~/.bashrc`). Settings read from the environment have
  `WEBDAQ_` names; the older `LUNA_…` and `LUNADAQ_…` ones still work.

**Upgrading an installation that relied on the old built-in addresses:** an
experiment that never saved its own Grafana address used `lunaserver:3000`,
and the server detection always tried `lunaserver`. Neither is assumed any
more: enter the address once under *Settings → Monitoring*, then save the
template so new experiments have it. Existing working directories keep the
current-module settings they have.

**Upgrading an installation from before the program was made for any
laboratory** — nothing an experiment already has is changed without being
asked:

- *Run parameters.* An experiment that has runs and never chose its run
  parameters keeps the terminal voltage and the probe voltage (this is written
  to `conf/run_fields.json` the first time the server opens it). A new
  experiment starts with none; the setup guide offers ready-made sets, among
  them *Electrostatic accelerator* with those two.
- *Metric prefix.* An experiment that publishes its counting rates under
  `ancillary.rates` goes on doing so, so its trends continue. A new experiment
  uses `daq.rates`. Either can be changed under *Settings → Monitoring*.
- *Name.* An installation that never set its name was shown as `LUNADAQ` and
  is now shown as `WebDAQ`: type the name you want under *Settings →
  Installation*.
- *Run times.* They are stored as before (the DAQ computer's local time); what
  the pages receive and what is exported now carries the offset from UTC.

**Upgrading an installation that had the `luna` account:** it is taken over as
an administrator, with the password it had, so you can still log in. That
password is published with the source code — the page reminds you to change
it until you do.

---

## Running it

**The DAQ server runs as a service.** It starts with the computer, with nobody
logged in, and is started again by itself if it fails. The web pages neither
start nor stop it: they show whether it answers, and wait for it when it does
not. Everything about its running is done on the DAQ computer, with one
command that has the same words on Linux and on Windows.

### As a service

```bash
python scripts/standalone.py service install <working directory> [--test] [--port N] [--user NAME]
python scripts/standalone.py service start
python scripts/standalone.py service status
python scripts/standalone.py service logs [-f] [--lines 50]
python scripts/standalone.py service restart
python scripts/standalone.py service stop        # a clean stop: the run is closed first
python scripts/standalone.py service uninstall   # the working directory and the accounts stay
```

On Windows the same, as `webdaq service …` in a Command Prompt opened with *Run
as administrator*. Then open `http://<the computer>:5001`.

| Command | What it does |
|---|---|
| `service install <dir>` | Installs the service for the experiment in `<dir>` (created if missing) and enables it: from now on it starts with the computer. `--test`: simulated hardware. `--port N`. `--pin`: this experiment only (see *More than one experiment*). `--no-watchdog`: see below. To change any of these, install again. |
| `service start` | Starts it now and waits until the server answers. |
| `service status` | Says whether it is installed, whether the server runs and since when, in which experiment directory and on which port, how the last server ended and how often it was started again. Exit code 0 when it runs, 3 when not. |
| `service logs` | The end of the server's log (`<working directory>/server.log`); `-f` keeps showing what is added. |
| `service restart` | A clean stop, then a start. |
| `service stop` | Asks the server to stop cleanly — a run in progress is closed first — and leaves it stopped until `service start` or the next start of the computer. |
| `service uninstall` | Stops it and removes the service. Nothing of the experiment or the accounts is touched. (`service remove` is the same.) |

```text
$ python scripts/standalone.py service status
  + Service: installed (/etc/systemd/system/webdaq.service; it starts with the computer)
  + Server: running since 2026-12-01 08:03:11 (6 h)
  · Experiment directory: /data/experiments/2026-12C
  · Port: 5001  (http://localhost:5001)
  · Last exit: 2026-12-01 08:03:05, ended unexpectedly (exit code -9)
  · Started again 1 time(s) since 2026-11-28 17:40:02
```

**What keeps it running.** The service does not run the server directly but a
small supervisor (`scripts/webdaq_deploy.py supervise`), the same on every
system, which runs the server and looks after three things:

- *A server that ends badly* — a crash, the process ended from outside — is
  started again after five seconds. If it keeps failing straight away the
  pause grows, up to a minute, so a server that cannot start does not spin.
- *A restart that was asked for* — an administrator pressed **Restart server**
  on the System page, or opened another experiment — is done at once.
- *A server that hangs* — still there, but answering nothing — is ended and
  started again. The supervisor asks the server every 15 seconds whether it
  answers (`GET /healthz`, which says nothing but "ok"); after two minutes
  without any answer it ends the server. Nothing counts during the first five
  minutes after a start. `WEBDAQ_WATCHDOG_MINUTES` and
  `WEBDAQ_WATCHDOG_GRACE_MINUTES` change the two times;
  `service install … --no-watchdog` (or `WEBDAQ_WATCHDOG=off`) switches it off.

A server that was *stopped on purpose* (`service stop`, the stop command,
Ctrl+C) exits with code 0 and stays stopped. A run that was open when a server
was killed, hung or lost power is closed by the next server at its start: it
gets the time of its last data as its end, and the run number moves on.

**What the pages show.** The dot at the top right (and on the login page) says
*DAQ server connected*; it turns red with a count when the server's own checks
found a problem, and leads to the **System** page. When the server does not
answer, every open page gives way to one message — *The DAQ server is not
answering. If it runs as a service it restarts by itself — this page
reconnects automatically* — with a countdown to the next try and, folded away,
these commands. Nobody is logged out, and the page carries on by itself when
the server is back. An administrator of the installation can **restart** the
server from the System page (during a run only after confirming: the run is
closed properly first); that is offered where the server runs under the
supervisor, which is every way of starting it described here except
`python server/main.py` by hand.

The service runs `<environment's python> scripts/webdaq_deploy.py supervise
--as service -X utf8 server/main.py --default-dir <working directory>`; its
log is the server's own, `<working directory>/server.log`.
`--name` gives the service another name, for a second installation on one
computer. Environment variables are not part of a service: `WEBDAQ_HOME`,
`WEBDAQ_UI_DIR`, `WEBDAQ_HOST`, `WEBDAQ_BEHIND_PROXY` and the watchdog's are
copied into the systemd unit if they are set when it is installed; on Windows
set them for the whole system (`setx /M`).

*Linux (systemd).* Root is not needed. The unit is made from `scripts/webdaq.service` with this
installation's paths. Run with `sudo`, it is a system unit
(`/etc/systemd/system/webdaq.service`) that runs the server as the account
that called sudo, or as `--user NAME`, and starts with the computer. Run
without, it is a unit of your own systemd (`~/.config/systemd/user/`), which
starts when you log in **and stops when your last session ends** — logging out
of the SSH session that installed it would end a run. To keep it running, and
to start it with the computer, an administrator runs `sudo loginctl
enable-linger <account>` once; or install it as a system unit. Under `sudo`
the environment is reset: to keep `WEBDAQ_HOME` and the like in the unit, pass
them through (`sudo --preserve-env=WEBDAQ_HOME,WEBDAQ_PORT …`). `service install --print` only shows
the unit and the commands; where systemd is not there, or refuses, the command
says exactly what to write and run by hand. Stopping goes through `systemctl
stop`: its SIGTERM goes to the supervisor, which passes it to the server, and
the server takes it as Ctrl+C. `journalctl -u webdaq` (`--user` for a unit of
your own) has what the supervisor and the server printed.


*Windows (Task Scheduler).* The service is a scheduled task named `WebDAQ`,
installed and controlled from a Command Prompt opened with *Run as
administrator* (`webdaq service install C:\experiments\run1`). The Task
Scheduler is part of Windows; nothing else is installed.

- **Account.** The task runs as the SYSTEM account unless `--user NAME` names
  another. SYSTEM starts at boot with nobody logged in and has no password to
  store or to expire — a task under a person's account stops starting,
  silently, the day that password changes. What follows from it: the runs,
  `server.log`, and the accounts and session key in `server\instance\` are
  written by SYSTEM and take the permissions of the folder they are in.
  Administrators can always read them; other accounts only where the folder
  lets them, so put the working directory where the people who analyse the
  data may read. SYSTEM reaches the network as the computer, not as a person:
  for a working directory on a network share use `--user NAME` (Windows then
  asks for that account's password once; WebDAQ never sees or stores it).
  And git does not answer SYSTEM about a checkout that belongs to someone
  else, so the version recorded with each run would be `unknown`: once, as
  administrator, `git config --system --add safe.directory C:/path/to/WebDAQ`.
- **Stopping.** `webdaq service stop` (and `webdaq stop`) asks the server to
  stop cleanly with the control token — which is in the installation
  directory, not in anyone's profile, exactly so that the administrator finds
  the one the SYSTEM-run server wrote — and only then ends the task. *End* in
  the Task Scheduler's own window ends the process without closing the run.
- **Restart.** The task runs the supervisor, as on every system: a server
  that ends with an error, is ended from outside or stops answering is started
  again within seconds, as often as needed; the start closes the run that was
  open. A clean stop is left stopped. Should the supervisor itself fail, the
  Task Scheduler starts the task again after one minute.
- **Settings of the task.** No time limit (the default would end it after 72
  hours), normal priority (tasks default to below normal), not stopped on
  battery power, one instance at a time, started 30 seconds after boot.
- **Shutting Windows down** with the service running has not been confirmed to
  be a clean stop:
  stop the service first, or let the next start close the run.


*macOS.* Not supported yet: `service` says so. Use `serve` ([In a terminal](#in-a-terminal-trying-it-or-a-computer-that-is-not-a-daq-computer-yet)) and
`stop`.

*In a container.* `docker compose up -d` ([In a container](#in-a-container)): the container is the
service. `restart: unless-stopped` starts it with the computer, and inside it
the server runs under the same supervisor.

### In a terminal: trying it, or a computer that is not a DAQ computer yet

```bash
python scripts/standalone.py serve <working directory> [--test] [--port N]     # Windows: webdaq serve …
```

The server runs in that window, under the same supervisor: it is started again
if it fails or hangs, and can be restarted from the System page. But it ends
when the window is closed or the person who started it logs out, and it does
not start with the computer — so the System page shows *How the server runs* in
amber, with the command that installs the service. Ctrl+C in the window stops
it cleanly.

On Linux with the conda installation, `lunadaq serve <working directory>` does
the same in the background (it survives the terminal being closed, not a
restart of the computer; `lunadaq stop` stops it), and builds the pages first
if they are not built:

```bash
lunadaq serve /data/experiments/2026-12C --test     # --test: simulated hardware
# open http://<the computer>:5001
lunadaq status
lunadaq stop       # refused while a run is going: stop the run first, or add --force
```

### For development

The pages can also be served by the Next.js server (`npm run dev` or `npm run
start` in `frontend/`, port 3000) talking to a DAQ server on port 5001
(`NEXT_PUBLIC_API_URL`). `lunadaq` starts both, the DAQ server under the
supervisor as above:

```bash
lunadaq start <working directory> [--test]   # both in the background (the directory can be left out once an experiment was opened)
lunadaq run <working directory> [--test]     # the frontend in this terminal instead (tmux, debugging)
lunadaq backend <working directory>          # only the DAQ server, in this terminal
lunadaq restart                              # stop both, start them again in the same experiment
lunadaq logs                                 # follow the frontend's log
```

The Next.js server does not start or stop the DAQ server. `lunadaq stop` only
ever stops processes that look like ours — an unrelated program on port 3000
is reported and left alone.

By hand, with nothing around it:

```bash
python server/main.py --dir <working directory> [--test] [--port 5001] [--host 127.0.0.1]
```

That works on any system and is what a developer runs under a debugger. Nothing
starts such a server again, so the System page shows it in amber and does not
offer **Restart server**.

### More than one experiment

One server works in one experiment at a time: its working directory. The
installation keeps a list of the experiments it knows (`experiments.json` in
the installation directory), and an administrator manages it under
*Settings → Experiments*: make a new one from the laboratory's template, put an
existing folder on the list, archive one (nothing is ever deleted from there),
and **open** another. The experiments found in the folder for new experiments
that are not on the list yet are offered there with their runs and dates, each
with **Add**; none is added by itself. The name of the open experiment is shown in the header.

Opening another experiment restarts the DAQ server in it: the server stops
cleanly and is started again in the other directory, which takes some seconds.
It is refused while a run is going. Nobody is logged out — accounts and
sessions belong to the installation, not to an experiment — and every open page
waits and loads afresh when the server is back.

Whether the page can do this depends on how the server was started:

| Started with | Where it starts | Can the page open another? |
|--------------|-----------------|----------------------------|
| `main.py --dir X` | always `X` | No: the server is pinned to `X`, and the page says so. |
| `main.py --open X` (what `lunadaq serve X` and `standalone.py serve X` run) | `X`, which is remembered | Yes. |
| `main.py --default-dir X` (the systemd unit, the Windows task, the container) | the experiment opened last; `X` where there is none yet | Yes. |

`serve <dir> --pin` and `service install <dir> --pin` use `--dir`, for a
computer that must stay on one experiment. The server exits asking its
supervisor to start it again, which it does at once in the experiment chosen.
A server started by hand with `python server/main.py --open X` replaces itself
on Linux; on Windows it cannot be switched. If the
experiment opened last is not there at a start (a disk that is not mounted),
the server starts in `X` and says so in its log. A run database set with
`DATABASE_URL` does not follow the directory, so switching is off there too.

- The working directory is created if it does not exist; its log is
  `<working directory>/server.log`. `service logs` shows its end; so does the
  System page (*Recent warnings and errors → Details → Show the end of the
  server log*, for operators).
- `WEBDAQ_UI_DIR` points at the built pages if they are not in `frontend/out/`
  (for a packaged installation); `WEBDAQ_HOME` at the accounts and the session
  key; `WEBDAQ_PORT` and `WEBDAQ_HOST` do what the options do.
- **Stopping it.** `service stop`, Ctrl+C in its window, the stop command
  below or `lunadaq stop`: all of them close a run in progress properly, and
  the server then stays stopped. It is not stopped from a page. On Windows, closing the console window does too, but Windows gives
  it only a few seconds; ending the process from the Task Manager does not. A
  run left open that way — or by a power cut — is closed at the next start: it
  gets the time of its last data as its end, and the run number moves on.
- **The stop command**, for a script, a service manager or another terminal:

  ```bash
  python scripts/standalone.py stop [--port 5001]      # Windows: webdaq stop
  ```

  It asks the server to stop the way Ctrl+C would, waits until its port is
  free (60 s; `--timeout`), and says what happened. Its exit code is 0 when
  the server stopped, 1 when none was running, 2 when it could not be asked
  and 3 when it did not stop in time. It needs no account: at start the server
  writes a random *control token* to `control-<port>.token` in the
  installation directory (`server/instance/`, or `WEBDAQ_HOME`), readable only
  by the account it runs as, and removes it when it exits. The server accepts
  a stop without a session only from this computer's own address, not through
  a proxy, and only with that token — so the command works for the account
  that runs the server and for an administrator, and for nobody else. Whoever
  can read the file could already end the process; the token only makes the
  stop a clean one. A server that listens on one address only
  (`--host 192.168.1.5`) writes that address next to the token
  (`control-<port>.address`), and the command asks it there.
  `lunadaq stop` uses this command first and falls back to signals.
- **From outside the laboratory network**, put a web server that speaks HTTPS
  in front of it and let the DAQ server listen on this computer only;
  passwords and sessions otherwise cross the network in clear. Tell the DAQ
  server it is behind one with `WEBDAQ_BEHIND_PROXY=1`: every visitor then
  arrives from this computer's own address, and without that setting the
  first-run setup would take all of them for someone sitting at it.

  ```nginx
  server {
      listen 443 ssl;
      server_name daq.example.org;
      # ssl_certificate …; ssl_certificate_key …;
      location / {
          proxy_pass http://127.0.0.1:5001;
          proxy_set_header Host $host;
          proxy_set_header X-Forwarded-For $remote_addr;
          proxy_read_timeout 120s;
      }
  }
  ```

  ```bash
  WEBDAQ_BEHIND_PROXY=1 python server/main.py --dir <working directory> --host 127.0.0.1
  ```

**Without conda.** The server itself needs only what is in
`server/requirements.txt`:

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r server/requirements.txt
pip install -e server/native/sis3316daq             # Struck SIS3316 backend, pure Python
pip install server/native/caendaq                   # CAEN backend; needs a C++ compiler
```

The spectra, waveforms and PSD maps are drawn without ROOT installed: where
PyROOT is missing the server builds the same plot data itself
(`server/app/utils/hist.py`). conda remains the way to a complete DAQ
computer: it brings ROOT for the RUReader converter (runs to ROOT files), the
ELOG client and the compilers.

**One script for all of it, on any system** — what `install.sh` and `lunadaq`
are on Linux, in plain Python:

```bash
git submodule update --init server/native/caendaq server/native/sis3316daq
python scripts/standalone.py setup                       # .venv/, the modules, the pages
python scripts/standalone.py serve <working directory> --test     # try it, in this terminal
python scripts/standalone.py users add <name>
python scripts/standalone.py check                       # what is and is not in place
python scripts/standalone.py service install <working directory>  # then: run it as a service
python scripts/standalone.py service start
```

### Trying it without hardware: demo mode

```
python scripts/standalone.py serve <a new, empty directory> --demo
```

(`webdaq serve C:\experiments\demo --demo` on Windows, `python server/main.py --dir <directory> --demo`
anywhere.) The experiment in that directory is then in **demo mode**: a simulated board can be added
from the Boards page like a real one, runs start and stop, the spectra fill with peaks on a background
at a rate that follows a simulated beam current, and the statistics have values. The same switch is
under Settings → Demo mode and in the setup guide a new installation opens with ("Just try it").

Demo mode is a property of the experiment directory (`conf/demo.json`), so a demo experiment and a
real one can exist side by side. Every page says "Demo mode — simulated data" while it is on; real and
simulated boards cannot take data together; each run taken this way has `"Simulated": true` in its
`metadata.json`, says so in its RO-Crate and is marked in the run list. Switching demo mode off deletes
nothing and un-marks nothing. The simulated board has two channels (a germanium detector and a
scintillator). The event file of a demo run (`run_<N>_Demo_<id>.wdlm`) holds the very events its
spectra were filled from, in a simple list-mode format that [Adding your own
hardware](hardware-plugins.md) describes with a three-line reader; its header says `"simulated": true`.
(`--test` is the developers' switch: it simulates
every board of any directory and is what the tests use.)


`setup` installs nothing outside the checkout. It builds the pages if Node.js
is installed; otherwise take them from the project's releases
(`webdaq-pages-<version>.zip`), checked before they are unpacked into
`frontend/out/` — see [Verifying a release](#verifying-a-release):

```bash
python scripts/standalone.py pages --from webdaq-pages-v6.1.zip --sums SHA256SUMS
```

**As a service.** Section 4.1: `service install` works the same from this environment.

### In a container

For trying WebDAQ, for simulated set-ups and for instruments reached over the
network:

```bash
git submodule update --init server/native/caendaq server/native/sis3316daq
docker compose up --build -d
docker compose logs webdaq          # a new installation prints its setup code here
```

then open `http://localhost:5001`. The container is the service: it starts
with the computer (`restart: unless-stopped`), `docker compose stop` stops it
cleanly, `docker compose logs webdaq` shows what it printed, and inside it the
server runs under the supervisor described [above](#as-a-service). The experiment is in
`./experiment`, the accounts in the `webdaq-home` volume. The image has no CAEN libraries (they
cannot be redistributed), so CAEN boards are simulated only, and no ROOT, so
runs are not converted to ROOT files in it. A DAQ computer with CAEN boards on
USB or an optical link is installed with `install.sh`.

### On Windows

What it needs: Python 3.10 or later (python.org, with "Add
python.exe to PATH" ticked), Git, Node.js (to build the pages; or unpack the
pages of a release), and — to build the CAEN backend — Microsoft's C++ Build
Tools. Then, in a Command Prompt in the checkout:

```bat
git submodule update --init server\native\caendaq server\native\sis3316daq
webdaq setup
webdaq serve C:\experiments\test --test
```

and, once it works, in a Command Prompt opened with *Run as administrator*:

```bat
webdaq service install C:\experiments\run1
webdaq service start
webdaq service status
```

`webdaq.bat` is `scripts\standalone.py` for a Windows prompt. The first start
makes Windows ask whether to let Python through the firewall: allow it on
private networks, or other computers cannot open the page. The accounts and
the session key are in `server\instance\`; on Windows they are protected by
that folder's permissions, so keep the checkout somewhere only the DAQ account
can read.

The server, the pages and the simulated hardware run on Windows this way. At every change the tests are run on a
Windows machine, and the server is started there and used (first
administrator, login, settings, the pages), also as a scheduled task that is
stopped cleanly in the middle of a simulated run, killed, and restarted from the
page. No DAQ has been run on Windows
with real instruments yet: treat that part as new. Not available there: `lunadaq` and `install.sh` (shell scripts),
and RUReader/ROOT. Real CAEN boards need `caendaq`
built against CAEN's Windows libraries, which has not been tried.

**The same versions everywhere.** `frontend/package-lock.json` is committed and
installed with `npm ci`. The Python side is pinned by the conda environment
you create; `server/requirements.txt` gives minimum versions.

## Without hardware

```bash
python scripts/standalone.py serve <working directory> --test      # or: service install <working directory> --test
```

Test mode (`--test`, or `TEST_FLAG=True` in the environment) fabricates CAEN-style data for simulated boards and simulates the
picoammeter, so the whole chain — readout, data file, spectra, rates, run
metadata — works on a laptop with no digitizers attached.

Set the variable or leave it unset; **never set it to `False`**. Most of the code
reads it as "any value at all means test mode", so `TEST_FLAG=False` puts the
server into test mode while one part of it believes the hardware is real.

---

## Checking the installation

With the server running and a login in hand:

| Check | Where |
|---|---|
| The server answers | The dot at the top right reads *DAQ server connected*; on the DAQ computer, `service status`. |
| It runs as a service | **System → How the server runs** is green and says *as a service*. |
| The boards answer | **Settings → Boards**: each board shows *Connected*. Use **Scan for boards** to find them rather than typing their settings from memory. |
| The acquisition module is installed | **DAQ → Hardware Info** names the CaenDAQ version, and says `hardware` rather than `mock / test mode`. |
| A run works | Take a short run with saving on, then open it in the Logbook: there should be a `.caendat` file and, with a current module configured, a `current.txt`. |
| The converter is installed | **Logbook → the run → Convert** offers options instead of *RUReader is not installed*. |

The server's own log is `server.log` **in the working directory of the
experiment**: `service logs` shows its end, and so does the System page
(**Recent warnings and errors → Details**).

The **System** page shows all of this at once, and more: free disk space and how
long it lasts, the run database, the backups, the clock and the recent errors
of the log, each with what to do about it
([the System page](administration.md#the-system-page)). From a terminal,
`python scripts/standalone.py support-bundle --print --dir <working directory>`
prints the checks that do not need the running server.

---

---

## If the installation itself fails

| Symptom | Usual cause |
|---|---|
| `caendaq` cannot be imported | The module was built into a different environment. Activate the one WebDAQ was installed in (`conda activate webdaq`, or `luna` on an older installation), then `pip install server/native/caendaq`. |
| `No module named flask` when running the tests | The same thing, from the other direction: the shell is not in the `webdaq` environment. |
| Port 5001 or 3000 is in use | `LunaDAQ status` names what holds it; `LunaDAQ stop` clears our own leftovers. A port held by an unrelated program is reported, not killed. |
| The interface loads but every request fails | `NEXT_PUBLIC_API_URL` points somewhere the browser cannot reach, or the frontend was not rebuilt after it changed. |
| An installed WebDAQ: the service does not start | `webdaq service status`, then the end of `server.log` in the experiment's folder; on Windows also `C:\Program Files\WebDAQ\install.log`. `webdaq support-bundle` collects all of it. |
| After an update the old version is running again | The new version did not come up and the server went back by itself. The Updates page says why; the server log of that minute has the error. |
| The boards are listed but never connect | The CAEN libraries are missing, or another process still holds the links — including a WebDAQ backend that did not exit. |

[Troubleshooting](troubleshooting.md) covers what to do once it is installed and
something stops working during a shift.
