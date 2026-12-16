"""
What a laboratory sets for its installation, and what is no longer built in.

* The name and the modules in use are the installation's (site.json), changed
  by an administrator only; anyone may read them (the login page shows the name).
* An experiment configured the way the laboratory's set-up is can be saved as
  the template every new experiment starts from — without the board list, the
  run number, or the charge a target has seen.
* The built-in defaults name nobody's instrument: a new experiment measures no
  current until told with what, and no server name is assumed.
* The run types are the experiment's own.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                                   # noqa: E402
from app.services import monitoring, run_fields, site   # noqa: E402
from app.logbook import run_report   # noqa: E402
from app.services.run_fields import RunFieldError            # noqa: E402
from app.services.site import SiteError                      # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402
from app.readers.current.none import NoCurrentController         # noqa: E402


class InItsOwnInstallation(unittest.TestCase):
    """A scratch installation directory and working directory per test."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self._tmp.name, 'home')
        self.work = os.path.join(self._tmp.name, 'work')
        os.makedirs(os.path.join(self.work, 'conf'))
        os.chdir(self.work)
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def write(self, name, content):
        with open(os.path.join('conf', name), 'w') as f:
            json.dump(content, f)

    def read(self, path):
        with open(path) as f:
            return json.load(f)


class SettingsTests(InItsOwnInstallation):
    def test_an_installation_that_set_nothing_has_everything_on(self):
        settings = site.load()
        self.assertEqual(settings['name'], 'WebDAQ')        # the program's own, no laboratory's
        self.assertEqual(set(settings['modules']), set(site.MODULES))
        self.assertTrue(all(settings['modules'].values()))

    def test_what_is_changed_is_kept_and_the_rest_stays(self):
        site.save({'name': '  Felsenkeller   DAQ '})
        site.save({'modules': {'elog': False}})
        settings = site.load()
        self.assertEqual(settings['name'], 'Felsenkeller DAQ')
        self.assertFalse(settings['modules']['elog'])
        self.assertTrue(settings['modules']['monitoring'])

    def test_refusals(self):
        for bad in ({'name': ''}, {'name': 'x' * 41}, {'name': 5}, {'modules': {'teleporter': True}},
                    {'modules': {'elog': 'no'}}, {'modules': []}, 'text', None):
            with self.assertRaises(SiteError, msg=bad):
                site.save(bad)
        self.assertFalse(os.path.exists(os.path.join(self.home, 'site.json')))

    def test_a_file_from_another_version_or_edited_into_nonsense_is_survived(self):
        os.makedirs(self.home, exist_ok=True)
        path = os.path.join(self.home, 'site.json')
        with open(path, 'w') as f:
            json.dump({'name': 'Lab', 'modules': {'elog': False, 'from_the_future': True}}, f)
        settings = site.load()
        self.assertEqual((settings['name'], settings['modules']['elog']), ('Lab', False))
        with open(path, 'w') as f:
            f.write('{not json')
        with self.assertLogs('app.services.site', level='ERROR'):
            self.assertEqual(site.load()['name'], 'WebDAQ')


    def test_the_symbol_next_to_the_name_is_one_of_the_offered_ones(self):
        self.assertEqual(site.load()['symbol'], 'activity')
        site.save({'name': 'LunaDAQ', 'symbol': 'moon-star'})
        self.assertEqual((site.load()['name'], site.load()['symbol']), ('LunaDAQ', 'moon-star'))
        for bad in ('teleporter', '', 5, None):
            with self.assertRaises(SiteError, msg=bad):
                site.save({'symbol': bad})
        self.assertEqual(site.load()['symbol'], 'moon-star')
        # One edited into nonsense is the default, the name stays.
        with open(os.path.join(self.home, 'site.json')) as f:
            stored = json.load(f)
        with open(os.path.join(self.home, 'site.json'), 'w') as f:
            json.dump({**stored, 'symbol': 'teleporter'}, f)
        self.assertEqual((site.load()['name'], site.load()['symbol']), ('LunaDAQ', 'activity'))

    def test_every_offered_symbol_is_drawn_by_the_pages(self):
        pages = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                             'frontend', 'src', 'lib', 'site-symbols.ts')
        with open(pages, encoding='utf-8') as f:
            drawn = f.read()
        for key in site.SYMBOLS:
            self.assertIn(f"'{key}':", drawn, key)


class TemplateTests(InItsOwnInstallation):
    def test_a_new_experiment_starts_from_what_the_laboratory_saved(self):
        self.write('current.json', {'module_type': 'tetramm', 'tetramm_ip': '10.1.2.3', 'total_accumulated': 1234.5})
        self.write('stats.json', {'graphite_host': 'labserver', 'graphite_port': 80})
        self.write('run_fields.json', {'fields': [], 'run_types': [{'value': 'beam', 'label': 'Beam'}]})
        self.write('settings.json', {'run': 57, 'boards': [{'id': 0}]})
        self.write('histograms.json', {'layout': 'of this experiment'})
        self.assertEqual(site.save_template(),
                         ['current.json', 'run_fields.json', 'stats.json'])

        new = os.path.join(self._tmp.name, 'next-experiment', 'conf')
        self.assertEqual(sorted(site.apply_template(new)), ['current.json', 'run_fields.json', 'stats.json'])
        current = self.read(os.path.join(new, 'current.json'))
        self.assertEqual(current['tetramm_ip'], '10.1.2.3')
        # Not the charge the old target has seen...
        self.assertEqual(current['total_accumulated'], 0)
        # ...nor the boards, the run number or the dashboard of that experiment.
        self.assertEqual(sorted(os.listdir(new)), ['current.json', 'run_fields.json', 'stats.json'])
        # And the experiment it was saved from is untouched.
        self.assertEqual(self.read('conf/current.json')['total_accumulated'], 1234.5)

    def test_an_experiment_that_has_its_own_settings_keeps_them(self):
        self.write('current.json', {'module_type': 'tetramm', 'tetramm_ip': '10.1.2.3'})
        self.write('stats.json', {'graphite_host': 'labserver'})
        site.save_template()
        other = os.path.join(self._tmp.name, 'other', 'conf')
        os.makedirs(other)
        with open(os.path.join(other, 'current.json'), 'w') as f:
            json.dump({'module_type': 'rbd9103'}, f)
        self.assertEqual(site.apply_template(other), ['stats.json'])
        self.assertEqual(self.read(os.path.join(other, 'current.json')), {'module_type': 'rbd9103'})

    def test_an_experiment_that_was_started_before_is_left_alone(self):
        # It never set up a logbook: it must not be handed the laboratory's.
        self.write('elog_settings.json', {'url': 'https://elog', 'password': 'secret'})
        self.write('current.json', {'module_type': 'none'})
        site.save_template()
        old = os.path.join(self._tmp.name, 'last-year', 'conf')
        os.makedirs(old)
        with open(os.path.join(old, 'settings.json'), 'w') as f:
            json.dump({'run': 412, 'boards': []}, f)
        self.assertEqual(site.apply_template(old), [])
        self.assertEqual(os.listdir(old), ['settings.json'])

    def test_a_damaged_settings_file_is_said_not_a_server_error(self):
        with open('conf/current.json', 'w') as f:
            f.write('{not json')
        with self.assertRaises(SiteError):
            site.save_template()

    def test_saving_again_replaces_the_template_as_a_whole(self):
        self.write('current.json', {'module_type': 'none'})
        self.write('elog_settings.json', {'url': 'https://elog', 'password': 'secret'})
        site.save_template()
        os.remove('conf/elog_settings.json')
        self.assertEqual(site.save_template(), ['current.json'])
        self.assertEqual(site.template_files(), ['current.json'])
        site.clear_template()
        self.assertEqual(site.template_files(), [])
        self.assertEqual(site.apply_template(os.path.join(self._tmp.name, 'n', 'conf')), [])

    def test_the_template_is_private_and_what_it_gives_is_not(self):
        self.write('elog_settings.json', {'url': 'https://elog', 'password': 'secret'})
        site.save_template()
        if os.name == 'posix':
            stored = os.path.join(site.template_dir(), 'elog_settings.json')
            self.assertEqual(os.stat(stored).st_mode & 0o077, 0)
            self.assertEqual(os.stat(site.template_dir()).st_mode & 0o077, 0)

    def test_nothing_to_save_is_said(self):
        with self.assertRaises(SiteError):
            site.save_template()
        self.assertEqual(site.template_files(), [])


class NothingBuiltInTests(unittest.TestCase):
    def test_no_laboratorys_addresses_are_in_the_defaults(self):
        import inspect
        from app.readers.current import routes, service as current, tetramm
        from app.services import grafana_client, stats_manager
        self.assertEqual(monitoring.DEFAULT_HOSTS, ('localhost',))
        self.assertIn('localhost', grafana_client.DEFAULT_URL)
        self.assertEqual(inspect.signature(stats_manager.StatsManager).parameters['graphite_host'].default,
                         'localhost')
        for module in (current, routes, tetramm, stats_manager, grafana_client, monitoring):
            source = inspect.getsource(module)
            for address in ('169.254.145.10', '172.18.9.54', 'usbserial-A50285BI'):
                self.assertFalse(address in source, f'{address} in {module.__name__}')

    def test_asking_it_for_something_a_module_may_lack_gives_the_default(self):
        nothing = NoCurrentController()
        self.assertIsNone(getattr(nothing, 'acquisition_interval', None))
        self.assertEqual(float(getattr(nothing, 'uncovered_s', 0.0) or 0.0), 0.0)
        self.assertEqual(len(nothing.get_data_array()), 0)

    def test_no_current_module_behaves_as_a_device_that_is_not_there(self):
        nothing = NoCurrentController()
        self.assertFalse(nothing.is_connected())
        self.assertFalse(nothing.is_acquiring)
        self.assertEqual((nothing.get_data(), nothing.get_history(), nothing.get_accumulated_charge()),
                         (0.0, [], 0.0))
        # Whatever a caller tells a device to do is accepted and does nothing.
        nothing.initialize(); nothing.set_save_data(True, './'); nothing.set_accumulating(True)
        nothing.reset(); nothing.disconnect(); nothing.set_ip('1.2.3.4')
        self.assertIsNone(nothing.acquisition_thread)
        # The lifetime charge of an experiment that had a module before is kept.
        nothing.set_total_accumulated_charge(42)
        self.assertEqual(nothing.get_total_accumulated_charge(), 42.0)


class RunTypeTests(InItsOwnInstallation):
    def test_an_experiment_that_chose_nothing_has_the_four_it_always_had(self):
        self.assertEqual([t['value'] for t in run_fields.load_run_types()],
                         ['longrun', 'scan', 'background', 'calibration'])
        self.assertFalse(run_fields.beam_is_on('background'))
        self.assertTrue(run_fields.beam_is_on('scan'))

    def test_the_experiment_chooses_its_own(self):
        saved = run_fields.save(run_types=[{'value': 'source', 'label': 'Source', 'beam': False},
                                           {'value': 'in-beam', 'label': 'In beam'}])
        self.assertEqual(saved['run_types'][1], {'value': 'in-beam', 'label': 'In beam', 'beam': True})
        self.assertFalse(run_fields.beam_is_on('source'))
        self.assertEqual(run_fields.run_type_label('source'), 'Source')
        # A type a run recorded before the list changed: shown as it is, beam assumed on.
        self.assertEqual(run_fields.run_type_label('longrun'), 'longrun')
        self.assertTrue(run_fields.beam_is_on('longrun'))

    def test_parameters_and_types_are_saved_independently(self):
        run_fields.save(fields=[{'key': 'gas_pressure', 'label': 'Gas pressure', 'unit': 'mbar'}])
        run_fields.save(run_types=[{'value': 'source', 'label': 'Source'}])
        both = run_fields.load_all()
        self.assertEqual([f['key'] for f in both['fields']], ['gas_pressure'])
        self.assertEqual([t['value'] for t in both['run_types']], ['source'])
        run_fields.save(fields=[])
        self.assertEqual([t['value'] for t in run_fields.load_run_types()], ['source'])

    def test_refusals(self):
        for bad in ([], [{'value': 'Long Run', 'label': 'x'}], [{'value': 'a'}, {'value': 'a'}],
                    [{'label': 'no value'}], ['scan'], 'scan', [{'value': 'x' * 33}]):
            with self.assertRaises(RunFieldError, msg=bad):
                run_fields.save(run_types=bad)

    def test_a_bad_list_of_one_kind_does_not_lose_the_other(self):
        self.write('run_fields.json', {'fields': [{'key': 'gas_pressure', 'label': 'Gas pressure'}],
                                       'run_types': [{'value': 'Not Valid'}]})
        with self.assertLogs('app.services.run_fields', level='ERROR'):
            both = run_fields.load_all()
        self.assertEqual([f['key'] for f in both['fields']], ['gas_pressure'])
        self.assertEqual(len(both['run_types']), 4)


class RouteTests(InItsOwnInstallation):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
        cls.client = cls.app.test_client()

    def test_anyone_reads_the_name_and_modules_and_nothing_else(self):
        body = self.client.get('/site').get_json()
        self.assertEqual(set(body), {'name', 'modules', 'organisation', 'accent', 'logo', 'symbol',
                                     'time_zone', 'date_format', 'registration'})

    def test_only_an_administrator_changes_the_installation(self):
        for method, url in (('GET', '/site/settings'), ('PUT', '/site/settings'),
                            ('POST', '/site/template'), ('DELETE', '/site/template')):
            self.assertEqual(self.client.open(url, method=method, headers=self.operator, json={}).status_code,
                             403, f'{method} {url}')
        changed = self.client.put('/site/settings', headers=self.admin,
                                  json={'name': 'Lab DAQ', 'modules': {'sis3316': False}})
        self.assertEqual(changed.status_code, 200, changed.get_json())
        self.assertEqual(self.client.get('/site').get_json()['name'], 'Lab DAQ')
        self.assertFalse(self.client.get('/site').get_json()['modules']['sis3316'])
        described = self.client.get('/site/settings', headers=self.admin).get_json()
        self.assertEqual([m['key'] for m in described['available_modules']], list(site.MODULES))

    def test_a_bad_change_is_a_400_that_says_why(self):
        response = self.client.put('/site/settings', headers=self.admin, json={'modules': {'x': True}})
        self.assertEqual(response.status_code, 400)
        self.assertIn('Not a module', response.get_json()['message'])

    def test_the_template_is_saved_and_cleared_from_the_page(self):
        self.assertEqual(self.client.post('/site/template', headers=self.admin).status_code, 400)
        self.write('current.json', {'module_type': 'none'})
        saved = self.client.post('/site/template', headers=self.admin)
        self.assertEqual(saved.get_json(), {'template': ['current.json']})
        self.assertEqual(self.client.delete('/site/template', headers=self.admin).get_json(), {'template': []})

    def test_the_run_types_travel_with_the_run_parameters(self):
        got = self.client.get('/experiment/run_fields', headers=self.operator).get_json()
        self.assertEqual(len(got['run_types']), 4)
        fields_before = got['fields']
        put = self.client.put('/experiment/run_fields', headers=self.operator,
                              json={'run_types': [{'value': 'source', 'label': 'Source', 'beam': False}]})
        self.assertEqual(put.status_code, 200, put.get_json())
        got = self.client.get('/experiment/run_fields', headers=self.operator).get_json()
        self.assertEqual([t['value'] for t in got['run_types']], ['source'])
        self.assertEqual(got['fields'], fields_before)    # the parameters were not touched
        for body in ({}, {'run_types': []}, {'other': 1}):
            self.assertEqual(self.client.put('/experiment/run_fields', headers=self.operator,
                                             json=body).status_code, 400, body)


if __name__ == '__main__':
    unittest.main()
