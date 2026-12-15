"""
Where conversions write their ROOT files and in which timestamp unit, kept on
the server for everyone (conf/conversion.json): the run page and the Analysis
page convert with the same choice, and every reader finds the files there.
"""

import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from app.runs import convert as run_convert, files as run_files
from app.runs.convert import ConversionManager


class _InTmp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        os.makedirs(os.path.join(self.tmp, "conf"))
        self.run_dir = os.path.join(self.tmp, "data", "run7")
        os.makedirs(self.run_dir)
        open(os.path.join(self.run_dir, "run_7_0000.caendat"), "wb").close()
        self.cwd = os.getcwd()
        os.chdir(self.tmp)
        self.addCleanup(self._restore)

    def _restore(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.tmp, ignore_errors=True)


class SettingsTests(_InTmp):

    def test_defaults_are_next_to_the_data_in_ps(self):
        self.assertEqual(run_files.conversion_settings(), {"root_dir": "", "ts_unit": "ps"})
        self.assertEqual(run_files.root_output(7), os.path.join(run_files.run_dir(7), "run7.root"))

    def test_a_folder_is_created_and_remembered(self):
        folder = os.path.join(self.tmp, "roots", "new")
        saved, problem = run_files.save_conversion_settings({"root_dir": folder})
        self.assertIsNone(problem)
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(run_files.conversion_settings()["root_dir"], folder)
        self.assertEqual(run_files.root_output(7, coincidences=True), os.path.join(folder, "run7_coinc.root"))

    def test_a_relative_folder_is_refused(self):
        saved, problem = run_files.save_conversion_settings({"root_dir": "roots"})
        self.assertIsNone(saved)
        self.assertIn("full path", problem)

    def test_an_unknown_unit_is_refused_and_raw_is_kept(self):
        self.assertIsNotNone(run_files.save_conversion_settings({"ts_unit": "fortnight"})[1])
        run_files.save_conversion_settings({"ts_unit": "raw"})
        self.assertEqual(run_files.conversion_settings()["ts_unit"], "raw")

    def test_an_empty_folder_goes_back_to_the_run_directory(self):
        run_files.save_conversion_settings({"root_dir": os.path.join(self.tmp, "roots")})
        run_files.save_conversion_settings({"root_dir": ""})
        self.assertEqual(run_files.root_folder(7), run_files.run_dir(7))


class ConversionTests(_InTmp):

    def _convert(self, options):
        manager = ConversionManager()
        manager._capabilities = {key: True for key in (
            "ts_unit", "compression", "ignore_fail", "header_boards", "algo", "buffer", "wave",
            "force_dual_trace", "ignore_psd_boards", "verbose", "wdqc")}
        recorded = {}

        def fake_run(cmd, **kwargs):
            recorded["cmd"] = cmd
            return mock.Mock(returncode=0, stdout="", stderr="")

        class Thread:   # start() runs the job at once
            def __init__(self, target, args, **kwargs):
                self.target, self.args = target, args

            def start(self):
                self.target(*self.args)

        with mock.patch.object(run_convert.subprocess, "run", side_effect=fake_run), \
             mock.patch.object(run_convert.shutil, "which", return_value="/usr/bin/RUReader"), \
             mock.patch.object(run_convert.threading, "Thread", Thread):
            started, message = manager.start(7, options)
        return started, message, recorded.get("cmd")

    def test_the_output_goes_to_the_chosen_folder(self):
        folder = os.path.join(self.tmp, "roots")
        run_files.save_conversion_settings({"root_dir": folder})
        started, _, cmd = self._convert({})
        self.assertTrue(started)
        self.assertEqual(cmd[cmd.index("-o") + 1], os.path.join(folder, "run7.root"))

    def test_the_remembered_unit_is_used_when_none_is_sent(self):
        run_files.save_conversion_settings({"ts_unit": "raw"})
        _, _, cmd = self._convert({})
        self.assertEqual(cmd[cmd.index("-t") + 1], "raw")
        _, _, cmd = self._convert({"ts_unit": "ns"})
        self.assertEqual(cmd[cmd.index("-t") + 1], "ns")

    def test_a_missing_folder_refuses_rather_than_writing_elsewhere(self):
        folder = os.path.join(self.tmp, "roots")
        run_files.save_conversion_settings({"root_dir": folder})
        os.rmdir(folder)    # a disk not mounted
        started, message, cmd = self._convert({})
        self.assertFalse(started)
        self.assertIn("does not exist", message)
        self.assertIsNone(cmd)


class FindingTests(_InTmp):

    def test_a_file_in_the_folder_is_listed_with_its_path(self):
        folder = os.path.join(self.tmp, "roots")
        run_files.save_conversion_settings({"root_dir": folder})
        Path(folder, "run7.root").write_bytes(b"x")
        Path(folder, "run8.root").write_bytes(b"x")      # another run's
        root = run_files.list_files(7)["root"]
        self.assertEqual([(f["name"], f["path"]) for f in root], [("run7.root", os.path.join(folder, "run7.root"))])

    def test_the_newer_of_two_copies_counts_once(self):
        folder = os.path.join(self.tmp, "roots")
        run_files.save_conversion_settings({"root_dir": folder})
        old = Path(self.run_dir, "run7.root"); old.write_bytes(b"old")
        os.utime(old, (time.time() - 100, time.time() - 100))
        Path(folder, "run7.root").write_bytes(b"new")
        root = run_files.converted_root(run_files.list_files(7))
        self.assertEqual([f["path"] for f in root], [os.path.join(folder, "run7.root")])

    def test_analysis_reads_from_the_folder(self):
        from app.services import analysis
        from app.runs import directories
        folder = os.path.join(self.tmp, "roots")
        run_files.save_conversion_settings({"root_dir": folder})
        Path(folder, "run7.root").write_bytes(b"x")
        with mock.patch.object(directories, "DATA_DIR", os.path.join(self.tmp, "data")):
            paths = analysis.root_paths(7)
        self.assertEqual(paths, [Path(folder, "run7.root")])


if __name__ == "__main__":
    unittest.main()
