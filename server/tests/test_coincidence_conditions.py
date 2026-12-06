"""
Energy conditions and the coincidence file, checked against a reference.

The reference below is the definition written out the slow way: for every hit
of a gate's channels, look at every other hit, decide which partners count,
then whether the hit passes, what it sums to, which events the file gets. It
shares no code with the builder. Random streams (several channels, real
pairs with matching energies, noise, hits delivered in chunks and channels
out of step, as boards deliver them) must give the same spectra, the same sum
spectra and the same file, hit for hit, for gates with every kind of
condition at once.
"""

import os
import tempfile
import unittest
from unittest import mock

import numpy as np

from app.services import coincidences as C
from app.services import coincidence_file as CF

HIT = np.dtype([("time_ps", "<i8"), ("energy", "<u2"), ("channel", "u1"),
                ("flags", "u1"), ("qshort", "<u2"), ("reserved", "<u2")])

# keV = offset + slope * ADC, per channel of board 0.
CAL = {0: (5.0, 0.5), 1: (-3.0, 0.5), 2: (0.0, 0.25), 3: (1.0, 0.25), 4: (2.0, 1.0)}


class Board:
    """Hands out hits per channel in chunks, the channels out of step."""

    def __init__(self, hits, chunk_s=0.2, skew_s=0.3):
        self.queue = []
        for ch in np.unique(hits["channel"]):
            h = hits[hits["channel"] == ch]
            h = h[np.argsort(h["time_ps"], kind="stable")]
            chunk = np.floor(h["time_ps"] / (chunk_s * 1e12)).astype(np.int64) + int(ch * skew_s / chunk_s)
            for c in np.unique(chunk):
                self.queue.append((int(c), h[chunk == c]))
        self.queue.sort(key=lambda x: x[0])
        self.step = 0
        self.enabled = False

    def take(self):
        out = [h for c, h in self.queue if c == self.step]
        self.step += 1
        return np.concatenate(out) if out else np.zeros(0, HIT)

    def drain(self):
        out = [h for c, h in self.queue if c >= self.step]
        self.step = 10 ** 9
        return np.concatenate(out) if out else np.zeros(0, HIT)


def stream(seed, seconds=6.0, scale=1.0):
    """Channels 0, 1 (fronts) and 2, 3 (backs): real front/back pairs with the
    same energy in keV, front pairs sharing a back, noise on every channel,
    and channel 4 now and then within a pair (a third detector)."""
    rng = np.random.default_rng(seed)
    rows = []

    def add(t, ch, kev):
        off, slope = CAL[ch]
        adc = np.clip(np.round((kev - off) / slope), 0, 32767).astype(np.int64)
        for ti, ai in zip(np.atleast_1d(t), np.atleast_1d(adc)):
            rows.append((int(ti), int(ai), ch, int(rng.integers(0, 4)), int(ai // 3)))

    n = int(800 * seconds * scale)
    t0 = np.sort(rng.uniform(0, seconds, n)) * 1e12
    kev = rng.choice([500.0, 1000.0, 1500.0], n) + rng.normal(0, 3, n)
    front = rng.integers(0, 2, n)
    back = rng.integers(2, 4, n)
    for i in range(n):
        add(t0[i], int(front[i]), kev[i])
        add(t0[i] + rng.normal(30e3, 5e3), int(back[i]), kev[i] + rng.normal(0, 4))
        if rng.random() < 0.15:          # charge sharing: the other front strip too
            add(t0[i] + rng.normal(10e3, 3e3), 1 - int(front[i]), rng.uniform(20, 200))
        if rng.random() < 0.2:
            add(t0[i] + rng.normal(-40e3, 5e3), 4, rng.uniform(50, 2000))
    for ch in range(5):                   # noise
        m = int(300 * seconds * scale)
        add(np.sort(rng.uniform(0, seconds, m)) * 1e12, ch, rng.uniform(5, 400, m))
    a = np.array(rows, dtype=np.int64)
    a = a[np.argsort(a[:, 0], kind="stable")]
    # Distinct times: the reference does not model ties.
    keep = np.ones(len(a), bool)
    keep[1:] = np.diff(a[:, 0]) != 0
    a = a[keep]
    h = np.zeros(len(a), HIT)
    h["time_ps"], h["energy"], h["channel"], h["flags"], h["qshort"] = a[:, 0], a[:, 1], a[:, 2], a[:, 3], a[:, 4]
    return h


def kev_of(ch, e):
    off, slope = CAL[int(ch)]
    return off + slope * float(e)


def in_window(win, raw, kev):
    if not win:
        return True
    v = kev if win["unit"] == "keV" else raw
    return (win["low"] is None or v >= win["low"]) and (win["high"] is None or v <= win["high"])


def reference(hits, gate):
    """Per hit index of the gate's channels: (passed, counted partner
    indices, sum) — by looking at every hit, slowly."""
    t = hits["time_ps"].astype(np.int64)
    ch = hits["channel"].astype(int)
    e = hits["energy"].astype(int)
    chans = {c["channel"] for c in gate["channels"]}
    parts = [c["channel"] for c in gate["partners"]]
    W = int(round(gate["window_ns"] * 1000))
    out = {}
    order = np.argsort(t, kind="stable")
    for a in order:
        if ch[a] not in chans:
            continue
        ka = kev_of(ch[a], e[a])
        a_ok = in_window(gate.get("channel_energy"), e[a], ka)
        lo, hi = np.searchsorted(t, [t[a] - W, t[a] + W], "left")
        hi = np.searchsorted(t, t[a] + W, "right")
        counted = []
        for p in range(lo, hi):
            if p == a or ch[p] not in parts:
                continue
            kp = kev_of(ch[p], e[p])
            if not in_window(gate.get("partner_energy"), e[p], kp):
                continue
            if gate["mode"] == "coincidence" and gate.get("match_kev") is not None \
                    and abs(kp - ka) > gate["match_kev"]:
                continue
            counted.append(p)
        fold = len({ch[p] for p in counted})
        if gate["mode"] == "anticoincidence":
            out[a] = (a_ok and fold == 0, counted, None)
            continue
        passed = a_ok and fold >= gate["min_partners"]
        if gate.get("sum_partners") == "nearest":
            near = {}
            for p in counted:
                d = abs(int(t[p]) - int(t[a]))
                if ch[p] not in near or d < near[ch[p]][0] or (d == near[ch[p]][0] and p < near[ch[p]][1]):
                    near[ch[p]] = (d, p)
            summed = [p for _, p in near.values()]
        else:
            summed = counted
        total = ka + sum(kev_of(ch[p], e[p]) for p in summed)
        se = gate.get("sum_energy")
        if se:
            passed = passed and (se["low"] is None or total >= se["low"]) and (se["high"] is None or total <= se["high"])
        out[a] = (passed, counted, total)
    return out


def reference_sum(hits, gate, ref, bin_kev, nbins):
    """The sum spectrum with the anchor rule: an event is summed from its
    earliest passing hit only, when channels and partners overlap."""
    ch = hits["channel"].astype(int)
    both = {c["channel"] for c in gate["channels"]} & {c["channel"] for c in gate["partners"]}
    skipped = set()
    for x, (passed, counted, _) in ref.items():
        if passed and ch[x] in both:
            for y in counted:
                if y in ref and y > x:
                    skipped.add(y)
    spec = np.zeros(nbins, np.int64)
    over = under = 0
    for a, (passed, _, total) in ref.items():
        if not passed or a in skipped:
            continue
        b = int(np.floor(total / bin_kev))
        if b < 0:
            under += 1
        elif b >= nbins:
            over += 1
        else:
            spec[b] += 1
    return spec, over, under


def reference_events(hits, gates_refs):
    """[(sorted ((time, channel, mask) ...)) per event], in time order."""
    t = hits["time_ps"].astype(np.int64)
    groups = []           # (lo, hi, {hit: mask})
    for bit, ref in gates_refs:
        for a, (passed, counted, _) in ref.items():
            if not passed:
                continue
            members = [a] + counted
            groups.append((min(t[m] for m in members), max(t[m] for m in members),
                           {m: 1 << bit for m in members}))
    groups.sort(key=lambda g: g[0])
    events = []
    for lo, hi, members in groups:
        if events and lo <= events[-1][1]:
            ev = events[-1]
            ev[1] = max(ev[1], hi)
            for m, b in members.items():
                ev[2][m] = ev[2].get(m, 0) | b
        else:
            events.append([lo, hi, dict(members)])
    ch = hits["channel"].astype(int)
    return [tuple(sorted((int(t[m]), int(ch[m]), int(b)) for m, b in ev[2].items())) for ev in events]


def gate(gid, channels, partners, **kw):
    g = {"id": gid, "name": gid, "channels": [{"board": "0", "channel": c} for c in channels],
         "partners": [{"board": "0", "channel": c} for c in partners], "window_ns": 100,
         "dt_range_ns": 300}
    g.update(kw)
    return C.normalise_config({"gates": [g]})["gates"][0]


class Run:
    """The builder over one board, as a run would drive it, writing a file."""

    def __init__(self, tmp, gates, hits, offsets=None, raw=True, latency_ms=2000):
        self.dir = os.path.join(tmp, "run7")
        os.makedirs(self.dir, exist_ok=True)
        self.b = C.CoincidenceBuilder(os.path.join(tmp, "coincidences.json"))
        board = Board(hits)
        self.board = board
        src = C.HitSource("0", "board-0", take=board.take, dropped=lambda: 0,
                          enable=lambda on: setattr(board, "enabled", on), energy_bins=32768)
        acq = mock.Mock()
        acq.get_boards.return_value = [{"id": "0", "name": "V1730", "dpp": "DPP-PSD"}]
        acq.run_files = {"run": 7, "out_dir": self.dir, "save": True, "raw": raw,
                         "max_file_bytes": 0, "software": "test", "simulated": True}
        table = {f"0:{c}": v for c, v in CAL.items()}
        with mock.patch.object(C, "sources_for_run", return_value={"0": src}), \
             mock.patch.object(C, "clock_domains", return_value={"0": "board-0"}), \
             mock.patch.object(C, "read_calibrations",
                               side_effect=lambda boards, keys: {k: table.get(k, (0.0, 1.0)) for k in keys}):
            self.b.set_config({"gates": gates, "offsets_ns": offsets or {}, "latency_ms": latency_ms,
                               "raw_data": raw})
            self.b.start(acq)
            self.b._stop.set()           # drive the ticks here, not from the thread
            self.b._thread.join(timeout=5)
            board.step = 0               # start() took the first chunk "from now"
            for _ in range(len(board.queue) + 20):
                with self.b._lock:
                    self.b._tick(final=False)
            src.take = board.drain
            self.b.finish()

    def file(self):
        parts = CF.run_parts(self.dir, 7)
        heads, hits = [], []
        for p in parts:
            h, r = CF.read_coincidence_file(p)
            heads.append(h)
            hits.append(r)
        return heads, (np.concatenate(hits) if hits else np.zeros(0, CF.RECORD_DTYPE))


def file_events(header, recs):
    t = CF.corrected_times(header, recs)
    out = []
    for idx in np.split(np.arange(recs.size), np.flatnonzero(np.diff(recs["event"].astype(np.int64))) + 1):
        if idx.size:
            out.append(tuple(sorted((int(t[i]), int(recs["channel"][i]), int(recs["gates"][i])) for i in idx)))
    return out


GATE_KINDS = [
    # Si front/back: energies must match within 15 keV.
    dict(channels=[0, 1], partners=[2, 3], match_kev=15.0, write=True),
    # A sum of detectors: every hit, with whatever partners it has, the sum
    # in a window (an add-back of channels 0-3).
    dict(channels=[0, 1, 2, 3], partners=[0, 1, 2, 3], min_partners=0, sum=True,
         sum_energy={"low": 900, "high": 2100, "unit": "keV"}, write=True),
    # Thresholds in ADC on the hit, in keV on the partners, two partners needed.
    dict(channels=[4], partners=[0, 2, 3], min_partners=2,
         channel_energy={"low": 100, "high": None, "unit": "ADC"},
         partner_energy={"low": 250, "high": 1600, "unit": "keV"}, write=True),
    # A veto above a threshold.
    dict(channels=[2], partners=[4], mode="anticoincidence",
         partner_energy={"low": 300, "high": None, "unit": "keV"}, write=True),
    # Nearest-partner sum with a condition, not written.
    dict(channels=[0], partners=[2, 3, 4], sum=True, sum_partners="nearest",
         sum_energy={"low": 1000, "high": None, "unit": "keV"}),
]


class ConditionTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def check(self, seed, kinds):
        hits = stream(seed)
        gates = [gate(f"g{i}", **k) for i, k in enumerate(kinds)]
        run = Run(self.tmp.name, gates, hits)
        b = run.b
        refs = []
        for i, g in enumerate(gates):
            ref = reference(hits, g)
            st = b.gate(g["id"])
            self.assertIsNotNone(st, g["id"])
            for c in g["channels"]:
                key = f"0:{c['channel']}"
                want = np.zeros(32768, np.int64)
                n_single = 0
                for a, (passed, _, _) in ref.items():
                    if hits["channel"][a] == c["channel"]:
                        n_single += 1
                        if passed:
                            want[hits["energy"][a]] += 1
                np.testing.assert_array_equal(b.spectrum(g["id"], key).astype(np.int64), want,
                                              err_msg=f"seed {seed} gate {i} channel {key}")
                self.assertEqual(st.singles[key], n_single)
            if g["sum"]:
                spec, over, under = reference_sum(hits, g, ref, st.sum_bin_kev, st.sum.size)
                np.testing.assert_array_equal(st.sum.astype(np.int64), spec, err_msg=f"seed {seed} sum {i}")
                self.assertEqual((st.sum_overflow, st.sum_underflow), (over, under))
            if g["write"]:
                refs.append((i, ref))
        self.assertEqual(b._domains["board-0"].late, 0)
        heads, recs = run.file()
        self.assertEqual(len(heads), 1)
        got = file_events(heads[0], recs)
        want = reference_events(hits, refs)
        self.assertEqual(len(got), len(want), f"seed {seed}")
        self.assertEqual(got, want, f"seed {seed}")
        return hits, heads[0], recs

    def test_every_condition_against_the_reference(self):
        for seed in range(8):
            with self.subTest(seed=seed):
                self.check(seed, GATE_KINDS)

    def test_each_kind_alone(self):
        for i, kind in enumerate(GATE_KINDS):
            with self.subTest(kind=i):
                self.check(100 + i, [dict(kind, write=True)])

    def test_file_records(self):
        hits, header, recs = self.check(42, GATE_KINDS[:1])
        self.assertEqual(header["format"], "webdaq-coincidences")
        self.assertEqual([g["bit"] for g in header["gates"]], [0])
        self.assertTrue(header["simulated"])
        # Each record is a hit of the stream, every field as recorded.
        by_time = {int(t): i for i, t in enumerate(hits["time_ps"])}
        for r in recs[:500]:
            h = hits[by_time[int(r["time_ps"])]]
            self.assertEqual((r["channel"], r["energy"], r["energy_short"], r["flags"], r["board"]),
                             (h["channel"], h["energy"], h["qshort"], h["flags"], 0))
            self.assertAlmostEqual(float(r["energy_kev"]), kev_of(h["channel"], h["energy"]), places=2)
        # Events numbered from 0 without gaps, each hit once.
        ev = recs["event"].astype(np.int64)
        self.assertEqual(int(ev[0]), 0)
        self.assertTrue(np.all(np.diff(ev) >= 0) and np.all(np.diff(ev) <= 1))
        self.assertEqual(np.unique(recs["time_ps"]).size, recs.size)

    def test_time_offsets_order_the_events_but_not_the_times(self):
        hits = stream(7)
        g = gate("fb", [0, 1], [2, 3], match_kev=15.0, write=True, window_ns=40)
        offsets = {"0:2": -30.0, "0:3": -30.0}
        run = Run(self.tmp.name, [g], hits, offsets=offsets)
        heads, recs = run.file()
        self.assertEqual(heads[0]["offsets_ns"], offsets)
        self.assertTrue(set(int(x) for x in recs["time_ps"]) <= set(int(x) for x in hits["time_ps"]))
        # The reference sees the shifted times.
        shifted = hits.copy()
        back = np.isin(shifted["channel"], [2, 3])
        shifted["time_ps"][back] -= 30_000
        shifted = shifted[np.argsort(shifted["time_ps"], kind="stable")]
        want = reference_events(shifted, [(0, reference(shifted, g))])
        self.assertEqual(file_events(heads[0], recs), want)

    def test_no_file_without_a_written_gate(self):
        run = Run(self.tmp.name, [gate("g", [0], [2])], stream(3))
        self.assertEqual(CF.run_parts(run.dir, 7), [])

    def test_summary_next_to_the_file(self):
        run = Run(self.tmp.name, [gate("fb", [0, 1], [2, 3], write=True)], stream(5), raw=False)
        import json
        with open(os.path.join(run.dir, C.CoincidenceBuilder.SUMMARY_FILE)) as f:
            s = json.load(f)
        heads, recs = run.file()
        self.assertEqual(s["hits"], recs.size)
        self.assertEqual(s["events"], len(set(recs["event"].tolist())))
        self.assertFalse(s["raw_data"])
        self.assertEqual(s["losses"]["late"], 0)
        self.assertFalse(heads[0]["raw_data"])

    def test_late_hits_are_counted_in_the_summary(self):
        # Channel 3 is delivered 3 s late with a 0.5 s wait: its hits are late.
        hits = stream(9)
        run = Run(self.tmp.name, [gate("fb", [0, 1], [2, 3], write=True)], hits, latency_ms=500)
        self.assertGreater(run.b._domains["board-0"].late, 0)
        self.assertGreater(run.b.file_status()["losses"]["late"], 0)


class MidRunChangeTests(unittest.TestCase):
    """Gates changed during a run: the hits waiting to be evaluated are
    carried over, so a gate keeping every hit still writes every hit once."""

    def test_no_hit_lost_or_doubled_across_a_change(self):
        hits = stream(11)
        everything = gate("all", [0, 1, 2, 3, 4], [0, 1, 2, 3, 4], min_partners=0, write=True)
        with tempfile.TemporaryDirectory() as d:
            run_dir = os.path.join(d, "run7")
            os.makedirs(run_dir)
            b = C.CoincidenceBuilder(os.path.join(d, "c.json"))
            board = Board(hits)
            src = C.HitSource("0", "board-0", take=board.take, dropped=lambda: 0,
                              enable=lambda on: None, energy_bins=32768)
            acq = mock.Mock()
            acq.get_boards.return_value = [{"id": "0", "name": "V1730", "dpp": "DPP-PSD"}]
            acq.run_files = {"run": 7, "out_dir": run_dir, "save": True, "raw": False, "max_file_bytes": 0}
            table = {f"0:{c}": v for c, v in CAL.items()}
            with mock.patch.object(C, "sources_for_run", return_value={"0": src}), \
                 mock.patch.object(C, "clock_domains", return_value={"0": "board-0"}), \
                 mock.patch.object(C, "read_calibrations",
                                   side_effect=lambda boards, keys: {k: table.get(k, (0.0, 1.0)) for k in keys}), \
                 mock.patch.object(C.CoincidenceBuilder, "_log_change"):
                b.set_config({"gates": [everything], "raw_data": False})
                b.start(acq)
                b._stop.set()
                b._thread.join(timeout=5)
                board.step = 0
                steps = len(board.queue) + 20
                for i in range(steps):
                    if i in (steps // 3, steps // 2):
                        # Another gate, then a time offset: new channel codes,
                        # shifted times, a new part of the file.
                        extra = [gate("fb", [0, 1], [2, 3], match_kev=15.0, write=True)] if i == steps // 3 else []
                        cfg = b.get_config()
                        cfg["gates"] = cfg["gates"][:1] + extra + cfg["gates"][1:]
                        if i == steps // 2:
                            cfg["offsets_ns"] = {"0:4": 25.0}
                        b.set_config(cfg)
                    with b._lock:
                        b._tick(final=False)
                src.take = board.drain
                b.finish()
            parts = CF.run_parts(run_dir, 7)
            self.assertEqual(len(parts), 3)
            recs = np.concatenate([CF.read_coincidence_file(p)[1] for p in parts])
            self.assertEqual(recs.size, hits.size)
            self.assertEqual(sorted(recs["time_ps"].tolist()), sorted(hits["time_ps"].tolist()))
            self.assertEqual(b._domains["board-0"].late, 0)
            # Event numbers keep counting across the parts.
            ev = recs["event"].astype(np.int64)
            self.assertTrue(np.all(np.diff(ev) >= 0) and np.all(np.diff(ev) <= 1))



def drive(tmp, hits, cfg, changes=None, raw=False, calib=None):
    """The builder over one board through a whole saved run; changes maps a
    tick number to a function called with the builder before that tick.
    Returns (builder, [(header, records) per part])."""
    run_dir = os.path.join(tmp, "run7")
    os.makedirs(run_dir, exist_ok=True)
    b = C.CoincidenceBuilder(os.path.join(tmp, "c.json"))
    board = Board(hits)
    src = C.HitSource("0", "board-0", take=board.take, dropped=lambda: 0, enable=lambda on: None,
                      energy_bins=32768)
    acq = mock.Mock()
    acq.get_boards.return_value = [{"id": "0", "name": "V1730", "dpp": "DPP-PSD"}]
    acq.run_files = {"run": 7, "out_dir": run_dir, "save": True, "raw": raw, "max_file_bytes": 0}
    table = calib if calib is not None else {f"0:{c}": v for c, v in CAL.items()}
    with mock.patch.object(C, "sources_for_run", return_value={"0": src}), \
         mock.patch.object(C, "clock_domains", return_value={"0": "board-0"}), \
         mock.patch.object(C, "read_calibrations",
                           side_effect=lambda boards, keys: {k: table.get(k, (0.0, 1.0)) for k in keys}), \
         mock.patch.object(C.CoincidenceBuilder, "_log_change"):
        b.set_config(cfg)
        b.start(acq)
        b._stop.set()
        b._thread.join(timeout=5)
        board.step = 0
        for i in range(len(board.queue) + 20):
            if changes and i in changes:
                changes[i](b, table)
            with b._lock:
                b._tick(final=False)
        src.take = board.drain
        b.finish()
    return b, [CF.read_coincidence_file(p) for p in CF.run_parts(run_dir, 7)]


class ReviewRegressionTests(unittest.TestCase):
    """Changes during a run, as an independent review found them to fail."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def test_changes_write_no_hit_twice(self):
        # A wide window and many changes: each flush writes events still open,
        # whose hits later hits may take as partners again.
        # 50 kHz on four channels, at random: with a 20 µs window most hits
        # have partners, and many coincidences are open at each change.
        rng = np.random.default_rng(21)
        t = np.unique((rng.uniform(0, 4.0, 200_000) * 1e12).astype(np.int64))
        hits = np.zeros(t.size, HIT)
        hits["time_ps"], hits["channel"] = t, rng.integers(0, 4, t.size)
        hits["energy"] = rng.integers(100, 3000, t.size)
        g = gate("fb", [0, 1], [2, 3], write=True, window_ns=20_000, dt_range_ns=20_000)
        flip = {i: (lambda b, t: b.set_config(dict(b.get_config(), latency_ms=b.get_config()["latency_ms"] + 1)))
                for i in range(5, 60)}
        b, parts = drive(self.tmp.name, hits, {"gates": [g], "raw_data": False}, flip)
        recs = np.concatenate([r for _, r in parts])
        self.assertEqual(np.unique(recs["time_ps"]).size, recs.size)
        want = {h for ev in reference_events(hits, [(0, reference(hits, g))]) for h in ev}
        got = {(int(r["time_ps"]), int(r["channel"]), int(r["gates"])) for r in recs}
        self.assertEqual(got, want)

    def test_an_offset_change_loses_no_hit(self):
        hits = stream(22)
        # Channel 3 alone: a hit of it not evaluated reaches the file no other way.
        g = gate("ch3", [3], [], min_partners=0, write=True)
        for shift in (-100e6, 100e6, -2000.0):
            with self.subTest(shift=shift), tempfile.TemporaryDirectory() as d:
                # After the first evaluation (tick ~12), as Align would.
                move = {18: lambda b, t, s=shift: b.set_config(dict(b.get_config(), offsets_ns={"0:3": s}))}
                b, parts = drive(d, hits, {"gates": [g], "raw_data": False}, move)
                recs = np.concatenate([r for _, r in parts])
                mine = hits["time_ps"][hits["channel"] == 3]
                self.assertEqual(sorted(recs["time_ps"].tolist()), sorted(mine.tolist()))

    def test_a_calibration_change_keeps_each_part_true_to_its_header(self):
        hits = stream(23)
        g = gate("fb", [0, 1], [2, 3], write=True, window_ns=1_000_000)

        def recalibrate(b, table):
            table["0:2"] = (100.0, 2.0)
            b._calib_checked = 0
        b, parts = drive(self.tmp.name, hits, {"gates": [g], "raw_data": False}, {12: recalibrate})
        self.assertEqual(len(parts), 2)
        for header, recs in parts:
            off, slope = header["calibrations"]["0:2"]
            mine = recs[recs["channel"] == 2]
            self.assertGreater(mine.size, 0)
            np.testing.assert_allclose(mine["energy_kev"], off + slope * mine["energy"].astype(np.float64), rtol=1e-6)

    def test_an_endless_chain_is_cut_not_held(self):
        # A window much wider than the time between hits: every hit chains to
        # the next, and the run would be one event held in memory to the end.
        hits = stream(26, scale=4.0)
        g = gate("all", [0, 1, 2, 3, 4], [0, 1, 2, 3, 4], min_partners=0, write=True, window_ns=1e6, dt_range_ns=1e6)
        with mock.patch.object(C.CoincidenceBuilder, "MAX_OPEN_EVENT_HITS", 2000):
            b, parts = drive(self.tmp.name, hits, {"gates": [g], "raw_data": False})
        recs = np.concatenate([r for _, r in parts])
        self.assertGreater(b._events_cut, 0)
        self.assertEqual(sorted(recs["time_ps"].tolist()), sorted(hits["time_ps"].tolist()))
        self.assertGreater(len(set(recs["event"].tolist())), 1)

    def test_raw_data_kept_when_no_written_gate_can_run(self):
        b = C.CoincidenceBuilder(os.path.join(self.tmp.name, "c.json"))
        boards = [{"id": "0", "name": "V1730", "dpp": "DPP-PSD"}]
        # Partners needed, none given: the gate cannot run.
        b.set_config({"gates": [gate("g", [0, 1], [], write=True)], "raw_data": False})
        self.assertIn("no gate", b.cannot_replace_raw(boards))
        # keV conditions without calibrations would let nothing through.
        b.set_config({"gates": [gate("g", [0], [1], write=True, match_kev=10)], "raw_data": False})
        with mock.patch.object(C, "read_calibrations", side_effect=lambda bs, keys: {k: (0.0, 1.0) for k in keys}):
            self.assertIn("calibration", b.cannot_replace_raw(boards))
        with mock.patch.object(C, "read_calibrations", side_effect=lambda bs, keys: {k: (1.0, 0.5) for k in keys}):
            self.assertIsNone(b.cannot_replace_raw(boards))

    def test_a_run_that_fell_back_to_raw_data_takes_gate_changes(self):
        # Coincidences only asked for, but the run writes raw data (an old
        # driver): changing a gate during it must work.
        hits = stream(24)
        g = gate("fb", [0, 1], [2, 3], write=True)
        change = {8: lambda b, t: b.set_config(dict(b.get_config(), latency_ms=2500))}
        b, parts = drive(self.tmp.name, hits, {"gates": [g], "raw_data": False}, change, raw=True)
        self.assertEqual(b.get_config()["latency_ms"], 2500)

    def test_a_coincidences_only_run_keeps_a_working_writer(self):
        hits = stream(25)
        g = gate("fb", [0, 1], [2, 3], write=True)
        errors = []

        def drop_it(b, t):
            try:
                b.set_config(dict(b.get_config(), gates=[dict(g, write=False)], raw_data=True))
            except ValueError as e:
                errors.append(str(e))
        drive(self.tmp.name, hits, {"gates": [g], "raw_data": False}, {8: drop_it})
        self.assertEqual(len(errors), 1)
        self.assertIn("only the coincidence file", errors[0])


class CalibrationTests(unittest.TestCase):
    def test_a_condition_in_kev_waits_for_its_calibration(self):
        global CAL
        saved = dict(CAL)
        CAL[4] = (0.0, 1.0)              # what an uncalibrated channel reads as
        try:
            with tempfile.TemporaryDirectory() as d:
                g = gate("v", [2], [4], mode="anticoincidence",
                         partner_energy={"low": 300, "high": None, "unit": "keV"})
                run = Run(d, [g], stream(1))
                st = run.b.gate("v")
                self.assertEqual(st.cond_missing, ["0:4"])
                self.assertEqual(sum(st.passed.values()), 0)
                with mock.patch("app.services.daq_manager.get_daq_manager"):
                    problems = run.b.status()["problems"]["v"]
                self.assertTrue(any("calibrate" in p for p in problems), problems)
                # In ADC the same gate needs no calibration and works.
                g2 = gate("v", [2], [4], mode="anticoincidence",
                          partner_energy={"low": 300, "high": None, "unit": "ADC"})
                run2 = Run(d, [g2], stream(1))
                self.assertGreater(sum(run2.b.gate("v").passed.values()), 0)
        finally:
            CAL.clear()
            CAL.update(saved)


class ConfigTests(unittest.TestCase):
    def test_conditions_are_validated(self):
        ok = gate("g", [0], [1], channel_energy={"low": 10, "high": None, "unit": "ADC"},
                  sum_energy={"low": None, "high": 3000}, match_kev=20)
        self.assertEqual(ok["channel_energy"], {"low": 10.0, "high": None, "unit": "ADC"})
        self.assertEqual(ok["sum_energy"]["unit"], "keV")
        self.assertIsNone(gate("g", [0], [1], channel_energy={"low": None, "high": None})["channel_energy"])
        for bad in (dict(channel_energy={"low": 20, "high": 10}),
                    dict(partner_energy={"low": 1, "unit": "MeV"}),
                    dict(sum_energy={"low": 1, "unit": "ADC"}),
                    dict(match_kev=0),
                    dict(mode="anticoincidence", match_kev=5),
                    dict(mode="anticoincidence", sum_energy={"low": 1})):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                gate("g", [0], [1], **bad)

    def test_min_partners_zero_needs_no_partner(self):
        g = gate("g", [0], [], min_partners=0)
        self.assertEqual(C.check_gates({"gates": [g]}, [{"id": "0", "name": "b"}])["g"], [])
        v = gate("v", [0], [1], mode="anticoincidence", min_partners=0)
        self.assertEqual(v["min_partners"], 1)

    def test_raw_data_off_needs_a_written_gate(self):
        with self.assertRaises(ValueError):
            C.check_raw_setting(C.normalise_config({"raw_data": False, "gates": [gate("g", [0], [1])]}))
        cfg = C.normalise_config({"raw_data": False, "gates": [gate("g", [0], [1], write=True)]})
        C.check_raw_setting(cfg)
        self.assertTrue(C.raw_data_off(cfg))
        cfg["gates"][0]["enabled"] = False
        self.assertFalse(C.raw_data_off(cfg))

    def test_the_coincidence_file_is_its_own_choice(self):
        w = gate("g", [0], [1], write=True)
        # Settings from before the choice: a gate that writes meant the file was on.
        self.assertTrue(C.normalise_config({"gates": [w]})["coincidence_file"])
        self.assertFalse(C.normalise_config({"gates": [gate("g", [0], [1])]})["coincidence_file"])
        # Off: the gates keep "Write to file", no file is written.
        off = C.normalise_config({"gates": [w], "coincidence_file": False})
        self.assertTrue(off["gates"][0]["write"])
        self.assertFalse(C.writes_file(off))
        self.assertEqual(C.usable_writers(off, [{"id": "0", "name": "b"}]), [])
        # Coincidences only needs it.
        with self.assertRaises(ValueError):
            C.check_raw_setting(C.normalise_config({"gates": [w], "coincidence_file": False, "raw_data": False}))
        self.assertTrue(C.raw_data_off(C.normalise_config({"gates": [w], "coincidence_file": True, "raw_data": False})))

    def test_no_file_when_it_is_off(self):
        with tempfile.TemporaryDirectory() as d:
            b, parts = drive(d, stream(31), {"gates": [gate("g", [0, 1], [2, 3], write=True)],
                                             "coincidence_file": False}, raw=True)
            self.assertEqual(parts, [])
            self.assertGreater(sum(b.gate("g").passed.values()), 0)

    def test_calibrations_needed(self):
        cond, spec = C.needs_calibration(gate("g", [0], [1], match_kev=5, sum=True))
        self.assertEqual((cond, spec), (["0:0", "0:1"], []))
        cond, spec = C.needs_calibration(gate("g", [0], [1], sum=True,
                                              channel_energy={"low": 1, "unit": "ADC"}))
        self.assertEqual((cond, spec), ([], ["0:0", "0:1"]))


class AssemblerTests(unittest.TestCase):
    def hits(self, sids, ts, mask):
        h = np.zeros(len(sids), C.EVENT_HIT)
        h["sid"], h["t"], h["mask"] = sids, ts, mask
        return h

    def test_overlapping_coincidences_are_one_event_each_hit_once(self):
        a = C.EventAssembler()
        a.add(self.hits([1, 2], [100, 130], 1), np.array([100]), np.array([130]))
        a.add(self.hits([3, 2], [120, 130], 2), np.array([120]), np.array([130]))
        a.add(self.hits([9, 10], [500, 510], 1), np.array([500]), np.array([510]))
        out, ev = a.take(before=10 ** 9)
        self.assertEqual(out["sid"].tolist(), [1, 3, 2, 9, 10])
        self.assertEqual(ev.tolist(), [0, 0, 0, 1, 1])
        self.assertEqual(out["mask"].tolist(), [1, 2, 3, 1, 1])
        self.assertEqual(a.pending, 0)

    def test_an_event_still_open_waits(self):
        a = C.EventAssembler()
        a.add(self.hits([1, 2], [100, 130], 1), np.array([100]), np.array([130]))
        a.add(self.hits([5, 6], [400, 450], 1), np.array([400]), np.array([450]))
        out, ev = a.take(before=440)
        self.assertEqual(out["sid"].tolist(), [1, 2])
        self.assertEqual(a.pending, 1)
        # A later coincidence reaching back into the open one joins it.
        a.add(self.hits([6, 7], [450, 470], 2), np.array([450]), np.array([470]))
        out, ev = a.take(before=10 ** 9)
        self.assertEqual(out["sid"].tolist(), [5, 6, 7])
        self.assertEqual(out["mask"].tolist(), [1, 3, 2])
        self.assertEqual(ev.tolist(), [0, 0, 0])


class FileFormatTests(unittest.TestCase):
    def test_round_trip_parts_and_a_cut_record(self):
        with tempfile.TemporaryDirectory() as d:
            w = CF.CoincidenceFileWriter(d, 3, {"boards": [], "gates": []}, max_file_bytes=10_000)
            rec = np.zeros(1000, CF.RECORD_DTYPE)
            rec["event"] = np.arange(1000) // 4
            rec["time_ps"] = np.arange(1000) * 7
            for i in range(0, 1000, 100):            # whole events per batch
                w.write(rec[i:i + 100])
            w.new_settings({"boards": [], "gates": [{"bit": 0}]})
            w.write(rec[:8])
            w.close()
            parts = CF.run_parts(d, 3)
            self.assertGreater(len(parts), 2)
            got = [CF.read_coincidence_file(p) for p in parts]
            self.assertEqual([h["part"] for h, _ in got], list(range(len(parts))))
            self.assertEqual(got[-1][0]["gates"], [{"bit": 0}])
            allrec = np.concatenate([r for _, r in got])
            np.testing.assert_array_equal(allrec[:1000], rec)
            self.assertEqual(w.events_written, 252)
            # numpy alone reads it, as the format says.
            import json
            with open(parts[0], "rb") as f:
                self.assertEqual(f.readline().strip(), b"WDQC1")
                json.loads(f.readline())
                self.assertEqual(np.fromfile(f, dtype=CF.RECORD_DTYPE).size, got[0][1].size)
            # A run killed in the middle of a record: the last event is dropped.
            with open(parts[0], "ab") as f:
                f.write(b"\x01" * 10)
            h, r = CF.read_coincidence_file(parts[0])
            self.assertLess(r.size, got[0][1].size)
            self.assertNotIn(got[0][1]["event"][-1], r["event"])


    def test_to_root_in_the_analysis_layout(self):
        try:
            import uproot
        except ImportError:
            self.skipTest("uproot is not installed")
        with tempfile.TemporaryDirectory() as d:
            header = {"boards": [{"index": 0, "id": "3", "name": "V1730", "dpp": "DPP-PSD"},
                                 {"index": 1, "id": "7", "name": "V1725", "dpp": "DPP-PHA"}],
                      "gates": [{"bit": 0, "id": "fb", "name": "front/back"}]}
            w = CF.CoincidenceFileWriter(d, 9, header, max_file_bytes=5000)
            rec = np.zeros(600, CF.RECORD_DTYPE)
            rec["event"] = np.arange(600) // 3
            rec["time_ps"] = np.arange(600) * 1000
            rec["board"] = np.arange(600) % 2
            rec["channel"] = np.arange(600) % 16
            rec["energy"] = np.arange(600)
            rec["energy_kev"] = np.arange(600) * 0.5
            for i in range(0, 600, 30):
                w.write(rec[i:i + 30])
            w.close()
            parts = CF.run_parts(d, 9)
            self.assertGreater(len(parts), 1)
            out = os.path.join(d, "run9.root")
            done = CF.to_root(parts, out)
            self.assertEqual((done["hits"], done["events"]), (600, 200))
            with uproot.open(out) as f:
                self.assertEqual(str(f["TimestampUnit"]), "ps")
                a = f["Data"].arrays(library="np")
            np.testing.assert_array_equal(a["Timestamp"], rec["time_ps"])
            np.testing.assert_array_equal(a["Board"], np.where(rec["board"] == 0, 3, 7))
            np.testing.assert_array_equal(a["Energy"], rec["energy"])
            np.testing.assert_array_equal(a["Event"], rec["event"])
            self.assertFalse(os.path.exists(out + ".part"))


if __name__ == "__main__":
    unittest.main()
