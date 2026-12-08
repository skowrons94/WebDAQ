"""
Every way a run ends closes its record the same way (runs/close.py): its end
time, who stopped it, the note that says why, when its data stopped, its
charge and its metadata.json. And one writer stores a run's charge.
"""
import ast
import json
import os
import shutil
import unittest
from unittest import mock

from tests import test_auto_restart as _ar
from tests.test_crash_recovery import CURRENT

RUN = _ar.OLD_RUN
DATA_STOPPED = 1_700_000_000


class _Fakes(_ar.AutoRestartTests):
    """The auto-restart's fakes, without its tests."""

    def setUp(self):
        super().setUp()
        self.folder = os.path.join('data', f'run{RUN}')
        os.makedirs(self.folder, exist_ok=True)
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.addCleanup(lambda: [shutil.rmtree(os.path.join('data', f'run{n}'), ignore_errors=True)
                                 for n in (RUN + 1, RUN + 2)])
        self.caen.writer_failure.return_value = DATA_STOPPED

    def assertClosed(self, stopped_by, note, charge=5.0, data_stopped=True):
        row = self.run_meta(RUN)
        self.assertIsNotNone(row.end_time)
        self.assertEqual(row.stopped_by, stopped_by)
        if note:
            self.assertIn(note, row.notes)
        self.assertEqual('stopped being written' in (row.notes or ''), data_stopped)
        self.assertAlmostEqual(row.accumulated_charge, charge, places=3)
        with open(os.path.join(self.folder, 'metadata.json'), encoding='utf-8') as f:
            written = json.load(f)
        self.assertIsNotNone(written['Stop Time'])
        self.assertEqual(written['Stopped By'], stopped_by)
        self.assertEqual(written['Notes'], row.notes)
        self.assertAlmostEqual(written['Accumulated Charge'], charge, places=3)


for _name in [n for n in dir(_ar.AutoRestartTests) if n.startswith('test_')]:
    setattr(_Fakes, _name, None)


class EveryCloseWritesTheSameFields(_Fakes):
    def test_a_stop(self):
        from app.runs import controller
        with self.app.app_context(), self.daq_mgr.run_lock:
            controller.stop('stop', by='ana')
        self.assertClosed('ana', None)

    def test_an_automatic_restart(self):
        from app.runs import controller
        controller.auto_restart('0', 'PLL lock loss')
        self.assertClosed('server', '[AUTO-RESTART] Run stopped due to PLL lock loss on board 0')
        self.assertEqual(self.run_meta(RUN).flag, 'bad')

    def test_a_reset(self):
        from app.runs import controller
        with self.app.app_context():
            controller.reset(by='ana')
        self.assertClosed('ana', '[Ended by a reset of the acquisition.]')

    def test_a_shutdown(self):
        import main
        from tests.test_round11_lifecycle import _EndOfDaqPart
        flask_app = self.daq_mgr.flask_app
        self.daq_mgr.flask_app = self.app                 # importing main set its own
        with mock.patch.object(main, 'app', self.app), \
                mock.patch.object(self.daq_mgr, 'cleanup', side_effect=_EndOfDaqPart):
            try:
                main.cleanup_on_shutdown()
            except _EndOfDaqPart:
                pass
            finally:
                if self.daq_mgr.run_lock.locked():
                    self.daq_mgr.run_lock.release()
        self.daq_mgr.flask_app = flask_app
        self.assertClosed('server', '[Ended by a shutdown of the DAQ server.]')

    def test_the_startup_recovery(self):
        from datetime import datetime
        from app import db
        from app.models.run_metadata import RunMetadata
        from app.runs import recovery
        with open(os.path.join(self.folder, 'current.txt'), 'w') as f:
            f.write(CURRENT)
        self.daq_mgr.daq_state['running'] = False
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=RUN).first().start_time = datetime(2026, 3, 14, 8)
            db.session.commit()
            self.assertEqual(recovery.close_left_open(self.daq_mgr), RUN)
        self.assertClosed('server', recovery.LEFT_OPEN_NOTE, charge=20.0, data_stopped=False)
        self.assertEqual(self.daq_mgr.get_run_number(), RUN + 1)


class OneChargeWriter(unittest.TestCase):
    def test_only_runs_records_stores_a_runs_charge(self):
        app = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'app')
        writers = set()
        for folder, _dirs, names in os.walk(app):
            for name in (n for n in names if n.endswith('.py')):
                path = os.path.join(folder, name)
                with open(path, encoding='utf-8') as f:
                    tree = ast.parse(f.read())
                for node in ast.walk(tree):
                    if isinstance(node, ast.Assign):
                        for target in node.targets:
                            if (isinstance(target, ast.Attribute) and target.attr == 'accumulated_charge'
                                    and not (isinstance(target.value, ast.Name) and target.value.id == 'self')):
                                writers.add(os.path.relpath(path, app).replace(os.sep, '/'))
        self.assertEqual(writers, {'runs/records.py'})


if __name__ == '__main__':
    unittest.main()
