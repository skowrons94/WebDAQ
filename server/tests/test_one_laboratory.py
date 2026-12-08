"""
Nothing here may assume one laboratory, its accelerator or its computers.

What this file keeps true (each of these was a default or a behaviour that
only fitted the laboratory the program was first written for):

* the analysis reads whichever run parameter the experiment chose, not "the
  terminal and the probe voltage", and a workflow saved before still computes
  what it computed;
* a logbook draft, the run's metadata.json and the RO-Crate carry the
  experiment's own parameters and a terminal voltage only where a run has one;
* the installation has a name, an organisation, a logo and an accent colour of
  its own; the logo is checked by what it is, and an SVG is only a drawing;
* times leave the server with their offset from UTC, and how the pages show
  them is the installation's choice;
* a script sends its values with an API token;
* a server that listens on one address only can be stopped cleanly;
* the hints and examples a page shows fit the system the server runs on.
"""

import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app, db                               # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.routes import analysis as analysis_routes           # noqa: E402
from app.readers.current import service as current_routes             # noqa: E402
from app.routes import ui                                    # noqa: E402
from app.services import analysis, run_fields, site   # noqa: E402
from app.logbook import run_report   # noqa: E402
from app.services.run_metadata_snapshot import build_run_metadata_snapshot  # noqa: E402
from app.services.site import SiteError                      # noqa: E402
from app.utils import control_token, platform_hints, times   # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
RUN = 990301
PRESSURE = {'key': 'gas_pressure', 'label': 'Gas pressure', 'type': 'number', 'unit': 'mbar'}
POSITION = {'key': 'source_position', 'label': 'Source position', 'type': 'number', 'unit': 'mm'}
CREW = {'key': 'shift_crew', 'label': 'Shift crew', 'type': 'text'}

PNG = b'\x89PNG\r\n\x1a\n' + b'\x00' * 200
SVG = (b'<?xml version="1.0" encoding="UTF-8"?>\n<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 24 24">'
       b'<defs><linearGradient id="g"><stop offset="0" stop-color="#b4235a"/></linearGradient></defs>'
       b'<path d="M2 12h4l3-8 4 16 3-8h6" fill="none" stroke="url(#g)" stroke-width="2"/>'
       b'<text x="2" y="22" font-size="4">LAB</text></svg>')


class InAScratchDirectory(unittest.TestCase):
    """conf/ and the installation directory: each test its own."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)
        self.home = os.path.join(self._tmp.name, 'home')
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': self.home})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        os.chdir(self._cwd)
        self._tmp.cleanup()


# ── The analysis reads the experiment's own run parameters ───────────────────

class AnalysisParameters(unittest.TestCase):
    def metadata(self, **parameters):
        return {n: {'complete': True, 'start_time': f'2026-01-0{n}T10:00:00',
                    'parameters': {key: values[n - 1] for key, values in parameters.items()
                                   if values[n - 1] is not None}}
                for n in (1, 2, 3)}

    def test_a_query_filters_on_the_parameter_it_names(self):
        metadata = self.metadata(gas_pressure=[0.2, 0.35, 0.5], source_position=[10, 20, None])
        self.assertEqual(analysis.resolve_runs({'parameter': 'gas_pressure', 'voltage_min': '0.3'}, metadata), [2, 3])
        self.assertEqual(analysis.resolve_runs(
            {'parameter': 'source_position', 'voltage_min': '5', 'voltage_max': '15'}, metadata), [1])
        # A run that recorded no value is not inside any range.
        self.assertEqual(analysis.resolve_runs({'parameter': 'source_position', 'voltage_min': '0'}, metadata), [1, 2])

    def test_a_range_without_a_parameter_is_asked_for_one(self):
        metadata = self.metadata(gas_pressure=[0.2, 0.35, 0.5])
        with self.assertRaisesRegex(analysis.AnalysisError, 'Choose the run parameter'):
            analysis.resolve_runs({'voltage_min': '100'}, metadata)

    def test_a_query_saved_before_still_means_the_terminal_voltage(self):
        metadata = self.metadata(terminal_voltage=[100, 200, 300])
        self.assertEqual(analysis.resolve_runs({'voltage_min': '150', 'voltage_max': '250'}, metadata), [2])
        # As the snapshot of before carried it: at the top level of the row.
        old = {1: dict(complete=True, start_time='2026-01-01T10:00:00', terminal_voltage=100),
               2: dict(complete=True, start_time='2026-01-02T10:00:00', terminal_voltage=200)}
        self.assertEqual(analysis.resolve_runs({'voltage_min': '150'}, old), [2])

    def test_only_numbers_are_read(self):
        row = {'parameters': {'shift_crew': 'A', 'flag': True, 'x': float('nan'), 'y': 2}}
        self.assertEqual([analysis.run_parameter(row, key) for key in ('shift_crew', 'flag', 'x', 'y', 'none')],
                         [None, None, None, 2.0, None])
        # A key of the same name at the top level is not a parameter (charge_uC, run_number ...).
        self.assertIsNone(analysis.run_parameter({'charge_uC': 5}, 'charge_uC'))

    def test_the_node_has_no_accelerators_numbers_built_in(self):
        spec = analysis.CATALOG['beam_energy']
        self.assertEqual((spec['params']['scale']['default'], spec['params']['offset']['default']), (1, 0))
        self.assertEqual((spec['params']['parameter']['default'], spec['params']['add']['default']), ('', ''))
        for text in (spec['label'], spec['description'], *(p['label'] for p in spec['params'].values())):
            for word in ('terminal', 'probe', 'kV', 'keV'):
                self.assertNotIn(word, text)
        for text in json.dumps(analysis.CATALOG['load_runs']).lower(), json.dumps(analysis.CATALOG['plot']).lower():
            self.assertNotIn('voltage (', text)
            self.assertNotIn('beam energy', text)

    def graph(self, **params):
        where = {'x': 0, 'y': 0}
        return {'version': 1, 'nodes': [
            {'id': 'runs', 'kind': 'load_runs', 'position': where, 'params': {'runs': '1'}},
            {'id': 'db', 'kind': 'database', 'position': where, 'params': {}},
            {'id': 'beam', 'kind': 'beam_energy', 'position': where, 'params': params}],
            'edges': [
                {'id': 'e1', 'source': 'runs', 'target': 'beam', 'sourceHandle': 'events', 'targetHandle': 'events'},
                {'id': 'e2', 'source': 'db', 'target': 'beam', 'sourceHandle': 'metadata', 'targetHandle': 'metadata'}]}

    def test_a_workflow_saved_before_keeps_the_calibration_it_relied_on(self):
        # It named neither a parameter nor, perhaps, its scale and offset.
        params = _node_params(analysis.validate_graph(self.graph()), 'beam')
        self.assertEqual((params['scale'], params['offset']), (0.9933, -0.41))
        params = _node_params(analysis.validate_graph(self.graph(scale=2, offset=1)), 'beam')
        self.assertEqual((params['scale'], params['offset']), (2, 1))
        # A node that names its parameter is a new one: nothing of then.
        params = _node_params(analysis.validate_graph(self.graph(parameter='gas_pressure')), 'beam')
        self.assertEqual((params['scale'], params['offset']), (1, 0))


def _node_params(validated, ident):
    """The checked parameters of one node, whatever shape validate_graph returns."""
    stack = [validated]
    while stack:
        item = stack.pop()
        if isinstance(item, dict):
            node = item.get(ident)
            if isinstance(node, dict) and isinstance(node.get('params'), dict):
                return node['params']
            stack.extend(item.values())
        elif isinstance(item, (list, tuple)):
            stack.extend(item)
    raise AssertionError(f'{ident} is not in what validate_graph returned')


class AnalysisPage(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        run_fields.save(fields=[PRESSURE, POSITION, CREW])
        with self.app.app_context():
            RunMetadata.query.filter(RunMetadata.run_number.in_([RUN, RUN + 1])).delete(synchronize_session=False)
            new = RunMetadata(run_number=RUN, start_time=datetime(2026, 3, 1, 10), end_time=datetime(2026, 3, 1, 11))
            run_fields.apply(new, {'gas_pressure': 0.35, 'shift_crew': 'A'})
            # A run from before the list: only its columns.
            old = RunMetadata(run_number=RUN + 1, start_time=datetime(2020, 3, 1, 10),
                              end_time=datetime(2020, 3, 1, 11), terminal_voltage=380.0, probe_voltage=10.0)
            db.session.add_all([new, old])
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            RunMetadata.query.filter(RunMetadata.run_number.in_([RUN, RUN + 1])).delete(synchronize_session=False)
            db.session.commit()
        super().tearDown()

    def test_the_snapshot_carries_every_runs_parameters(self):
        with self.app.app_context():
            snapshot = analysis_routes.metadata_snapshot()
        self.assertEqual(snapshot[RUN]['parameters'], {'gas_pressure': 0.35, 'shift_crew': 'A'})
        self.assertEqual(snapshot[RUN + 1]['parameters'], {'terminal_voltage': 380.0, 'probe_voltage': 10.0})
        self.assertNotIn('terminal_voltage', snapshot[RUN])

    def test_the_page_is_offered_the_experiments_number_parameters(self):
        context = self.client.get('/analysis/context', headers=self.auth).get_json()
        offered = {p['key']: p for p in context['run_parameters']}
        # Its own numbers (not the text one), and what older runs here recorded.
        self.assertEqual(offered['gas_pressure'], {'key': 'gas_pressure', 'label': 'Gas pressure', 'unit': 'mbar'})
        self.assertIn('source_position', offered)
        self.assertNotIn('shift_crew', offered)
        self.assertIn('terminal_voltage', offered)
        options = context['catalog']['beam_energy']['params']['parameter']['options']
        self.assertEqual(options[0], '')
        self.assertEqual(set(options[1:]), set(offered))
        self.assertEqual(context['catalog']['load_runs']['params']['parameter']['options'], options)
        # The catalogue the server checks against is not narrowed by one experiment's list.
        self.assertNotIn('options', analysis.CATALOG['beam_energy']['params']['parameter'])

    def test_a_query_from_the_page(self):
        def ask(**fields):
            return self.client.post('/analysis/query', headers=self.auth, json=fields)
        found = ask(parameter='gas_pressure', voltage_min='0.3', voltage_max='0.4')
        self.assertEqual(found.status_code, 200, found.get_json())
        self.assertIn(RUN, found.get_json()['runs'])
        self.assertNotIn(RUN + 1, found.get_json()['runs'])
        self.assertIn(RUN + 1, ask(voltage_min='300').get_json()['runs'])        # as before: the terminal voltage
        self.assertEqual(ask(parameter=7).status_code, 400)


# ── What a run says about itself ─────────────────────────────────────────────

class _Run:
    """What the composer and the snapshot read of a run record."""
    run_number = 42
    start_time = datetime(2026, 7, 29, 10, 0, 0)
    end_time = datetime(2026, 7, 29, 10, 30, 0)
    run_type = 'calibration'
    target_name = 'Co-60'
    accumulated_charge = None
    user_id = None
    username = 'ada'
    notes = None
    flag = 'unknown'
    sync_mode = None
    identifier = None
    doi = None
    terminal_voltage = None
    probe_voltage = None
    parameters = None

    def get_board_info(self):
        return []

    def get_software_versions(self):
        return {}


class WhatARunSaysOfItself(InAScratchDirectory):
    def run_with(self, values, fields, **columns):
        run = _Run()
        for key, value in columns.items():
            setattr(run, key, value)
        if values:
            run_fields.apply(run, values, run_fields.clean_fields(fields))
        return run

    def facts(self, **more):
        return {'run_number': 42, 'duration_s': 1800.0, 'current': {}, 'stats': {}, 'rois': {}, 'files': {},
                'snapshot': {}, **more}

    def mapped(self, run, *labels):
        return run_report._map_attributes(run, self.facts(), [{'label': label, 'name': label} for label in labels])

    def test_a_draft_fills_the_logbooks_fields_from_the_experiments_parameters(self):
        run = self.run_with({'gas_pressure': 0.35, 'shift_crew': 'night'}, [PRESSURE, CREW])
        mapped = self.mapped(run, 'Gas Pressure (mbar)', 'Shift crew', 'Terminal Voltage (kV)',
                             'Extraction Voltage (kV)', 'Target')
        self.assertEqual(mapped, {'Gas Pressure (mbar)': '0.35', 'Shift crew': 'night', 'Target': 'Co-60'})
        # A run that has the voltages fills the fields that ask for them, as before.
        old = self.run_with({}, [], terminal_voltage=380.0, probe_voltage=10.5)
        self.assertEqual(self.mapped(old, 'Terminal Voltage (kV)', 'Extraction Voltage (kV)'),
                         {'Terminal Voltage (kV)': '380', 'Extraction Voltage (kV)': '10.5'})

    def test_a_draft_is_signed_by_the_installation_and_names_no_accelerator(self):
        site.save({'name': 'Tandem DAQ'})
        run = self.run_with({'gas_pressure': 0.35}, [PRESSURE])
        stats = {'available': True, 'metrics': [
            {'name': 'Vacuum', 'recorded': True, 'min': 2.4e-6, 'mean': 2.5e-6, 'max': 2.6e-6},
            {'name': 'Cooling flow', 'recorded': False, 'min': 0, 'mean': 0, 'max': 0}]}
        text = run_report._build_text(run, self.facts(stats=stats))
        self.assertIn('Monitored values', text)
        self.assertIn('No readings logged: Cooling flow', text)
        self.assertNotIn('Accelerator', text)
        self.assertNotIn('Terminal', text)
        self.assertIn('Gas pressure', text)
        self.assertIn('0.35 mbar', text)
        self.assertTrue(text.splitlines()[-1].startswith('-- drafted by Tandem DAQ from '), text.splitlines()[-1])
        # Start and stop say which clock they are on.
        self.assertRegex(text, r'Start\s+2026-07-29 10:00:00 [+-]\d{4}')

    def test_a_logbook_attribute_is_filled_from_the_parameter_it_names(self):
        run = self.run_with({'gas_pressure': 0.35, 'source_position': 12, 'shift_crew': 'night'},
                            [PRESSURE, POSITION, CREW])
        recorded = run_fields.entries(run)
        self.assertEqual(run_report._parameter_for('gas pressure mbar', recorded)['value'], 0.35)
        self.assertEqual(run_report._parameter_for('source position', recorded)['value'], 12.0)
        self.assertEqual(run_report._parameter_for('source_position'.replace('_', ' '), recorded)['value'], 12.0)
        self.assertEqual(run_report._parameter_for('shift crew', recorded)['value'], 'night')
        # Not by a word they merely share, and nothing for what was not recorded.
        self.assertIsNone(run_report._parameter_for('source', recorded))
        self.assertIsNone(run_report._parameter_for('pressure', recorded))
        self.assertIsNone(run_report._parameter_for('terminal voltage kv', recorded))
        self.assertIsNone(run_report._parameter_for('extraction voltage kv', recorded))

    def test_the_voltages_are_found_where_a_run_has_them_under_either_name(self):
        run = self.run_with({}, [], terminal_voltage=380.0, probe_voltage=0.0)      # a run from before the list
        recorded = run_fields.entries(run)
        self.assertEqual(run_report._parameter_for('terminal voltage kv', recorded)['value'], 380.0)
        self.assertEqual(run_report._parameter_for('probe voltage v', recorded)['value'], 0.0)   # zero is a value
        self.assertEqual(run_report._parameter_for('extraction voltage kv', recorded)['value'], 0.0)

    def test_the_run_directory_has_a_terminal_voltage_only_for_a_run_that_has_one(self):
        without = build_run_metadata_snapshot(self.run_with({'gas_pressure': 0.35}, [PRESSURE]),
                                              directory=self._tmp.name)
        self.assertNotIn('Terminal Voltage', without)
        self.assertNotIn('Probe Voltage', without)
        self.assertEqual([(p['Key'], p['Value'], p['Unit']) for p in without['Parameters']],
                         [('gas_pressure', 0.35, 'mbar')])
        with_one = build_run_metadata_snapshot(self.run_with({}, [], terminal_voltage=380.0),
                                               directory=self._tmp.name)
        self.assertEqual(with_one['Terminal Voltage'], 380.0)
        self.assertNotIn('Probe Voltage', with_one)
        self.assertEqual([p['Key'] for p in with_one['Parameters']], ['terminal_voltage'])

    def test_the_run_directory_names_the_installation_and_its_times_carry_their_offset(self):
        site.save({'name': 'Tandem DAQ', 'organisation': 'Institute of Nuclear Physics'})
        snapshot = build_run_metadata_snapshot(_Run(), directory=self._tmp.name)
        self.assertEqual(snapshot['Installation'], {'Name': 'Tandem DAQ', 'Organisation': 'Institute of Nuclear Physics'})
        for key in ('Start Time', 'Stop Time', 'Updated At'):
            moment = datetime.fromisoformat(snapshot[key])
            self.assertIsNotNone(moment.utcoffset(), key)
        self.assertEqual(datetime.fromisoformat(snapshot['Start Time']).replace(tzinfo=None), _Run.start_time)
        self.assertEqual(snapshot['Duration (s)'], 1800.0)
        self.assertIn('offset from UTC', snapshot['Units']['Start Time'])

    def test_the_crate_names_the_laboratory_as_publisher_only_where_one_is_set(self):
        from app.services import ro_crate
        snapshot = build_run_metadata_snapshot(_Run(), directory=self._tmp.name)
        self.assertEqual(snapshot['Installation'], {'Name': 'WebDAQ'})
        crate = ro_crate.build(snapshot, self._tmp.name)
        root = next(e for e in crate['@graph'] if e.get('@id') == './')
        self.assertNotIn('publisher', root)

        site.save({'organisation': 'Institute of Nuclear Physics'})
        crate = ro_crate.build(build_run_metadata_snapshot(_Run(), directory=self._tmp.name), self._tmp.name)
        entities = {e['@id']: e for e in crate['@graph']}
        publisher = entities[entities['./']['publisher']['@id']]
        self.assertEqual((publisher['@type'], publisher['name']), ('Organization', 'Institute of Nuclear Physics'))


# ── The installation's own name, logo and colour ─────────────────────────────

class Branding(InAScratchDirectory):
    def test_what_it_is_called_until_a_laboratory_names_it(self):
        settings = site.load()
        self.assertEqual((settings['name'], settings['organisation'], settings['accent']), ('WebDAQ', '', ''))
        self.assertEqual((settings['time_zone'], settings['date_format']), ('browser', 'browser'))
        self.assertIsNone(site.public()['logo'])

    def test_the_organisation_and_the_colour_are_kept_with_the_rest(self):
        site.save({'name': 'Tandem DAQ', 'modules': {'elog': False}})
        saved = site.save({'organisation': '  Institute of   Nuclear Physics ', 'accent': '#1D4ED8'})
        self.assertEqual((saved['name'], saved['organisation'], saved['accent']),
                         ('Tandem DAQ', 'Institute of Nuclear Physics', '#1d4ed8'))
        self.assertFalse(site.load()['modules']['elog'])
        self.assertEqual(site.save({'accent': ''})['accent'], '')
        for bad in ({'accent': 'red'}, {'accent': '#12345'}, {'accent': '#1d4ed8;}body{display:none'},
                    {'accent': 7}, {'organisation': 'x' * 101}, {'organisation': ['a']}):
            with self.assertRaises(SiteError, msg=bad):
                site.save(bad)
        self.assertEqual(site.load()['organisation'], 'Institute of Nuclear Physics')

    def test_a_settings_file_of_the_version_before_is_read(self):
        os.makedirs(self.home)
        with open(os.path.join(self.home, 'site.json'), 'w') as f:
            json.dump({'name': 'LUNADAQ', 'modules': {'elog': False}, 'update_check': False}, f)
        settings = site.load()
        self.assertEqual((settings['name'], settings['modules']['elog'], settings['update_check']),
                         ('LUNADAQ', False, False))                  # the name a laboratory chose stays
        self.assertEqual((settings['accent'], settings['time_zone']), ('', 'browser'))
        with open(os.path.join(self.home, 'site.json'), 'w') as f:
            json.dump({'name': 'Lab', 'accent': 'javascript:1', 'time_zone': 5, 'date_format': 'x',
                       'organisation': 3}, f)
        settings = site.load()                                       # edited into nonsense: the defaults
        self.assertEqual((settings['name'], settings['accent'], settings['time_zone'], settings['date_format'],
                          settings['organisation']), ('Lab', '', 'browser', 'browser', ''))

    def test_the_time_zone_and_the_date_format(self):
        self.assertEqual(site.save({'time_zone': 'utc'})['time_zone'], 'UTC')
        self.assertEqual(site.save({'time_zone': 'Browser'})['time_zone'], 'browser')
        self.assertEqual(site.save({'time_zone': 'Europe/Rome', 'date_format': 'dmy'})['time_zone'], 'Europe/Rome')
        self.assertEqual(site.load()['date_format'], 'dmy')
        for bad in ({'time_zone': ''}, {'time_zone': 'Europe/Rome; rm'}, {'time_zone': '../etc/passwd'},
                    {'time_zone': 3}, {'date_format': 'ymd'}, {'date_format': None}):
            with self.assertRaises(SiteError, msg=bad):
                site.save(bad)
        try:
            import zoneinfo
            known = bool(zoneinfo.available_timezones())
        except Exception:
            known = False
        if known:
            with self.assertRaises(SiteError):
                site.save({'time_zone': 'Mars/Olympus'})
        self.assertEqual(site.load()['time_zone'], 'Europe/Rome')

    def test_a_logo_is_what_its_content_says_it_is(self):
        self.assertEqual(site.save_logo(PNG), 'png')
        self.assertEqual(site.logo_file(), (os.path.join(self.home, 'site-logo.png'), 'png'))
        self.assertRegex(site.public()['logo'], r'^/site/logo\?v=\d+$')
        # Another type replaces it: one logo.
        self.assertEqual(site.save_logo(b'\xff\xd8\xff\xe0' + b'\x00' * 50), 'jpg')
        self.assertEqual([n for n in os.listdir(self.home) if n.startswith('site-logo')], ['site-logo.jpg'])
        self.assertEqual(site.save_logo(b'GIF89a' + b'\x00' * 50), 'gif')
        self.assertEqual(site.save_logo(b'RIFF\x24\x00\x00\x00WEBPVP8 ' + b'\x00' * 50), 'webp')
        self.assertEqual(site.save_logo(SVG), 'svg')
        self.assertTrue(site.delete_logo())
        self.assertEqual(site.logo_file(), (None, None))
        self.assertFalse(site.delete_logo())

    def test_what_is_not_an_image_or_too_large_is_refused_and_the_logo_stays(self):
        site.save_logo(PNG)
        for bad in (b'', None, 'text', b'MZ\x90\x00 a program', b'<html><script>alert(1)</script></html>',
                    b'%PDF-1.4', b'\x89PNG' + b'\x00' * 20, PNG + b'\x00' * site.LOGO_MAX_BYTES):
            with self.assertRaises(SiteError, msg=repr(bad)[:40]):
                site.save_logo(bad)
        with open(os.path.join(self.home, 'site-logo.png'), 'rb') as f:
            self.assertEqual(f.read(), PNG)
        with self.assertRaisesRegex(SiteError, 'at most 512 kB'):
            site.save_logo(PNG + b'\x00' * site.LOGO_MAX_BYTES)

    def test_an_svg_is_accepted_only_as_a_plain_drawing(self):
        def svg(inside, attributes=''):
            return (f'<svg xmlns="http://www.w3.org/2000/svg" xmlns:xlink="http://www.w3.org/1999/xlink" '
                    f'viewBox="0 0 10 10" {attributes}>{inside}</svg>').encode()

        site.save_logo(svg('<g><use xlink:href="#a"/><circle id="a" cx="5" cy="5" r="4" fill="url(#g)"/></g>'))
        hostile = {
            'a script': svg('<script>alert(document.cookie)</script>'),
            'a script in another case': svg('<SCRIPT>alert(1)</SCRIPT>'),
            'an event handler': svg('<circle r="4" onload="alert(1)"/>'),
            'an event handler on the root': svg('<circle r="4"/>', 'onload="alert(1)"'),
            'a link to a script': svg('<a href="javascript:alert(1)"><circle r="4"/></a>'),
            'a javascript reference': svg('<use href="javascript:alert(1)"/>'),
            'another document': svg('<use xlink:href="https://evil.example/x.svg#a"/>'),
            'an embedded image': svg('<image href="data:image/png;base64,AAAA"/>'),
            'a remote image': svg('<image xlink:href="https://evil.example/track.png"/>'),
            'html inside': svg('<foreignObject><body xmlns="http://www.w3.org/1999/xhtml"><script>1</script></body></foreignObject>'),
            'a style element': svg('<style>@import url(https://evil.example/x.css);</style>'),
            'a style attribute': svg('<circle r="4" style="background:url(https://evil.example/x)"/>'),
            'a remote paint server': svg('<circle r="4" fill="url(https://evil.example/x.svg#p)"/>'),
            'an animation that sets a link': svg('<a><set attributeName="href" to="javascript:alert(1)"/></a>'),
            'an animation': svg('<circle r="4"><animate attributeName="r" values="1;4"/></circle>'),
            'an iframe': svg('<iframe src="https://evil.example"/>'),
            'an entity bomb': (b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
                               b'<svg xmlns="http://www.w3.org/2000/svg"><text>&b;</text></svg>'),
            'an external entity': (b'<?xml version="1.0"?><!DOCTYPE svg [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
                                   b'<svg xmlns="http://www.w3.org/2000/svg"><text>&x;</text></svg>'),
            'a stylesheet instruction': b'<?xml-stylesheet href="https://evil.example/x.css"?>' + svg('<g/>'),
            'no namespace': b'<svg viewBox="0 0 1 1"><circle r="1"/></svg>',
            'another root': b'<html xmlns="http://www.w3.org/2000/svg"><circle r="1"/></html>',
            'not well-formed': b'<svg xmlns="http://www.w3.org/2000/svg"><g></svg>',
            'another encoding': '<svg xmlns="http://www.w3.org/2000/svg"><g/></svg>'.encode('utf-16'),
            'an attribute of another format': svg('<g/>', 'xmlns:ev="http://www.w3.org/2001/xml-events" ev:event="load"'),
        }
        for what, data in hostile.items():
            with self.assertRaises(SiteError, msg=what):
                site.save_logo(data)
        # Whatever was refused, the logo that was there is still the one stored.
        self.assertEqual(site.logo_file()[1], 'svg')
        with open(site.logo_file()[0], 'rb') as f:
            self.assertIn(b'<use xlink:href="#a"/>', f.read())

    def test_a_drawing_with_too_many_elements_is_refused(self):
        many = b'<svg xmlns="http://www.w3.org/2000/svg">' + b'<g/>' * 5001 + b'</svg>'
        with self.assertRaisesRegex(SiteError, '5000 elements'):
            site.save_logo(many)


class BrandingRoutes(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        # The accounts database is the installation's: this test's own.
        with self.app.app_context():
            from app.services import accounts
            accounts.ensure_ready(self.app)
            self.admin = {'Authorization': f"Bearer {generate_token(test_account('admin', 'brand-admin'))}"}
            self.operator = {'Authorization': f"Bearer {generate_token(test_account('operator', 'brand-operator'))}"}

    def test_anybody_reads_how_the_installation_presents_itself(self):
        site.save({'name': 'Tandem DAQ', 'organisation': 'Institute', 'accent': '#1d4ed8',
                   'time_zone': 'UTC', 'date_format': 'iso'})
        body = self.client.get('/site').get_json()
        self.assertEqual({k: body[k] for k in ('name', 'organisation', 'accent', 'time_zone', 'date_format', 'logo')},
                         {'name': 'Tandem DAQ', 'organisation': 'Institute', 'accent': '#1d4ed8',
                          'time_zone': 'UTC', 'date_format': 'iso', 'logo': None})
        # Nothing of the installation's administration.
        self.assertNotIn('update_repository', body)
        self.assertNotIn('template', body)
        self.assertEqual(self.client.get('/site/logo').status_code, 404)

    def test_an_administrator_sets_the_logo_and_everybody_can_fetch_it(self):
        for who in ({}, self.operator):
            self.assertIn(self.client.put('/site/logo', headers=who, data=PNG).status_code, (401, 403))
            self.assertIn(self.client.delete('/site/logo', headers=who).status_code, (401, 403))
        saved = self.client.put('/site/logo', headers={**self.admin, 'Content-Type': 'image/png'}, data=PNG)
        self.assertEqual(saved.status_code, 200, saved.get_json())
        address = saved.get_json()['logo']
        self.assertEqual(self.client.get('/site').get_json()['logo'], address)

        shown = self.client.get(address)                      # no session: the login page shows it
        self.assertEqual((shown.status_code, shown.mimetype, shown.data), (200, 'image/png', PNG))
        self.assertEqual(shown.headers['X-Content-Type-Options'], 'nosniff')
        self.assertIn("default-src 'none'", shown.headers['Content-Security-Policy'])
        shown.close()

        # As a form upload too, and an SVG is sent as an image, never as a page.
        form = self.client.put('/site/logo', headers=self.admin, content_type='multipart/form-data',
                               data={'file': (io.BytesIO(SVG), 'whatever.png')})
        self.assertEqual(form.status_code, 200, form.get_json())
        shown = self.client.get('/site/logo')
        self.assertEqual(shown.mimetype, 'image/svg+xml')
        self.assertIn('sandbox', shown.headers['Content-Security-Policy'])
        shown.close()

        removed = self.client.delete('/site/logo', headers=self.admin)
        self.assertEqual((removed.status_code, removed.get_json()['logo']), (200, None))
        self.assertEqual(self.client.get('/site/logo').status_code, 404)

    def test_a_refused_logo_is_a_400_that_says_why(self):
        for data, said in ((b'<svg xmlns="http://www.w3.org/2000/svg"><script>1</script></svg>', '<script>'),
                           (b'just text', 'PNG, JPEG, GIF, WebP or SVG'),
                           (b'', 'Choose an image'),
                           (PNG + b'\x00' * site.LOGO_MAX_BYTES, 'at most 512 kB'),
                           (b'\x00' * (site.LOGO_MAX_BYTES * 4), 'at most 512 kB')):
            answer = self.client.put('/site/logo', headers={**self.admin, 'Content-Type': 'application/octet-stream'},
                                     data=data)
            self.assertEqual(answer.status_code, 400, said)
            self.assertIn(said, answer.get_json()['message'])
        self.assertEqual(site.logo_file(), (None, None))

    def test_the_settings_page_saves_the_new_fields(self):
        changed = self.client.put('/site/settings', headers=self.admin,
                                  json={'organisation': 'Institute', 'accent': '#0f766e',
                                        'time_zone': 'UTC', 'date_format': 'mdy'})
        self.assertEqual(changed.status_code, 200, changed.get_json())
        body = changed.get_json()
        self.assertEqual((body['organisation'], body['accent'], body['time_zone'], body['date_format']),
                         ('Institute', '#0f766e', 'UTC', 'mdy'))
        self.assertEqual(body['logo_max_bytes'], site.LOGO_MAX_BYTES)
        for bad in ({'accent': 'blue'}, {'time_zone': 'nowhere at all'}, {'date_format': 'ymd'}):
            self.assertEqual(self.client.put('/site/settings', headers=self.admin, json=bad).status_code, 400, bad)
        self.assertEqual(self.client.put('/site/settings', headers=self.operator,
                                         json={'accent': '#000000'}).status_code, 403)

    def test_changing_the_logo_is_in_the_audit_trail(self):
        from app.services import audit
        self.assertIn('site.set_logo', audit.SENTENCES)
        self.assertIn('site.delete_logo', audit.SENTENCES)

    def test_a_test_notification_says_which_installation_it_is_from(self):
        from app.services import telegram_notifier, zulip_notifier
        site.save({'name': 'Tandem <DAQ>'})
        self.assertEqual(telegram_notifier._site_name(), 'Tandem <DAQ>')
        self.assertEqual(zulip_notifier._site_name(), 'Tandem <DAQ>')
        sent = []
        notifier = telegram_notifier.TelegramNotifier.__new__(telegram_notifier.TelegramNotifier)
        notifier.bot_token, notifier.chat_id, notifier.enabled = 'x', 'y', False
        with mock.patch.object(telegram_notifier.TelegramNotifier, 'send_message',
                               lambda self, message: sent.append(message) or True):
            notifier.test_connection()
        self.assertIn('Tandem &lt;DAQ&gt;: test message', sent[0])          # escaped for Telegram's HTML


# ── Times ────────────────────────────────────────────────────────────────────

class Times(unittest.TestCase):
    def test_a_stored_local_time_leaves_with_the_offset_of_its_date(self):
        winter, summer = datetime(2026, 1, 15, 9, 45), datetime(2026, 7, 15, 9, 45, 30, 250000)
        for moment in (winter, summer):
            text = times.local_iso(moment)
            read = datetime.fromisoformat(text)
            self.assertEqual(read.replace(tzinfo=None), moment)             # the same wall clock
            self.assertEqual(read.utcoffset(), moment.astimezone().utcoffset())
            self.assertEqual(read.timestamp(), moment.timestamp())          # and the same moment
        self.assertRegex(times.local_iso(winter), r'^2026-01-15T09:45:00[+-]\d\d:\d\d$')
        self.assertRegex(times.local_iso(summer, 'seconds'), r'^2026-07-15T09:45:30[+-]\d\d:\d\d$')
        self.assertIsNone(times.local_iso(None))

    def test_a_time_kept_as_utc_says_so(self):
        self.assertEqual(times.utc_iso(datetime(2026, 7, 15, 9, 45)), '2026-07-15T09:45:00+00:00')
        self.assertIsNone(times.utc_iso(None))
        self.assertRegex(times.now_iso(), r'[+-]\d\d:\d\d$')

    def test_a_text_for_people_carries_it_too(self):
        self.assertRegex(times.local_stamp(datetime(2026, 7, 15, 9, 45)), r'^2026-07-15 09:45:00 [+-]\d{4}$')
        self.assertEqual(times.local_stamp(None), '-')
        self.assertRegex(run_report._stamp(datetime(2026, 7, 15, 9, 45)), r'^2026-07-15 09:45:00 [+-]\d{4}$')

    def test_a_run_started_without_a_time_gets_the_clock_every_other_run_has(self):
        # The column's default was UTC, every explicit value local: an hour
        # or two apart on most computers.
        default = RunMetadata.__table__.c.start_time.default.arg
        self.assertLess(abs(default(None) - datetime.now()), timedelta(seconds=5))


class TimesFromTheServer(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        self.start, self.end = datetime(2026, 7, 29, 10, 0, 0), datetime(2026, 7, 29, 10, 30, 0, 500000)
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=RUN).delete()
            db.session.add(RunMetadata(run_number=RUN, start_time=self.start, end_time=self.end))
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=RUN).delete()
            db.session.commit()
        super().tearDown()

    def assert_is(self, text, moment):
        read = datetime.fromisoformat(text)
        self.assertIsNotNone(read.utcoffset(), text)
        self.assertEqual(read.timestamp(), moment.timestamp(), text)
        self.assertEqual(read.replace(tzinfo=None), moment, text)

    def test_every_list_of_runs_sends_the_same_moment_with_its_offset(self):
        one = self.client.get(f'/experiment/get_run_metadata/{RUN}', headers=self.auth).get_json()
        every = next(r for r in self.client.get('/experiment/get_run_metadata', headers=self.auth).get_json()
                     if r['run_number'] == RUN)
        data = next(r for r in self.client.get('/data/runs', headers=self.auth).get_json()['runs']
                    if r['run_number'] == RUN)
        detail = self.client.get(f'/data/runs/{RUN}', headers=self.auth).get_json()
        for row in (one, every, data, detail):
            self.assert_is(row['start_time'], self.start)
            self.assert_is(row['end_time'], self.end)
        self.assertEqual(data['duration_s'], 1800.5)

    def test_nothing_stored_was_changed(self):
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=RUN).first()
            self.assertEqual((run.start_time, run.end_time), (self.start, self.end))
            self.assertIsNone(run.start_time.tzinfo)

    def test_the_analysis_still_filters_on_the_local_date(self):
        with self.app.app_context():
            snapshot = analysis_routes.metadata_snapshot()
        self.assertEqual(snapshot[RUN]['start_time'], '2026-07-29T10:00:00')
        found = analysis.resolve_runs({'date_from': '2026-07-29', 'date_to': '2026-07-29'},
                                      {RUN: snapshot[RUN]})
        self.assertEqual(found, [RUN])

    def test_a_tokens_dates_carry_their_offset(self):
        made = self.client.post('/me/tokens', headers=self.auth, json={'name': 'times'}).get_json()
        self.assertIsNotNone(datetime.fromisoformat(made['details']['expires_at']).utcoffset())
        self.assertIsNotNone(datetime.fromisoformat(made['details']['created_at']).utcoffset())
        me = self.client.get('/me', headers={'Authorization': f"Bearer {made['token']}"}).get_json()
        self.assertEqual(me['token']['expires_at'], made['details']['expires_at'])


class TheStatsFile(InAScratchDirectory):
    def test_the_header_names_the_program_not_a_laboratory_and_the_start_has_its_offset(self):
        from app.services.stats_manager import StatsManager
        manager = StatsManager(graphite_host='localhost', graphite_port=80)
        manager.add_path('lab.vacuum', 'Vacuum', 'mbar')
        with mock.patch.object(manager, '_collection_loop', lambda: None), \
                mock.patch('app.boards.get_manager', side_effect=RuntimeError('no DAQ here')):
            self.assertTrue(manager.start_run(7))
        manager.collecting = False
        with open(os.path.join('data', 'run7', 'stats.csv'), encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertEqual(lines[0], '# WebDAQ run statistics')
        self.assertNotIn('LUNA', '\n'.join(lines))
        start = next(line for line in lines if line.startswith('# Start time: ')).split(': ', 1)[1]
        self.assertIsNotNone(datetime.fromisoformat(start).utcoffset())
        self.assertLess(abs(datetime.fromisoformat(start).timestamp() - datetime.now().timestamp()), 60)
        # And it is read back as before, with either first line.
        from app.runs import files as run_data
        recorded = run_data.read_stats(7) if hasattr(run_data, 'read_stats') else None
        if recorded is not None and recorded.get('available'):
            self.assertEqual(recorded.get('start_time'), start)


# ── A script sends its values with an API token ──────────────────────────────

class PushingWithAToken(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        from app.services import accounts, api_tokens, audit
        audit.anonymous_limit.clear()
        audit.refused_limit.clear()
        with self.app.app_context():
            accounts.ensure_ready(self.app)
            operator = test_account('operator', 'slow-control')
            viewer = test_account('viewer', 'onlooker')
            # The accounts outlive a test (they are the installation's): a name per test.
            import uuid
            mark = uuid.uuid4().hex[:8]
            self.token = api_tokens.create(operator, f'slow control {mark}', role='operator')[1]
            self.reads = api_tokens.create(operator, f'reads only {mark}', role='operator', read_only=True)[1]
            self.viewer = api_tokens.create(viewer, f'viewer {mark}')[1]

    def push(self, token, body=None):
        headers = {'Authorization': f'Bearer {token}'} if token else {}
        return self.client.post('/metrics/push', headers=headers, json=body or {
            'metrics': [{'name': 'lab.vacuum.target_chamber', 'value': 2.5e-6},
                        {'name': 'lab.cooling.water_flow', 'value': 3.4}]})

    def test_an_operator_token_sends_values_and_they_arrive(self):
        from app.services import metrics
        sent = self.push(self.token)
        self.assertEqual(sent.status_code, 200, sent.get_json())
        self.assertEqual(sent.get_json().get('accepted', sent.get_json().get('stored')), 2, sent.get_json())
        last = self.client.get('/stats/metric/lab.vacuum.target_chamber/last',
                               headers={'Authorization': f'Bearer {self.token}'})
        self.assertEqual(last.status_code, 200, last.get_json())
        self.assertEqual(last.get_json()['value'], 2.5e-6)
        self.assertIn(metrics.backend_kind(), metrics.BACKENDS)

    def test_a_token_that_only_reads_or_only_views_is_refused(self):
        for token, code in ((self.reads, 'read_only'), (self.viewer, None)):
            refused = self.push(token)
            self.assertEqual(refused.status_code, 403, refused.get_json())
            if code:
                self.assertEqual(refused.get_json().get('code'), code)
        self.assertEqual(self.push(None).status_code, 401)
        self.assertEqual(self.push('wdq_000000000000_' + 'a' * 43).status_code, 401)

    def test_the_documents_tell_a_script_to_use_a_token(self):
        with open(os.path.join(REPO, 'doc', 'metrics.md'), encoding='utf-8') as f:
            text = f.read()
        self.assertIn('with an API token', text)
        self.assertIn('Authorization: Bearer wdq_', text)
        self.assertNotIn('<token from POST /login>', text)
        with open(os.path.join(REPO, 'doc', 'examples', 'send_values.py'), encoding='utf-8') as f:
            script = f.read()
        self.assertIn('WEBDAQ_TOKEN', script)
        for gone in ('getpass', "'/login'", '/login', 'password = '):
            self.assertNotIn(gone, script)
        compile(script, 'send_values.py', 'exec')

    def test_the_example_script_sends_with_its_token(self):
        spec = importlib.util.spec_from_file_location(
            'send_values', os.path.join(REPO, 'doc', 'examples', 'send_values.py'))
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        seen = {}

        class Answer:
            def __enter__(self):
                return self

            def __exit__(self, *_):
                return False

            def read(self):
                return b'{"accepted": 1}'

        def opened(request, timeout=None):
            seen.update(url=request.full_url, authorization=request.get_header('Authorization'),
                        body=json.loads(request.data.decode()))
            return Answer()

        with mock.patch.object(module.urllib.request, 'urlopen', opened):
            module.post('http://daq:5001/metrics/push', {'metrics': []}, 'wdq_abc')
        self.assertEqual((seen['url'], seen['authorization']), ('http://daq:5001/metrics/push', 'Bearer wdq_abc'))
        # Without a token it explains itself and sends nothing.
        with mock.patch.dict(os.environ, {'WEBDAQ_TOKEN': ''}), mock.patch('sys.argv', ['x', 'http://daq:5001']), \
                mock.patch('builtins.print'):
            self.assertEqual(module.main(), 2)

    def test_the_throttle_on_wrong_passwords_is_documented_as_it_is(self):
        from app.services.accounts import LoginThrottle
        with open(os.path.join(REPO, 'doc', 'installation.md'), encoding='utf-8') as f:
            text = ' '.join(f.read().split())
        self.assertIn(f'After {LoginThrottle.MAX_FAILURES} wrong passwords', text)
        self.assertIn(f'within {int(LoginThrottle.WINDOW_S // 60)} minutes', text)
        self.assertIn("server's memory only", text)
        # And it is as the document says: a restart (a new throttle) forgets.
        throttle = LoginThrottle()
        for _ in range(LoginThrottle.MAX_FAILURES):
            throttle.failed('10.0.0.5', 'ana')
        self.assertGreater(throttle.retry_after('10.0.0.5', 'ana'), 0)
        self.assertEqual(throttle.retry_after('10.0.0.6', 'ana'), 0)          # per address
        self.assertEqual(LoginThrottle().retry_after('10.0.0.5', 'ana'), 0)


# ── A clean stop of a server that listens on one address ─────────────────────

def deploy_module():
    spec = importlib.util.spec_from_file_location('webdaq_deploy', os.path.join(REPO, 'scripts', 'webdaq_deploy.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class StoppingAServerOnOneAddress(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        os.environ.pop('WEBDAQ_BEHIND_PROXY', None)
        self.stopped = []
        patched = mock.patch.object(ui, 'shutdown', lambda: self.stopped.append(True))
        patched.start()
        self.addCleanup(patched.stop)

    def tearDown(self):
        import time
        time.sleep(0.7)              # an accepted stop calls the shutdown half a second later
        control_token.stop()
        super().tearDown()

    def stop(self, token, address, **extra):
        return self.client.post('/api/server-control', json={'action': 'stop'},
                                headers={control_token.HEADER: token, **extra},
                                environ_base={'REMOTE_ADDR': address})

    def test_the_server_writes_down_where_it_listens_and_the_command_asks_there(self):
        deploy = deploy_module()
        control_token.start(5077, '192.168.1.5')
        self.assertEqual(os.path.realpath(deploy.address_path(5077)), os.path.realpath(control_token.address_path(5077)))
        self.assertEqual(deploy.server_host(5077), '192.168.1.5')
        self.assertEqual(deploy._url(5077, '/api/server-control'), 'http://192.168.1.5:5077/api/server-control')
        # Every address: reached on this computer's own, and nothing is written.
        for everywhere in (None, '', '0.0.0.0', '::'):
            control_token.start(5077, everywhere)
            self.assertFalse(os.path.exists(control_token.address_path(5077)), everywhere)
            self.assertEqual(deploy.server_host(5077), '127.0.0.1')
        control_token.start(5077, '::1')
        self.assertEqual(deploy._url(5077, '/x'), 'http://[::1]:5077/x')
        # Removed with the token at a clean exit.
        control_token.start(5077, '192.168.1.5')
        control_token.stop()
        self.assertFalse(os.path.exists(control_token.address_path(5077)))
        self.assertFalse(os.path.exists(control_token.path(5077)))

    def test_a_file_that_is_not_an_address_sends_the_token_nowhere_else(self):
        deploy = deploy_module()
        os.makedirs(self.home, exist_ok=True)
        for content in ('evil.example/steal?x=', 'a b', 'http://evil.example', '', 'x' * 300, '127.0.0.1@evil.example'):
            with open(deploy.address_path(5078), 'w') as f:
                f.write(content)
            self.assertEqual(deploy.server_host(5078), '127.0.0.1', content)

    def test_the_command_reaches_a_server_on_another_address_of_this_computer(self):
        # A real listener on a second loopback address stands in for the
        # server bound to one address: 127.0.0.1 has nothing on that port.
        import socket
        import threading
        try:
            listener = socket.create_server(('127.0.0.2', 0))
        except OSError:
            self.skipTest('this system has only one loopback address')
        port = listener.getsockname()[1]
        asked = []

        def serve():
            listener.settimeout(10)
            while True:
                try:
                    connection, _ = listener.accept()
                except OSError:
                    return
                with connection:
                    connection.settimeout(2)
                    # The whole request, body included, before answering: an
                    # answer written over what was not yet read reaches the
                    # sender as a broken connection on Windows.
                    data = b''
                    try:
                        while True:
                            block = connection.recv(65536)
                            if not block:
                                break
                            data += block
                            head, separator, body = data.partition(b'\r\n\r\n')
                            if separator:
                                length = [int(line.split(b':')[1]) for line in head.split(b'\r\n')
                                          if line.lower().startswith(b'content-length:')]
                                if len(body) >= (length[0] if length else 0):
                                    break
                    except OSError:
                        pass
                    request = data.decode('latin-1')
                    if not request.startswith('POST'):
                        continue             # the command looking whether the port is open
                    asked.append(request)
                    connection.sendall(b'HTTP/1.1 200 OK\r\nContent-Type: application/json\r\n'
                                       b'Content-Length: 2\r\nConnection: close\r\n\r\n{}')
                listener.close()             # "stopped": the port is free again
                return

        thread = threading.Thread(target=serve, daemon=True)
        thread.start()
        deploy = deploy_module()
        token = control_token.start(port, '127.0.0.2')
        outcome, message = deploy.clean_stop(port, timeout=10)
        thread.join(10)
        self.assertEqual(outcome, 'stopped', message)
        self.assertIn('POST /api/server-control', asked[0])
        self.assertIn(f'{control_token.HEADER}: {token}'.lower(), asked[0].lower())
        # Without the address written down it would not have been found at all.
        os.unlink(control_token.address_path(port))
        self.assertEqual(deploy.clean_stop(port, timeout=1)[0], 'not_running')

    def test_the_server_accepts_the_token_from_the_address_it_listens_on(self):
        token = control_token.start(5001, '192.168.1.5')
        self.assertTrue(control_token.from_own_address('192.168.1.5'))
        self.assertEqual(self.stop(token, '192.168.1.5').status_code, 200)
        self.assertEqual(self.stop(token, '127.0.0.1').status_code, 200)      # as always

    def test_from_any_other_address_and_through_a_proxy_it_is_still_refused(self):
        token = control_token.start(5001, '192.168.1.5')
        self.assertEqual(self.stop(token, '192.168.1.6').status_code, 401)
        self.assertEqual(self.stop('f' * 64, '192.168.1.5').status_code, 401)
        for extra in ({'X-Forwarded-For': '192.168.1.5'}, {'X-Real-IP': '192.168.1.5'},
                      {'Forwarded': 'for=192.168.1.5'}, {'Origin': 'http://192.168.1.5:5001'}):
            self.assertEqual(self.stop(token, '192.168.1.5', **extra).status_code, 401, extra)
        with mock.patch.dict(os.environ, {'WEBDAQ_BEHIND_PROXY': '1'}):
            self.assertEqual(self.stop(token, '192.168.1.5').status_code, 401)
        self.assertEqual(self.stopped, [])

    def test_a_server_on_every_address_takes_it_from_the_loopback_address_only(self):
        token = control_token.start(5001, '0.0.0.0')
        self.assertFalse(control_token.from_own_address('192.168.1.5'))
        self.assertFalse(control_token.from_own_address('0.0.0.0'))
        self.assertEqual(self.stop(token, '192.168.1.5').status_code, 401)
        self.assertEqual(self.stopped, [])


# ── Hints and examples that fit the system ───────────────────────────────────

class WhatThePagesAreTold(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
        cls.client = cls.app.test_client()

    def test_the_serial_port_example_is_the_servers_systems(self):
        for system, example in ((platform_hints.WINDOWS, 'COM3'), (platform_hints.LINUX, '/dev/ttyUSB0')):
            with mock.patch.object(platform_hints, 'current_system', return_value=system), \
                    mock.patch('app.readers.current.routes.list_serial_ports',
                                      return_value=[{'device': example, 'description': 'USB Serial', 'hwid': ''}]):
                body = self.client.get('/current/serial_ports', headers=self.auth).get_json()
            self.assertEqual(body['example'], example)
            self.assertEqual(body['ports'][0]['device'], example)

    def test_a_port_that_may_not_be_opened_is_explained_for_that_system(self):
        windows = platform_hints.serial_permission_hint(platform_hints.WINDOWS)
        self.assertIn('Device Manager', windows)
        for linux_only in ('dialout', 'usermod', 'sudo'):
            self.assertNotIn(linux_only, windows)
        self.assertIn('dialout', platform_hints.serial_permission_hint(platform_hints.LINUX))
        # The route no longer writes the Linux advice itself.
        from app.readers.current import routes as current_route_module
        with open(current_route_module.__file__, encoding='utf-8') as f:
            source = f.read()
        self.assertNotIn('usermod', source)
        self.assertIn('access is denied', source)               # what Windows says

    def test_no_instrument_is_assumed_on_a_port(self):
        from app.readers.current.rbd9103 import RBD9103Controller
        import inspect
        self.assertEqual(inspect.signature(RBD9103Controller.__init__).parameters['port'].default, '')

    def test_the_scripts_take_the_port_and_the_destination_they_are_given(self):
        for name in ('sync.sh', 'kill-server.sh'):
            with open(os.path.join(REPO, 'server', 'scripts', name), encoding='utf-8') as f:
                text = f.read()
            for built_in in ('lunaserver', 'luna@', '/home/luna', 'lsof -ti:5001'):
                self.assertNotIn(built_in, text, name)
        with open(os.path.join(REPO, 'scripts', 'webdaq.service'), encoding='utf-8') as f:
            self.assertNotIn('envs/luna', f.read())
        # Nothing in the program runs the example.
        for folder, _folders, names in os.walk(os.path.join(REPO, 'server', 'app')):
            for name in names:
                if name.endswith('.py'):
                    with open(os.path.join(folder, name), encoding='utf-8') as f:
                        self.assertNotIn('sync.sh', f.read(), name)


@unittest.skipUnless(shutil.which('bash') and os.name != 'nt', 'needs bash')
class TheShellScripts(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)

    def run_script(self, script, *arguments, **env):
        clean = {'HOME': self._tmp.name, 'PATH': os.environ.get('PATH', ''), **env}
        return subprocess.run(['bash', os.path.join(REPO, *script.split('/')), *arguments], env=clean,
                              capture_output=True, text=True, timeout=60)

    def test_the_sync_example_says_how_it_is_used_and_copies_what_it_is_told(self):
        usage = self.run_script('server/scripts/sync.sh')
        self.assertEqual(usage.returncode, 2)
        self.assertIn('Usage: sync.sh <working directory> <user@host:path>', usage.stderr)
        self.assertEqual(self.run_script('server/scripts/sync.sh', '/no/such/place', 'x:y').returncode, 1)
        if not shutil.which('rsync'):
            self.skipTest('rsync is not installed')
        source, destination = os.path.join(self._tmp.name, 'exp'), os.path.join(self._tmp.name, 'copy')
        os.makedirs(os.path.join(source, 'data', 'run1'))
        with open(os.path.join(source, 'data', 'run1', 'metadata.json'), 'w') as f:
            f.write('{}')
        done = self.run_script('server/scripts/sync.sh', source, destination + '/')
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertTrue(os.path.isfile(os.path.join(destination, 'data', 'run1', 'metadata.json')))
        # And from the environment, with an option passed on to rsync.
        again = self.run_script('server/scripts/sync.sh', WEBDAQ_SYNC_SOURCE=source,
                                WEBDAQ_SYNC_DEST=os.path.join(self._tmp.name, 'copy2') + '/')
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertTrue(os.path.isdir(os.path.join(self._tmp.name, 'copy2', 'data')))

    def test_the_kill_script_refuses_what_is_not_a_port(self):
        refused = self.run_script('server/scripts/kill-server.sh', 'not-a-port')
        self.assertEqual(refused.returncode, 2)
        self.assertIn('Usage: kill-server.sh [port]', refused.stderr)

    def port_the_launcher_uses(self, *arguments, **env):
        """What `lunadaq status` reports as the backend's port."""
        said = self.run_script('scripts/lunadaq', 'status', *arguments, **env)
        self.assertEqual(said.returncode, 0, said.stderr)
        line = next(line for line in said.stdout.splitlines() if 'Backend' in line)
        return int(line.split('port ')[1].split(')')[0])

    def test_the_launcher_looks_for_the_server_on_the_port_it_was_started_on(self):
        self.assertEqual(self.port_the_launcher_uses(), 5001)
        self.assertEqual(self.port_the_launcher_uses(WEBDAQ_PORT='5601'), 5601)
        self.assertEqual(self.port_the_launcher_uses('--port', '5602'), 5602)
        # What `serve --port` writes down is found again by a later stop or status ...
        state = os.path.join(self._tmp.name, 'state')
        os.makedirs(state)
        with open(os.path.join(state, 'server.port'), 'w') as f:
            f.write('5603\n')
        self.assertEqual(self.port_the_launcher_uses(WEBDAQ_LOG_DIR=state), 5603)
        # ... unless the port is named, in the environment or on the command line.
        self.assertEqual(self.port_the_launcher_uses(WEBDAQ_LOG_DIR=state, WEBDAQ_BACKEND_PORT='5604'), 5604)
        self.assertEqual(self.port_the_launcher_uses('--port', '5605', WEBDAQ_LOG_DIR=state), 5605)
        with open(os.path.join(state, 'server.port'), 'w') as f:
            f.write('rm -rf /; 80\n')                              # only ever read as digits
        self.assertEqual(self.port_the_launcher_uses(WEBDAQ_LOG_DIR=state), 80)

    def test_a_port_that_is_not_a_number_is_refused(self):
        for arguments in (('stop', '--port', 'abc'), ('status', '--port'), ('status', '--port', '')):
            refused = self.run_script('scripts/lunadaq', *arguments)
            self.assertEqual(refused.returncode, 2, arguments)
            self.assertIn('--port needs a number', refused.stderr)


if __name__ == '__main__':
    unittest.main()
