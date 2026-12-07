# Using WebDAQ from a script

Everything the pages do, they do by asking the DAQ server over HTTP, and a
script can ask the same questions: an analysis job that wants the run list, a
slow-control system that writes a note into the running run, a cron job that
watches the beam current. This page says how a script gets in, and which
addresses are most useful to it.

The server listens on port 5001 unless it was started with another
(`http://<DAQ computer>:5001`). Answers are JSON. A refusal carries a `message`
written for a person, and usually a `code` for a program.

---

## 1. An API token instead of a password

A script should not hold a person's password. It gets an **API token**: a long
random string that acts as the account that made it, with a role of its own,
and that can be taken away without touching anything else.

**Making one.** Settings → My account → API tokens: fill in the form there and create it.

| Field | What it means |
|-------|---------------|
| Name | What will use it, for example `night-shift monitor`. It is what the audit trail shows. |
| Role | *Viewer* reads. *Operator* also acts: starts and stops runs, writes notes, changes settings. Never more than your own role, and never administrator. |
| Only reads | Shown once *Operator* is chosen: an operator token that still changes nothing. |
| Expires | After a year unless you choose otherwise. *Never* has to be chosen on purpose. |

The token is shown **once**. Copy it then; the server keeps only a fingerprint
of it and cannot show it again. If it is lost, revoke it and make another.

From a terminal on the DAQ computer (no login needed there):

```
python server/scripts/users.py token create ana "night-shift monitor" --role viewer
python server/scripts/users.py token list
python server/scripts/users.py token revoke ana "night-shift monitor"
```

(`python scripts/standalone.py users token ...` does the same on an installation
set up with `standalone.py`.)

**Using it.** Send it with every request:

```
Authorization: Bearer wdq_3f9c1e0a7b2d_…
```

Keep it out of the script itself: read it from an environment variable or from
a file only the script's account can read.

**When it stops working.** At once when it is revoked (by you, or by an
administrator under Settings → Users), on its expiry date, and when your
account is deactivated, removed, or given a lower role than the token has.
Changing your password does not end it.

**What a token can never do**, whatever its role: make or revoke tokens, change
a password, manage accounts, change the installation's settings, open another
experiment, make or download backups, read
the server log or stop the server. Those need a person, logged in; the answer
is `403` with the code `token_not_allowed`.

**Answers you may get**

| Status | `code` | Meaning |
|--------|--------|---------|
| 401 | `token_invalid` | Not a token of this installation (mistyped, or cut short). |
| 401 | `token_revoked`, `token_expired` | It was taken away, or its date has passed. |
| 401 | `token_owner`, `token_role` | Its account is deactivated or gone, or no longer has the token's role. |
| 403 | `read_only` | The token only reads, and this would change something. |
| 403 | `token_not_allowed` | Not for tokens at all (see above). |
| 429 | `token_throttled` | Too many wrong tokens from this address; wait as long as `Retry-After` says. |

---

## 2. Two examples: read the run list, push a note

### Python

Nothing but the standard library:

```python
import json
import os
import urllib.request

URL = os.environ.get('WEBDAQ_URL', 'http://localhost:5001')
TOKEN = os.environ['WEBDAQ_TOKEN']            # wdq_...


def call(method, path, body=None):
    request = urllib.request.Request(
        URL + path, method=method,
        data=None if body is None else json.dumps(body).encode('utf-8'),
        headers={'Authorization': 'Bearer ' + TOKEN, 'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=10) as answer:
        return json.load(answer)


# Every recorded run, newest first.
runs = call('GET', '/data/runs')['runs']
for run in runs[:5]:
    print(run['run_number'], run['start_time'], run['run_type'], run['accumulated_charge'])

# One line added to the notes of the newest run (needs an operator token).
if runs:
    call('POST', '/experiment/append_run_note',
         {'run_number': runs[0]['run_number'], 'text': 'Cooling water 18.2 C',
          'author': 'slow control'})
```

A refusal raises `urllib.error.HTTPError`; `json.load(error)` gives its
`message` and `code`.

### curl

```sh
export WEBDAQ_URL=http://localhost:5001
export WEBDAQ_TOKEN=wdq_...

curl -s -H "Authorization: Bearer $WEBDAQ_TOKEN" "$WEBDAQ_URL/data/runs"

curl -s -X POST -H "Authorization: Bearer $WEBDAQ_TOKEN" -H "Content-Type: application/json" \
     -d '{"run_number": 412, "text": "Cooling water 18.2 C", "author": "slow control"}' \
     "$WEBDAQ_URL/experiment/append_run_note"
```

Put one of your own runs in place of 412: a run that does not exist answers
404 with `Run not found` (code `run_not_found`).

The note is stamped with the server's time and the author
(`[22 Oct 02:10 slow control] Cooling water 18.2 C`); without `author` it is
the token's account. The audit trail records the request as
*ana via token night-shift monitor*.

---

## 3. The addresses most useful to a script

*Viewer* rows only read, and any token may use them. *Operator* rows change
something: they need an operator token that is not limited to reading.

| Address | Token | What it does |
|---------|-------|--------------|
| `GET /me` | viewer | Who the token is: account, role in this experiment, the token's name and expiry. A good first request. |
| `GET /experiment/run_active` | none needed | `{"running": true, "run": 412}` — open to anyone, for a quick check. |
| `GET /experiment/get_run_status` | viewer | `true` while a run is going. |
| `GET /experiment/get_run_number` | viewer | The number of the running run, or of the next one. |
| `GET /experiment/get_start_time` | viewer | When the running run started. |
| `GET /data/runs` | viewer | Every recorded run, newest first: times, type, target, parameters, charge, flag, notes, what is on disk. |
| `GET /data/runs/<n>` | viewer | One run in full, with its files. |
| `GET /data/runs/<n>/current` | viewer | The beam current recorded during run *n*. |
| `GET /data/runs/<n>/stats` | viewer | The rates and metrics recorded during run *n*. |
| `GET /experiment/get_run_metadata/<n>` | viewer | The logbook record of run *n*. |
| `GET /experiment/stats` | viewer | Live rates per board and channel. |
| `GET /current/data` | viewer | The beam current now. |
| `GET /current/accumulated` | viewer | The charge accumulated in the running run. |
| `GET /experiment/info` | viewer | The experiment's description: title, people, identifier. |
| `GET /logbook/run_summary` | viewer | A Markdown table of runs for an entry: `?runs=12,15-18`, the latest run without. `{"markdown", "runs", "missing"}`. Post it as the `text` of `POST /logbook/entries`. |
| `GET /me/snoozes` | viewer | The warnings this account has hidden for a while, and until when (Unix seconds): `{"hidden": {"fault:stats": 1796629516}}`. |
| `POST /live` | viewer | Several live reads in one request: `{"items": [{"path": "/experiment/stats"}, {"path": "/current/data"}]}`, answered in order as `{"v", "status", "data"}`. Send an answer's `v` back as `have` and, unchanged, it comes back as `{"v", "same": true}`. Only live-data paths (spectra, rates, run state, beam current). |
| `POST /experiment/append_run_note` | operator | Add one line to a run's notes: `{"run_number", "text", "author"}`. |
| `POST /experiment/update_run_flag` | operator | Flag a run: `{"run_number", "flag"}`. |
| `POST /experiment/start_run` | operator | Start a run. A saved run under a number that already has data or a finished record is refused (409, `code: run_exists`) unless the body is `{"overwrite": true}`. |
| `POST /experiment/stop_run` | operator | Stop the running run. |

`<n>` is a run number. The pages use many more addresses (boards, histograms,
calibrations, alerts); they work with a token in the same way, within the
token's role. They are not listed here because they follow the pages and may
change between versions; the ones above are kept stable.

A warning is hidden for the token's account with PUT /me/snoozes/<key> and
`{"minutes": 60}` (1 to 10080), and shown again with DELETE /me/snoozes/<key>.
Keys: `fault:<name>` (a Troubleshoot line, `fault:stats`), `alarm:<rule id>`,
`channel:<board>:<channel>:<kind>`.

**No GET changes anything.** Reading is GET; every address that changes
something takes POST, PUT or DELETE. A script that only reads, a link followed or
a page prefetched cannot set a register or start a measurement by mistake.

## 4. Tuning a board

The set a tuning script needs, kept stable like the table above. `<id>` is the
board's WebDAQ id, `<ch>` a channel number, `<register>` a register's name as
`/digitizer/<id>/registers` lists it (`reg_1080`).

| Method | Address | Token | What it does |
|--------|---------|-------|--------------|
| GET | `/digitizer/boards` | viewer | The boards: id, model, firmware, channels. |
| GET | `/digitizer/<id>/registers` | viewer | Every register of the board's configuration: name, address, value. |
| GET | `/digitizer/<id>/online_registers` | viewer | The registers that may be written while the board acquires. |
| POST | `/digitizer/<id>/setting/<register>` | operator | Set a register: `{"value": 120, "online": true}`. Saved for the next run; with `online`, also written to the board at once, if it may be. The answer says `saved`, `written` and, if not written, `reason`. |
| POST | `/digitizer/channel/<id>/<ch>` | operator | Switch a channel on or off: `{"value": 1}`. Applies at the next run. |
| POST | `/digitizer/polarity/<id>/<ch>` | operator | Input polarity: `{"value": 0}` positive, `1` negative. Applies at the next run. |
| GET | `/histograms/<id>/<ch>` | viewer | The live spectrum (ROOT JSON). |
| POST | `/calib/<id>/<ch>/fit` | viewer | Fit the peak between `{"xmin", "xmax"}` (raw channels) of the live spectrum: `centroid`, `fwhm`, `area`, `chi2_ndf`. The figure of merit of a tuning step. |
| GET | `/experiment/stats` | viewer | Rates, pile-up, lost and saturated per channel. |

Every write is in the audit trail with the token's name. Write online only what
`online_registers` lists; anything else is saved and waits for the next run.

