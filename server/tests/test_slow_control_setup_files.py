"""Setup files kept on the DAQ computer: listed, loaded and saved from the
page, so nobody has to carry a file to the browser's computer."""

import json
import os
import shutil
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

from app.readers.slow_control import service, setups
from app.utils import instance


class SetupFilesOnThisComputer(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.m = service.reset_manager(service.Manager(path=os.path.join('conf', 'slow_control.json'),
                                                       write_metrics=lambda p: None))
        self.addCleanup(service.reset_manager, None)
        folder = setups.saved_folder()
        shutil.rmtree(folder, ignore_errors=True)
        self.addCleanup(shutil.rmtree, folder, True)
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.ana, self.olek = self.login('ana'), self.login('olek')

    def names(self):
        r = self.client.get('/slow_control/setups', headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        return {s['name']: s['where'] for s in r.get_json()}

    def test_the_examples_of_the_installation_are_listed_and_load(self):
        self.assertEqual(self.names().get('12C12C'), 'example')
        r = self.client.post('/slow_control/setups/12C12C/load?simulated=1', headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(r.get_json()['added'], ['cDAQ', 'Maxi Gauge', 'Scroll pump', 'Cryopump'])
        self.assertTrue(all(d['port'].startswith('sim:') for d in self.m.devices))

    def test_one_saved_here_is_listed_and_loads_back(self):
        self.client.post('/slow_control/setups/12C12C/load?simulated=1', headers=self.ana)
        r = self.client.put('/slow_control/setups/Bellotti%20hall', headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(self.names()['Bellotti hall'], 'saved')
        with open(os.path.join(setups.saved_folder(), 'Bellotti hall.json')) as f:
            self.assertEqual(len(json.load(f)['devices']), 4)
        for d in list(self.m.devices):
            self.m.remove(d['id'])
        r = self.client.post('/slow_control/setups/Bellotti%20hall/load', headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertEqual(len(self.m.devices), 4)

    def test_only_listed_names(self):
        for name in ('../accounts', 'nothing', '..%2Fx'):
            r = self.client.post(f'/slow_control/setups/{name}/load', headers=self.ana)
            self.assertIn(r.status_code, (404, 400), name)
        self.assertEqual(self.client.put('/slow_control/setups/a%2F..%2Fb', headers=self.ana).status_code, 400)
        self.assertEqual(self.client.put('/slow_control/setups/%20', headers=self.ana).status_code, 400)

    def test_administrators_only(self):
        self.assertEqual(self.client.get('/slow_control/setups', headers=self.olek).status_code, 403)
        self.assertEqual(self.client.post('/slow_control/setups/12C12C/load', headers=self.olek).status_code, 403)
        self.assertEqual(self.client.put('/slow_control/setups/x', headers=self.olek).status_code, 403)

    def test_saved_ones_live_in_the_installation_folder(self):
        self.assertEqual(os.path.dirname(setups.saved_folder()), instance.instance_dir())


if __name__ == '__main__':
    unittest.main()
