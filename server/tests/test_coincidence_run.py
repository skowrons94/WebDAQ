"""
A run with simulated CAEN boards, end to end: the coincidence file against the
raw file it was built next to.

With the raw data on, the .caendat file holds every hit. Decoding it offline
(caendaq.decode_file, the same decoder as online) and applying the gate's
rules the slow way (the reference of test_coincidence_conditions) must give
the coincidence file, event for event. With the raw data off, the file is
all there is: no .caendat is written, the readout is held rather than a hit
lost, and a gate that keeps every hit writes exactly what the boards sent.
"""

import json
import os
import tempfile
import time
import unittest
from unittest import mock

import numpy as np

try:
    import caendaq
except ImportError:              # the native module is not installed here
    caendaq = None

from app.services import coincidences as C
from app.services import coincidence_file as CF
from tests.test_coincidence_conditions import file_events, reference, reference_events

NEEDS = caendaq is not None and hasattr(caendaq, "decode_file")


@unittest.skipUnless(NEEDS, "needs caendaq 1.4 (decode_file, lossless hits)")
class CoincidenceRunTests(unittest.TestCase):
    BOARD = {"id": "0", "name": "V1730", "dpp": "DPP-PSD", "link_type": "USB", "link_num": 0, "vme": "0"}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.cwd = os.getcwd()
        os.chdir(self.tmp.name)
        os.makedirs("data/run1")

    def tearDown(self):
        os.chdir(self.cwd)
        self.tmp.cleanup()

    def run_with(self, gates, raw=True, seconds=2.5):
        from app.services.caen_acquisition import CaenAcquisition
        builder = C.CoincidenceBuilder(os.path.join(self.tmp.name, "coincidences.json"))
        builder.set_config({"gates": gates, "raw_data": raw})
        with mock.patch.object(C, "get_coincidence_builder", return_value=builder), \
             mock.patch.object(C, "read_calibrations",
                               side_effect=lambda boards, keys: {k: (0.0, 1.0) for k in keys}):
            acq = CaenAcquisition(test_flag=True)
            self.assertTrue(acq.configure([dict(self.BOARD)], 1, "data/run1", write=True))
            self.assertTrue(acq.start())
            time.sleep(seconds)
            acq.stop()
        return acq, builder

    def gate(self, gid, channels, partners, **kw):
        g = {"id": gid, "name": gid, "channels": [{"board": "0", "channel": c} for c in channels],
             "partners": [{"board": "0", "channel": c} for c in partners], "window_ns": 200,
             "dt_range_ns": 500, "write": True}
        g.update(kw)
        return g

    def coincidence_file(self):
        parts = CF.run_parts("data/run1", 1)
        self.assertEqual(len(parts), 1)
        return CF.read_coincidence_file(parts[0])

    def test_the_file_is_what_the_raw_data_says(self):
        gates = [self.gate("a", [0], [1], channel_energy={"low": 100, "high": None, "unit": "ADC"}),
                 self.gate("b", [1], [0], partner_energy={"low": None, "high": 3000, "unit": "ADC"})]
        acq, builder = self.run_with(gates)
        raw = [f for f in os.listdir("data/run1") if f.endswith(".caendat")]
        self.assertEqual(len(raw), 1)
        hits = caendaq.decode_file(os.path.join("data/run1", raw[0]))
        hits = hits[np.argsort(hits["time_ps"], kind="stable")]
        self.assertGreater(hits.size, 500)
        self.assertEqual(np.unique(hits["time_ps"]).size, hits.size, "the reference needs distinct times")
        clean = C.normalise_config({"gates": gates})["gates"]
        want = reference_events(hits, [(i, reference(hits, g)) for i, g in enumerate(clean)])
        header, recs = self.coincidence_file()
        got = file_events(header, recs)
        self.assertGreater(len(want), 50)
        self.assertEqual(got, want)
        with open(os.path.join("data/run1", C.CoincidenceBuilder.SUMMARY_FILE)) as f:
            summary = json.load(f)
        self.assertTrue(summary["raw_data"])
        self.assertFalse(summary["held_readout"])
        self.assertEqual(sum(summary["losses"].values()), 0, summary)

    def test_coincidences_only(self):
        # A gate that keeps every hit of both channels: the file must then
        # hold the run's every hit, which the spectra count independently.
        gates = [self.gate("all", [0, 1], [0, 1], min_partners=0),
                 self.gate("pairs", [0], [1])]
        acq, builder = self.run_with(gates, raw=False)
        self.assertFalse(acq.run_files["raw"])
        self.assertEqual([f for f in os.listdir("data/run1") if f.endswith(".caendat")], [])
        header, recs = self.coincidence_file()
        self.assertFalse(header["raw_data"])
        counts = {ch: int(acq.daq.channel_events(0, ch)) for ch in (0, 1)}
        for ch in (0, 1):
            self.assertEqual(int((recs["channel"] == ch).sum()), counts[ch], f"channel {ch}")
        self.assertEqual(np.unique(recs["time_ps"]).size, recs.size)
        # Both gates' bits: the pairs are a subset of everything.
        self.assertTrue(np.all(recs["gates"] & 1))
        self.assertGreater(int(((recs["gates"] & 2) > 0).sum()), 0)
        with open(os.path.join("data/run1", C.CoincidenceBuilder.SUMMARY_FILE)) as f:
            summary = json.load(f)
        self.assertTrue(summary["held_readout"])
        self.assertEqual(sum(summary["losses"].values()), 0, summary)
        self.assertEqual(summary["hits"], recs.size)

    def test_raw_data_kept_when_no_gate_can_take_its_place(self):
        # Coincidences only asked for, but the run is not saved: nothing at all.
        builder = C.CoincidenceBuilder(os.path.join(self.tmp.name, "c.json"))
        builder.set_config({"gates": [self.gate("a", [0], [1])], "raw_data": False})
        from app.services.caen_acquisition import CaenAcquisition
        with mock.patch.object(C, "get_coincidence_builder", return_value=builder):
            acq = CaenAcquisition(test_flag=True)
            self.assertTrue(acq.configure([dict(self.BOARD)], 1, "data/run1", write=False))
        self.assertEqual(acq.run_files["raw"], False)
        self.assertFalse(acq.run_files["save"])


if __name__ == "__main__":
    unittest.main()
