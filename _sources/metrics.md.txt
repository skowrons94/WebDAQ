# Rates and trends without a Graphite server

Everything in WebDAQ that is a number over time — the counting rates of the
boards, the beam current, a pressure or a voltage your own scripts read — is a
*metric*: a dotted name, a value and a time.

```
daq.rates.bo_0.ch_3.totalRate   12874    1785191160
tetram.ch0                            1.42e-6  1785191160
lab.vacuum.target_chamber             2.5e-6   1785191160
```

The Stats page shows them, alert rules watch them, and every run copies the
ones you selected into its `stats.csv`.

They have to be kept somewhere. WebDAQ can keep them itself, or use a
[Graphite](https://graphiteapp.org) server if the laboratory has one. This is
chosen in **Settings → Monitoring**, per experiment:

| | Built-in | Graphite server |
|---|---|---|
| What it is | A file, `metrics.db`, in the experiment's directory | A server the laboratory runs |
| To install | Nothing | Graphite (and usually Grafana) |
| A new experiment | uses this | |
| An experiment set up before the choice existed | | keeps using the server it names: nothing changes on upgrade |
| Grafana dashboards and Grafana alert rules | not available (Grafana reads from Graphite) | available |
| WebDAQ's own pages, alerts and run records | the same | the same |

Switching does not move or delete anything: what was kept in one place stays
there and is shown again if you switch back.

---

## 1. The built-in store

### What is kept, and for how long

Three levels of detail, each kept for its own time (the defaults can be changed
in Settings → Monitoring):

| Level | Kept for | Used for |
|---|---|---|
| every value, at most one per second | 3 days | looking at the last shifts |
| one-minute averages | 90 days | looking at a campaign |
| ten-minute averages | 5 years | long-term trends |

A plot is drawn from the finest level that reaches back to where the plot
starts: the last hour shows every value, the last week shows minutes. Values
older than the last level are removed.

How large the file gets depends on how many metrics are written and how often.
Measured (`python server/scripts/metric_store_benchmark.py`), one value stored
costs 27 bytes on disk when it has decimals and 19 when it is a whole number
(a day of 100 metrics: about 220 MB and 160 MB). For **100 metrics written every
second**, with the default periods and values with decimals:

| Level | Values kept | Size |
|---|---|---|
| every value, 3 days | 26 million | about 0.7 GB, reached after 3 days |
| one-minute averages, 90 days | 13 million | about 0.35 GB, reached after 3 months |
| ten-minute averages, 5 years | 26 million | about 0.7 GB, reached after 5 years |

So about 1 GB after three months and 1.75 GB at most, for 100 metrics: 18 MB
for each metric written every second, and it stops growing once each level is
full. One 16-channel board publishes 65 metrics (four rates per channel and
its write rate). A value written every 10 seconds costs a tenth. Settings →
Monitoring shows the estimate for the number of metrics the experiment
actually has, and the size now. If the disk is small, keep every value for
one day instead of three.

The store writes to the disk every five seconds, and about 16 GB a day pass
through the disk for 100 metrics (each write renews one 4 kB page per metric).
That is little next to the data files of a run, and it is why it is not done
every second. Pages do not wait for it: a value can be read the moment it has
arrived.

### Speed

Measured on the development computer (Intel Xeon w5-3423, an SSD), with a day
of values, one a second, for 100 metrics (8.64 million values):

| | |
|---|---|
| Writing | 400 000 values per second (a run with 100 metrics sends 100 per second) |
| Through the Graphite port | 340 000 lines per second received, checked and stored |
| The latest value of one metric (a card) | 0.1 ms |
| The latest value of all 100 | 9 ms |
| The last 30 minutes of one metric (a card's trend line) | 1 ms |
| One metric over the whole day, thinned to 1000 points for a plot | 40 ms |
| One metric over the whole day, every value (86 400 points) | 85 ms |
| All 100 metrics over the whole day, thinned to 1000 points each | 4.5 s |

Run the script on the DAQ computer to have the figures for its disk.

### What can go wrong, and what happens then

* **The server is killed or the computer loses power.** The file stays a valid
  database; at most the last five seconds of values are lost (a run's own
  `stats.csv` and `current.txt` are written separately and lose nothing). On
  the next start it is used as it is.
* **The file is damaged** (a disk fault). The server starts all the same: the
  file is set aside as `metrics.db.damaged-<time>` and a new one is started.
  The runs' own records (`stats.csv`, `current.txt`) are not affected.
* **The disk is full, or another program holds the file.** Values wait in
  memory (up to half a million) and are written when it works again; beyond
  that the newest are dropped and counted. The acquisition is never held up.
* **Something sends far too much** (a script in a tight loop). The same: what
  does not fit is dropped and counted, and at most 20 000 different names are
  accepted. Settings → Monitoring shows what was received and what was not.

Keep `metrics.db` on a local disk. On a network share SQLite's write-ahead log
may not be available; the store then still works, more slowly.

---

## 2. How values get in

### The acquisition and the current module

Nothing to set up. The acquisition sends the counting rates of each board on
the sampling cadence of the run, under the prefix set in Settings → Monitoring:

```
<prefix>.bo_<board id>.writeRate
<prefix>.bo_<board id>.ch_<channel>.totalRate | pileRate | lostRate | satuRate
```

The current module writes every sample (`tetram.ch0` … `tetram.ch3`,
`rbd9103.current`, or the name a plug-in gives).

### The port for Graphite lines

The built-in store listens for Graphite's own line protocol ("Carbon
plaintext"), by default on port 2003 of the DAQ computer:

```
<name> <value> <time in seconds since 1970, or -1 for "now">
```

This is how the acquisition sends its rates, and it means **anything that can
send to Graphite can send to WebDAQ unchanged**: point it at the DAQ computer
and this port.

```bash
echo "lab.vacuum.target_chamber 2.5e-6 -1" | nc 127.0.0.1 2003
```

* The port accepts connections **from the DAQ computer only**. Tick *Also from
  other computers* in Settings → Monitoring to open it to the network. The
  protocol has no password, so do that only on a network you trust.
* **If the port is taken** — a real Graphite server on the same computer uses
  2003 — the server starts normally, Settings → Monitoring says so, and the
  counting rates of the acquisition are not kept until you choose another port
  there (2103, say) or use that Graphite server instead. The port is tried
  again every 20 seconds, so stopping the other program is enough.
* Lines that are not a name, a number and a time are counted and skipped.

### Sending your own values (from any computer, with an API token)

A script on another computer posts its values to the server and says who it
is with an **API token** of the operator role — not with a person's password.
Make one under Settings → My account → API tokens, or with
`python server/scripts/users.py token create <account> "slow control" --role operator`
([the API](api.md) has the details). The token is shown once; the script reads
it from the `WEBDAQ_TOKEN` variable.

```
POST /metrics/push
Authorization: Bearer wdq_…

{"metrics": [{"name": "lab.vacuum.target_chamber", "value": 2.5e-6},
             {"name": "lab.cooling.water_flow", "value": 3.4, "timestamp": 1785191160}]}
```

A value without a timestamp is stamped on arrival. The answer says how many
were taken and why any was not. `doc/examples/send_values.py` is a complete
script: it sends every five seconds and stops with a clear message when its
token is no longer accepted. Plain Graphite lines are accepted too
(`Content-Type: text/plain`).

A token that only reads, or one of the viewer role, is refused here (`403`):
sending values changes something. Revoking the token stops the script without
changing anybody's password. (A session from `POST /login` is accepted as
well, as for every address; it ends after a limited time and needs a password
in the script, which is why a token is the way to do this.)

The values go where the experiment keeps its metrics: the built-in store, or
the Graphite server if that is what is chosen. The script is the same either
way.

A name is dotted words of letters, digits, `_` and `-`. Start it with a word
of your own (`lab.`, the name of the set-up): **Add metric** on the Stats page
lists what has arrived in the last hour and shows the rest as a tree.

---

## 3. Reading

The pages read through one interface, whichever place is chosen
(`server/app/services/metrics.py`):

| Route | What it answers |
|---|---|
| `GET /stats/metric/<name>?from=-30min&until=now` | `[[time, value or null], …]` |
| `GET /stats/metric/<name>/last` | `{"value", "timestamp"}`, both null when there is none |
| `GET /stats/browse?prefix=lab` | one level of the tree of names |
| `GET /stats/recent` | the metrics with a value in the last hour |
| `GET /stats/connection` | whether the place they are kept answers, and which it is |
| `GET /metrics/status` | the store's size, its port, what was received and dropped |

Times are written as Graphite writes them: `now`, `-10s`, `-30min`, `-1h`,
`-2d`, or seconds since 1970. (Minutes are `min`; `-30m` is refused.)

What a route answers when there is nothing to answer:

| Situation | Answer |
|---|---|
| The metric does not exist, or has no values in the window | `200` with an empty list |
| The time window cannot be read | `400`, `"reason": "bad_request"` |
| The Graphite server is down, or the store's file cannot be read | `503`, `"reason": "unreachable"`, and a sentence to show |
| Something that is not Graphite answers at the Graphite address | `502`, `"reason": "bad_answer"` |

Never a server error (500): a metric server that is down is not a fault of
WebDAQ, and the pages show it as "not answering".

### The same answers from both

The built-in store is laid out like a Graphite (whisper) database with

```
retentions = 1s:3d,1m:90d,10m:5y     aggregationMethod = average     xFilesFactor = 0
```

and answers a query by Graphite's rules: one level per query, a regular grid
with gaps where nothing was written, and the same thinning to `maxDataPoints`.
The tests check this against answers recorded from Graphite's own code
(whisper 1.1.10 and the JSON renderer of graphite-web 1.1.10;
`server/tests/data/graphite_render/`).

Two differences to know about:

* Graphite functions in a metric name (`scale(…)`, `movingAverage(…)`) are
  Graphite's. With the built-in store a metric is a name or a pattern
  (`lab.*.pressure`), and a name with a function has no data.
* A Graphite server whose `storage-schemas.conf` keeps a value every 10
  seconds answers on a 10-second grid; the built-in store always on a
  1-second one.

### Routes that name one laboratory's metrics

`/stats/terminal_voltage`, `/stats/extraction_voltage`, `/stats/column_current`
and `/stats/board_rates*` read fixed names (`accelerator.terminal_voltage`, …;
`ancillary.rates.<board name>.ch_<n>.totalRate`, the prefix of one laboratory's Graphite). They are kept for what was
set up against them and answer like every other route. Nothing new should use
them: `/stats/metric/<name>` reads any metric, and the metrics an experiment
wants on its pages are chosen on the Stats page (and pinned to its top).

---

## 4. Backups

A backup of the experiment (Settings → Backups, or `lunadaq backup create`)
does **not** include the trends unless you ask:

* tick **Include trends** when making one by hand, or
  `lunadaq backup create --with-trends`.

The reasons: `metrics.db` is the one part of an experiment that is large
(hundreds of megabytes) and changes every second, so a daily archive seven
deep would cost gigabytes, and "nothing changed since yesterday" would never
be true. And it is a convenience, not the record: what a run's analysis needs
— the monitored values and the beam current during that run — is in the run's
own `stats.csv` and `current.txt`, which every backup holds.

When they are included, the archive holds a consistent snapshot of the whole
store, taken while the server keeps writing, and `backup restore` puts it back
as `metrics.db`. An archive with trends needs this version of WebDAQ or a
later one to restore; one without is unchanged.

---

## 5. Using a Graphite server

Choose **Graphite server** in Settings → Monitoring and give its host, web
port (where it is read) and Carbon port (where it is written). **Detect** looks
for one on the computers WebDAQ knows of. Everything then works as it always
did: the acquisition and the current module send to its Carbon port, the pages
read from its web API, and Grafana can draw and alert on the same data. See
[Monitoring](monitoring-and-alerts.md).
