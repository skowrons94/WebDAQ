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

    def test_coincidences_only_that_cannot_be_done_refuses_the_start(self):
        # A keV condition on an uncalibrated channel: the run would keep
        # nothing. It is refused, with why, rather than written another way.
        from app.services.caen_acquisition import CaenAcquisition
        builder = C.CoincidenceBuilder(os.path.join(self.tmp.name, "coincidences.json"))
        builder.set_config({"gates": [self.gate("kev", [0], [1], channel_energy={"low": 100, "high": None, "unit": "keV"})],
                            "raw_data": False})
        acq = CaenAcquisition(test_flag=True)
        with mock.patch.object(C, "get_coincidence_builder", return_value=builder), \
             mock.patch.object(C, "read_calibrations", side_effect=lambda boards, keys: {k: (0.0, 1.0) for k in keys}):
            why = acq.coincidences_only_refusal([dict(self.BOARD)])
        self.assertIn("calibration", why)
        with mock.patch.object(C, "get_coincidence_builder", return_value=builder), \
             mock.patch.object(C, "read_calibrations", side_effect=lambda boards, keys: {k: (2.0, 0.5) for k in keys}):
            self.assertIsNone(acq.coincidences_only_refusal([dict(self.BOARD)]))

    def test_an_overloaded_builder_holds_the_readout_and_loses_nothing(self):
        # A hit buffer of 100 and a builder taking only twice a second: the
        # decoder must wait for every take, and the reader for the decoder.
        small = lambda daq: (lambda on, i: daq.enable_hits(i, True, 100, bool(on)))
        gates = [self.gate("all", [0, 1], [0, 1], min_partners=0)]
        with mock.patch.object(C, "_caen_lossless", side_effect=small), \
             mock.patch.object(C, "TICK_S", 0.5):
            acq, builder = self.run_with(gates, raw=False, seconds=3.0)
        header, recs = self.coincidence_file()
        for ch in (0, 1):
            self.assertEqual(int((recs["channel"] == ch).sum()), int(acq.daq.channel_events(0, ch)))
        self.assertEqual(int(acq.daq.hits_dropped(0)), 0)
        self.assertEqual(int(acq.daq.hits_stalled(0)), 0)
        # The hold did happen: the decoder waited for room.
        self.assertGreater(int(acq.daq.hits_waits(0)), 0)
        with open(os.path.join("data/run1", C.CoincidenceBuilder.SUMMARY_FILE)) as f:
            self.assertEqual(sum(json.load(f)["losses"].values()), 0)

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


    def test_rureader_converts_a_coincidences_only_run(self):
        import shutil
        binary = os.environ.get("RUREADER_BIN") or shutil.which("RUReader")
        try:
            import uproot
        except ImportError:
            uproot = None
        if not binary or uproot is None:
            self.skipTest("needs RUReader (built from the wdqc branch) and uproot")
        import subprocess
        proc = subprocess.run([binary, "--help"], capture_output=True, text=True)
        help_text = proc.stdout + proc.stderr
        if ".wdqc" not in help_text:
            self.skipTest("this RUReader does not read coincidence files")
        gates = [self.gate("all", [0, 1], [0, 1], min_partners=0),
                 self.gate("pairs", [0], [1], channel_energy={"low": 100, "high": None, "unit": "ADC"})]
        self.run_with(gates, raw=False)
        header, recs = self.coincidence_file()
        out = os.path.join(self.tmp.name, "run1.root")
        proc = subprocess.run([binary, "-i", "data/run1", "-o", out], capture_output=True, text=True, timeout=300)
        self.assertEqual(proc.returncode, 0, proc.stdout[-2000:] + proc.stderr[-2000:])
        with uproot.open(out) as f:
            from app.services.analysis import _title
            self.assertEqual(_title(f["TimestampUnit"]), "ps")
            a = f["Data"].arrays(["Board", "Channel", "Timestamp", "Event", "Gates", "EnergyShort", "EnergyLong"],
                                 library="np")
        self.assertEqual(a["Timestamp"].size, recs.size)
        np.testing.assert_array_equal(a["Timestamp"], recs["time_ps"])
        np.testing.assert_array_equal(a["Channel"], recs["channel"])
        np.testing.assert_array_equal(a["Event"], recs["event"])
        np.testing.assert_array_equal(a["Gates"], recs["gates"])
        np.testing.assert_array_equal(a["EnergyLong"], recs["energy"])      # a PSD board
        np.testing.assert_array_equal(a["EnergyShort"], recs["energy_short"])
        self.assertTrue(np.all(a["Board"] == 0))


SIS = None
try:
    import sis3316daq as SIS
except ImportError:
    pass


@unittest.skipUnless(SIS is not None and hasattr(getattr(SIS, "DAQ", None), "hits_stalled"),
                     "needs SisDAQ with the lossless hit export")
class SisCoincidenceRunTests(unittest.TestCase):
    """A simulated SIS3316, coincidences only: no .h5, and a gate keeping
    every hit writes every event the board read, once."""

    def test_coincidences_only(self):
        from app.services.caen_acquisition import CaenAcquisition
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                os.makedirs("data/run1")
                os.makedirs("conf")
                s = SIS.default_settings()
                s["board"]["readout_interval_ms"] = 50
                for c in (0, 1):
                    s["channels"][str(c)] = {"enabled": True}
                with open("conf/SIS3316_5.json", "w") as f:
                    json.dump(s, f)
                builder = C.CoincidenceBuilder(os.path.join(tmp, "c.json"))
                every = {"id": "all", "name": "all", "write": True, "min_partners": 0,
                         "channels": [{"board": "5", "channel": c} for c in (0, 1)],
                         "partners": [{"board": "5", "channel": c} for c in (0, 1)]}
                builder.set_config({"gates": [every], "raw_data": False})
                board = {"id": "5", "name": "SIS3316", "vendor": "sis3316", "dpp": "SIS3316", "host": "mock"}
                with mock.patch.object(C, "get_coincidence_builder", return_value=builder):
                    acq = CaenAcquisition(test_flag=True)
                    self.assertTrue(acq.configure([board], 1, "data/run1", write=True))
                    self.assertFalse(acq.run_files["raw"])
                    self.assertTrue(acq.start())
                    time.sleep(2.0)
                    acq.stop()
                self.assertEqual([f for f in os.listdir("data/run1") if f.endswith(".h5")], [])
                header, recs = CF.read_coincidence_file(CF.run_parts("data/run1", 1)[0])
                daq = acq._sis()._daq
                self.assertGreater(recs.size, 50)
                self.assertEqual(recs.size + daq.hits_untimed(0), int(daq.boards[0].events.sum()))
                self.assertEqual(np.unique(recs["time_ps"] * 64 + recs["channel"]).size, recs.size)
                with open(os.path.join("data/run1", C.CoincidenceBuilder.SUMMARY_FILE)) as f:
                    summary = json.load(f)
                self.assertTrue(summary["held_readout"])
                self.assertEqual(sum(summary["losses"].values()), 0)
            finally:
                os.chdir(cwd)


if __name__ == "__main__":
    unittest.main()


@unittest.skipUnless(caendaq is not None and hasattr(caendaq.DAQ, "digital_probe"),
                     "needs caendaq 1.4.1 (trace 2 and digital probes)")
class TracesAndProbesTests(unittest.TestCase):
    """Dual trace gives trace 2 at the same times as trace 1; the digital probes
    come with every trace, 0/1 per sample."""

    def traces(self, dual):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        daq = caendaq.DAQ(tmp.name, 1)
        daq.add_board(name="V1730", mock=True, write=False, mock_waveforms=True,
                      mock_dpp="DPP-PHA", mock_dual_trace=dual)
        self.assertTrue(daq.prepare())
        self.assertTrue(daq.start())
        time.sleep(1.0)
        out = (np.asarray(daq.waveform(0, 0)), np.asarray(daq.waveform2(0, 0)),
               np.asarray(daq.digital_probe(0, 0, 1)), np.asarray(daq.digital_probe(0, 0, 2)))
        daq.stop()
        return out

    def test_single_trace_has_probes_and_no_trace_2(self):
        w1, w2, p1, p2 = self.traces(False)
        self.assertGreater(w1.size, 0)
        self.assertEqual(w2.size, 0)
        self.assertEqual((p1.size, p2.size), (w1.size, w1.size))
        self.assertTrue(set(np.unique(p1)) <= {0, 1} and p1.max() == 1)
        self.assertEqual(int(p2.sum()), 1)          # the trigger: one sample

    def test_dual_trace_gives_trace_2(self):
        w1, w2, p1, _ = self.traces(True)
        self.assertGreater(w2.size, 0)
        self.assertEqual(w2.size, w1.size)
        self.assertEqual(int(w2.max()), 2000)       # the simulated trapezoid
        self.assertEqual(p1.size, w1.size)
