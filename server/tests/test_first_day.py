"""
What a new laboratory's first day found, kept found:

* one mistyped run parameter does not cost the run its name, type and the
  other parameters: they are saved and the refused one is named; a decimal
  comma is a decimal point;
* a "Simulated beam current" monitor reads around its own setting;
* a plug-in driver's run (the demo boards' list-mode files) converts to ROOT
  in the layout the Analysis page reads.
"""

import os
import tempfile
import unittest
from datetime import datetime

import numpy as np

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment


class RunParameters(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        from app import db
        from app.models.run_metadata import RunMetadata
        from app.services import run_fields
        self.make('ana', 'admin')
        self.ana = self.login('ana')
        run_fields.save(fields=[{'key': 'beam', 'label': 'Beam current', 'type': 'number', 'unit': 'µA'},
                                {'key': 'target', 'label': 'Target', 'type': 'text'}])
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=0, start_time=datetime(2026, 12, 7, 19, 0)))
            db.session.commit()

    def label(self, parameters):
        return self.client.post('/experiment/add_run_metadata', headers=self.ana, json={
            'run_number': 0, 'target_name': 'First 60Co check', 'run_type': 'calibration',
            'parameters': parameters})

    def stored(self):
        from app.models.run_metadata import RunMetadata
        from app.services import run_fields
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=0).first()
            return run.target_name, run.run_type, run_fields.values(run)

    def test_one_bad_value_does_not_lose_the_rest(self):
        response = self.label({'beam': 'abc', 'target': 'Au foil'})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertIn('beam', response.get_json()['refused'])
        name, kind, values = self.stored()
        self.assertEqual((name, kind), ('First 60Co check', 'calibration'))
        self.assertEqual(values.get('target'), 'Au foil')
        self.assertNotIn('beam', values)

    def test_a_decimal_comma_is_a_point(self):
        response = self.label({'beam': '10,2'})
        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertNotIn('refused', response.get_json())
        self.assertEqual(self.stored()[2].get('beam'), 10.2)


class SimulatedMonitor(unittest.TestCase):
    def test_reads_around_its_own_setting(self):
        from app.hardware.current import monitors
        monitor = monitors._build('simulated', {'beam_current': 30.0}, True, 0)
        monitor.initialize()
        readings = [monitor.get_data() for _ in range(50)]
        self.assertAlmostEqual(float(np.mean(readings)), 30.0, delta=1.0)


class ListModeToRoot(unittest.TestCase):
    def test_a_driver_run_converts_in_the_analysis_layout(self):
        import uproot
        from app.boards.drivers import listmode
        with tempfile.TemporaryDirectory() as folder:
            writer = listmode.ListModeWriter(folder, {'run': 3, 'board': 1, 'board_name': 'Demo'})
            writer.write(listmode.events_array([10, 20, 30], [0, 1, 0], [100, 200, 300]))
            writer.close()
            output = os.path.join(folder, 'run3.root')
            done = listmode.to_root(writer.paths, output)
            self.assertEqual(done['events'], 3)
            self.assertFalse(os.path.exists(output + '.part'))
            with uproot.open(output) as root:
                data = root['Data'].arrays(['Board', 'Channel', 'Timestamp', 'Energy'], library='np')
                self.assertEqual(list(data['Timestamp']), [10_000, 20_000, 30_000])     # ns → ps
                self.assertEqual(list(data['Board']), [1, 1, 1])
                self.assertEqual(list(data['Energy']), [100, 200, 300])
                self.assertIn('TimestampUnit', root)


if __name__ == '__main__':
    unittest.main()
