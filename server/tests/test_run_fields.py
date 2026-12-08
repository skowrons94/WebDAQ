"""
The run parameters are the experiment's to choose, and a run keeps what it
recorded together with what it meant.

* The list (conf/run_fields.json) is empty for a new experiment and the two
  voltages every run once had for an experiment from that time (decided once,
  and written down), and refuses definitions that could not be relied on later.
* A value is checked against its definition, and stored with it: label, unit,
  description, vocabulary term.
* Changing the list never rewrites a run already taken, and a run from before
  the list existed still reports its voltages, with their unit.
* The run directory's metadata.json says all of it on its own.
"""

import json
import os
import tempfile
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app, db                               # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.routes import experiment                            # noqa: E402
from app.services import run_fields                          # noqa: E402
from app.services.run_fields import RunFieldError            # noqa: E402
from app.services.run_metadata_snapshot import build_run_metadata_snapshot  # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

PRESSURE = {'key': 'gas_pressure', 'label': 'Gas pressure', 'type': 'number', 'unit': 'mbar',
            'description': 'Target chamber pressure', 'term': 'https://example.org/vocab/pressure'}
BEAM = {'key': 'beam', 'label': 'Beam', 'type': 'choice', 'choices': ['p', 'alpha'], 'carry_over': False}
COMMENT = {'key': 'shift_crew', 'label': 'Shift crew', 'type': 'text'}
RUN = 990001


class InAScratchDirectory(unittest.TestCase):
    """conf/ is relative to the working directory: give each test its own."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()


class ListTests(InAScratchDirectory):
    def test_an_experiment_that_chose_nothing_records_nothing_more(self):
        # No terminal, no probe: not every experiment is at an accelerator.
        self.assertEqual(run_fields.load(), [])
        self.assertEqual(run_fields.DEFAULT_FIELDS, [])

    def test_an_experiment_from_before_the_list_keeps_the_two_voltages(self):
        # It has runs and no list: decided once, and written down.
        self.assertEqual(run_fields.ensure_file(has_runs=True), 'legacy')
        self.assertEqual([(f['key'], f['unit']) for f in run_fields.load()],
                         [('terminal_voltage', 'kV'), ('probe_voltage', 'kV')])
        with open('conf/run_fields.json', encoding='utf-8') as f:
            self.assertEqual([x['key'] for x in json.load(f)['fields']], ['terminal_voltage', 'probe_voltage'])

    def test_a_new_experiment_starts_without_them_and_stays_so_after_its_first_run(self):
        self.assertEqual(run_fields.ensure_file(has_runs=False), 'new')
        self.assertEqual(run_fields.load(), [])
        # The next start finds runs: the answer was written down, and is not asked again.
        self.assertIsNone(run_fields.ensure_file(has_runs=True))
        self.assertEqual(run_fields.load(), [])

    def test_a_list_that_was_chosen_is_never_replaced(self):
        run_fields.save([PRESSURE])
        self.assertIsNone(run_fields.ensure_file(has_runs=True))
        self.assertEqual([f['key'] for f in run_fields.load()], ['gas_pressure'])

    def test_nothing_is_decided_while_the_database_cannot_be_asked(self):
        self.assertIsNone(run_fields.ensure_file(has_runs=None))
        self.assertFalse(os.path.exists('conf/run_fields.json'))

    def test_the_server_decides_it_when_it_opens_the_experiment(self):
        # The test database has runs or not, depending on what ran before:
        # either way the list is there after the start, and matches.
        app = create_app()
        with app.app_context():
            has_runs = db.session.query(RunMetadata.id).first() is not None
        self.assertTrue(os.path.exists('conf/run_fields.json'))
        self.assertEqual([f['key'] for f in run_fields.load()],
                         ['terminal_voltage', 'probe_voltage'] if has_runs else [])

    def test_the_setup_guide_offers_the_voltages_as_one_set_among_others(self):
        from app.services import setup_guide
        with_voltages = [s['key'] for s in setup_guide.RUN_FIELD_SETS
                         if any(f['key'] in run_fields.LEGACY_COLUMNS for f in s['fields'])]
        self.assertEqual(with_voltages, ['electrostatic'])
        for chosen in setup_guide.RUN_FIELD_SETS:
            run_fields.clean_fields(chosen['fields'])            # every set is one the list accepts

    def test_a_saved_list_is_what_is_loaded(self):
        run_fields.save([PRESSURE, BEAM, COMMENT])
        fields = run_fields.load()
        self.assertEqual([f['key'] for f in fields], ['gas_pressure', 'beam', 'shift_crew'])
        self.assertEqual(fields[0]['term'], PRESSURE['term'])
        self.assertTrue(fields[0]['carry_over'])           # the default
        self.assertFalse(fields[1]['carry_over'])
        # An experiment may record none at all.
        run_fields.save([])
        self.assertEqual(run_fields.load(), [])

    def test_a_unit_belongs_to_a_number(self):
        saved = run_fields.save([dict(COMMENT, unit='mm')])
        self.assertNotIn('unit', saved['fields'][0])

    def test_definitions_that_could_not_be_relied_on_are_refused(self):
        for bad in ([{'key': 'Gas Pressure', 'label': 'x'}],                 # not a key
                    [{'key': '1st', 'label': 'x'}],
                    [{'key': 'run_number', 'label': 'x'}],                   # what a run already has
                    [{'key': 'notes', 'label': 'x'}],
                    [PRESSURE, dict(PRESSURE, label='again')],               # twice
                    [dict(BEAM, choices=[])], [dict(BEAM, choices='p')],     # a choice of nothing
                    [dict(PRESSURE, type='date')],
                    [dict(PRESSURE, term='pressure')],                       # not an address
                    [dict(PRESSURE, label='x' * 61)],
                    'not a list', [42]):
            with self.assertRaises(RunFieldError, msg=bad):
                run_fields.save(bad)
        self.assertFalse(os.path.exists('conf/run_fields.json'))

    def test_what_only_looks_like_true_or_false_is_refused(self):
        for bad in ([dict(PRESSURE, carry_over='false')], [dict(PRESSURE, carry_over=0)]):
            with self.assertRaises(RunFieldError, msg=bad):
                run_fields.save(bad)
        with self.assertRaises(RunFieldError):
            run_fields.save(run_types=[{'value': 'bg', 'label': 'Background', 'beam': 'false'}])
        with self.assertRaises(RunFieldError):
            run_fields.save([dict(BEAM, choices=[str(n) for n in range(51)])])

    def test_the_two_voltages_stay_numbers(self):
        # They are also number columns of the run record.
        for kind in ('text', 'choice'):
            with self.assertRaises(RunFieldError):
                run_fields.save([{'key': 'terminal_voltage', 'label': 'Terminal', 'type': kind, 'choices': ['a']}])

    def test_a_file_edited_into_nonsense_does_not_stop_runs(self):
        os.makedirs('conf')
        for content in ('{not json', '[]', '{"fields": [{"key": "Bad Key"}]}'):
            with open('conf/run_fields.json', 'w') as f:
                f.write(content)
            # Logged by run_fields, or by utils/conf_files (which sets a file that is not JSON aside).
            with self.assertLogs(level='ERROR'):
                self.assertEqual(run_fields.load(), [])


class ValueTests(InAScratchDirectory):
    def setUp(self):
        super().setUp()
        self.fields = run_fields.clean_fields([PRESSURE, BEAM, COMMENT] + run_fields.LEGACY_FIELDS)
        self.run = RunMetadata(run_number=RUN)

    def test_a_value_is_stored_with_what_it_means(self):
        run_fields.apply(self.run, {'gas_pressure': '0.35', 'beam': 'alpha'}, self.fields)
        self.assertEqual(run_fields.entries(self.run)['gas_pressure'],
                         {'value': 0.35, 'label': 'Gas pressure', 'type': 'number', 'unit': 'mbar',
                          'description': 'Target chamber pressure',
                          'term': 'https://example.org/vocab/pressure'})
        self.assertEqual(run_fields.values(self.run), {'gas_pressure': 0.35, 'beam': 'alpha'})

    def test_a_number_is_read_as_the_page_reads_it(self):
        field = {'key': 'e', 'label': 'Beam energy', 'type': 'number'}
        self.assertEqual(run_fields.clean_value(field, ' 10,5 '), 10.5)
        self.assertEqual(run_fields.clean_value(field, '1e3'), 1000.0)
        for text in ('1_000', '0x10', 'inf', '1 000'):
            with self.assertRaises(RunFieldError, msg=text):
                run_fields.clean_value(field, text)
        self.assertEqual(run_fields.short_reason('Beam energy', 'Beam energy is a number.'), 'must be a number')

    def test_values_that_do_not_fit_are_refused_and_nothing_is_changed(self):
        run_fields.apply(self.run, {'gas_pressure': 1}, self.fields)
        for given in ({'gas_pressure': 'high'}, {'gas_pressure': float('nan')}, {'gas_pressure': True},
                      {'gas_pressure': 10 ** 400}, {'shift_crew': True}, {'shift_crew': {'a': 1}},
                      # one bad value among good ones: none of them is applied
                      {'terminal_voltage': 380, 'beam': 'neutron'},
                      {'beam': 'neutron'}, {'no_such_thing': 1}, {'shift_crew': 'x' * 501}, 'text'):
            with self.assertRaises(RunFieldError, msg=given):
                run_fields.apply(self.run, given, self.fields)
        self.assertEqual(run_fields.values(self.run), {'gas_pressure': 1.0})
        self.assertIsNone(self.run.terminal_voltage)      # the column did not get ahead of the record

    def test_an_empty_value_clears_and_only_what_is_named_changes(self):
        run_fields.apply(self.run, {'gas_pressure': 2, 'shift_crew': 'A, B'}, self.fields)
        run_fields.apply(self.run, {'gas_pressure': ''}, self.fields)
        self.assertEqual(run_fields.values(self.run), {'shift_crew': 'A, B'})
        run_fields.apply(self.run, {'shift_crew': None}, self.fields)
        self.assertIsNone(self.run.parameters)

    def test_the_two_voltages_are_also_kept_in_their_columns(self):
        run_fields.apply(self.run, {'terminal_voltage': '250', 'probe_voltage': 12.5}, self.fields)
        self.assertEqual((self.run.terminal_voltage, self.run.probe_voltage), (250.0, 12.5))
        run_fields.apply(self.run, {'probe_voltage': None}, self.fields)
        self.assertIsNone(self.run.probe_voltage)

    def test_a_run_from_before_the_list_reports_its_voltages_with_their_unit(self):
        old = RunMetadata(run_number=RUN, terminal_voltage=380.0)
        self.assertEqual(run_fields.entries(old)['terminal_voltage']['unit'], 'kV')
        self.assertEqual(run_fields.describe(run_fields.entries(old)['terminal_voltage']), '380 kV')
        self.assertNotIn('probe_voltage', run_fields.entries(old))

    def test_changing_the_list_does_not_rewrite_a_run(self):
        run_fields.apply(self.run, {'gas_pressure': 0.35, 'beam': 'p'}, self.fields)
        # The experiment now measures in Pa, renames it, and drops the beam.
        later = run_fields.clean_fields([dict(PRESSURE, unit='Pa', label='Chamber pressure')])
        run_fields.apply(self.run, {}, later)
        recorded = run_fields.entries(self.run)
        self.assertEqual((recorded['gas_pressure']['unit'], recorded['gas_pressure']['label']),
                         ('mbar', 'Gas pressure'))
        self.assertEqual(recorded['beam']['value'], 'p')
        # Entered again, it is recorded as the list reads now.
        run_fields.apply(self.run, {'gas_pressure': 35}, later)
        self.assertEqual(run_fields.entries(self.run)['gas_pressure']['unit'], 'Pa')

    def test_a_value_is_not_carried_into_another_unit_or_out_of_its_choices(self):
        run_fields.apply(self.run, {'gas_pressure': 350, 'terminal_voltage': 380}, self.fields)
        later = run_fields.clean_fields([dict(PRESSURE, unit='Pa')] + run_fields.LEGACY_FIELDS)
        # 350 mbar must not go on as 350 Pa; the voltage, unchanged, does.
        self.assertEqual(run_fields.carried_over(self.run, later), {'terminal_voltage': 380.0})
        choice = run_fields.clean_fields([dict(BEAM, carry_over=True)])
        run_fields.apply(self.run, {'beam': 'p'}, choice)
        self.assertEqual(run_fields.carried_over(self.run, choice), {'beam': 'p'})
        only_alpha = run_fields.clean_fields([dict(BEAM, carry_over=True, choices=['alpha'])])
        self.assertEqual(run_fields.carried_over(self.run, only_alpha), {})

    def test_only_carry_over_parameters_go_on_to_the_next_run(self):
        run_fields.apply(self.run, {'gas_pressure': 0.35, 'beam': 'p'}, self.fields)
        self.assertEqual(run_fields.carried_over(self.run, self.fields), {'gas_pressure': 0.35})

    def test_the_run_directory_describes_its_own_numbers(self):
        run_fields.apply(self.run, {'gas_pressure': 0.35, 'terminal_voltage': 380}, self.fields)
        snapshot = build_run_metadata_snapshot(self.run, directory=self._tmp.name)
        self.assertEqual(snapshot['Schema Version'], 5)
        by_key = {p['Key']: p for p in snapshot['Parameters']}
        self.assertEqual(by_key['gas_pressure'], {
            'Key': 'gas_pressure', 'Label': 'Gas pressure', 'Value': 0.35, 'Type': 'number',
            'Unit': 'mbar', 'Description': 'Target chamber pressure',
            'Term': 'https://example.org/vocab/pressure'})
        self.assertEqual(by_key['terminal_voltage']['Unit'], 'kV')
        # Readers of the earlier format still find the voltage where it was.
        self.assertEqual(snapshot['Terminal Voltage'], 380.0)
        json.dumps(snapshot)


class RouteTests(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        # An experiment from when every run had the two voltages.
        run_fields.save(fields=run_fields.LEGACY_FIELDS)
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=RUN).delete()
            db.session.add(RunMetadata(run_number=RUN))
            db.session.commit()

    def tearDown(self):
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=RUN).delete()
            db.session.commit()
        super().tearDown()

    def label(self, **body):
        return self.client.post('/experiment/add_run_metadata', headers=self.auth,
                                json={'run_number': RUN, **body})

    def record(self):
        return self.client.get(f'/experiment/get_run_metadata/{RUN}', headers=self.auth).get_json()

    def test_the_list_is_read_and_replaced(self):
        got = self.client.get('/experiment/run_fields', headers=self.auth).get_json()
        self.assertEqual([f['key'] for f in got['fields']], ['terminal_voltage', 'probe_voltage'])
        self.assertEqual(got['types'], ['number', 'text', 'choice'])

        put = self.client.put('/experiment/run_fields', headers=self.auth, json={'fields': [PRESSURE]})
        self.assertEqual(put.status_code, 200, put.get_json())
        self.assertEqual([f['key'] for f in self.client.get('/experiment/run_fields', headers=self.auth)
                         .get_json()['fields']], ['gas_pressure'])

    def test_a_bad_list_is_a_400_that_says_why(self):
        for body in ({'fields': [{'key': 'notes', 'label': 'x'}]}, {'fields': 'x'}, {}, None, []):
            response = self.client.put('/experiment/run_fields', headers=self.auth, json=body)
            self.assertEqual(response.status_code, 400, body)
            self.assertTrue(response.get_json()['message'])

    def test_a_viewer_reads_the_list_and_cannot_change_it(self):
        self.assertEqual(self.client.get('/experiment/run_fields', headers=self.viewer).status_code, 200)
        self.assertEqual(self.client.put('/experiment/run_fields', headers=self.viewer,
                                         json={'fields': []}).status_code, 403)

    def test_a_run_is_labelled_with_the_experiments_parameters(self):
        self.client.put('/experiment/run_fields', headers=self.auth, json={'fields': [PRESSURE, BEAM]})
        response = self.label(target_name='Ta2O5 #3', run_type='measurement',
                              parameters={'gas_pressure': '0.35', 'beam': 'alpha'})
        self.assertEqual(response.status_code, 200, response.get_json())
        record = self.record()
        self.assertEqual((record['target_name'], record['run_type']), ('Ta2O5 #3', 'measurement'))
        self.assertEqual(record['parameters']['gas_pressure']['value'], 0.35)
        self.assertEqual(record['parameters']['gas_pressure']['unit'], 'mbar')
        self.assertEqual(record['parameters']['beam']['value'], 'alpha')
        # In the list of runs too.
        rows = self.client.get('/experiment/get_run_metadata', headers=self.auth).get_json()
        row = next(r for r in rows if r['run_number'] == RUN)
        self.assertEqual(row['parameters']['beam']['value'], 'alpha')

    def test_what_is_not_named_is_left_as_it_is(self):
        self.label(target_name='first', run_type='calibration', parameters={'terminal_voltage': 380})
        self.label(parameters={'probe_voltage': 10})
        record = self.record()
        self.assertEqual((record['target_name'], record['run_type']), ('first', 'calibration'))
        self.assertEqual({k: v['value'] for k, v in record['parameters'].items()},
                         {'terminal_voltage': 380.0, 'probe_voltage': 10.0})

    def test_the_request_as_it_was_before_still_works(self):
        response = self.label(target_name='old page', terminal_voltage=380, probe_voltage=12, run_type='measurement')
        self.assertEqual(response.status_code, 200, response.get_json())
        record = self.record()
        self.assertEqual((record['terminal_voltage'], record['probe_voltage']), (380.0, 12.0))
        self.assertEqual(record['parameters']['terminal_voltage']['unit'], 'kV')

    def test_a_voltage_the_experiment_does_not_record_is_refused_not_dropped(self):
        self.client.put('/experiment/run_fields', headers=self.auth, json={'fields': [PRESSURE]})
        response = self.label(target_name='from a script', terminal_voltage=400, probe_voltage=10)
        self.assertEqual(response.status_code, 400)
        self.assertIn('terminal_voltage', response.get_json()['message'])
        # The page of before, which sent zeros where nothing was entered, is not refused.
        self.assertEqual(self.label(target_name='ok', terminal_voltage=0, probe_voltage=0).status_code, 200)

    def test_refusals(self):
        self.assertEqual(self.label(parameters={'no_such_thing': 1}).status_code, 400)
        self.assertEqual(self.label(parameters={'terminal_voltage': 'high'}).status_code, 400)
        self.assertEqual(self.label(parameters=[1]).status_code, 400)
        self.assertEqual(self.label(target_name=5).status_code, 400)
        self.assertEqual(self.label(target_name='x' * 65).status_code, 400)
        self.assertEqual(self.label(parameters={'terminal_voltage': 10 ** 400}).status_code, 400)
        self.assertEqual(self.client.post('/experiment/add_run_metadata', headers=self.auth,
                                          json={'run_number': {'a': 1}}).status_code, 400)
        self.assertEqual(self.client.post('/experiment/add_run_metadata', headers=self.auth,
                                          json={'run_number': 987654321}).status_code, 404)
        self.assertEqual(self.client.post('/experiment/add_run_metadata', headers=self.auth,
                                          json={}).status_code, 400)
        # One refused value does not cost the rest: the name is kept and the
        # refused parameter is named (a run's record must not be lost to a typo).
        partly = self.label(target_name='kept', parameters={'terminal_voltage': 'x'})
        self.assertEqual(partly.status_code, 200)
        self.assertIn('terminal_voltage', partly.get_json()['refused'])
        self.assertEqual(self.record()['target_name'], 'kept')
        # The message names each parameter once, with a short reason.
        message = partly.get_json()['message']
        self.assertRegex(message, r'^Saved, except [^()]+ \(must be a number\)\.$')
        self.assertNotIn('..', message)

    def test_a_reused_run_number_starts_without_the_old_parameters(self):
        self.label(parameters={'terminal_voltage': 380})
        from app.runs import directories, records
        with self.app.app_context():
            directories.archive(RUN)                  # as a start that overwrites does
            records.create_record(RUN, provenance=([], {}, None))
        self.assertEqual(self.record()['parameters'], {})

    def test_a_restarted_run_continues_with_the_carry_over_parameters(self):
        self.client.put('/experiment/run_fields', headers=self.auth, json={'fields': [PRESSURE, BEAM]})
        self.label(parameters={'gas_pressure': 0.35, 'beam': 'p'})
        with self.app.app_context():
            old = RunMetadata.query.filter_by(run_number=RUN).first()
            carry = {'target_name': 'same target', 'parameters': run_fields.carried_over(old)}
            from app.runs import records
            records.create_record(RUN + 1, provenance=([], {}, None), carry_over=carry)
            try:
                new = RunMetadata.query.filter_by(run_number=RUN + 1).first()
                self.assertEqual(run_fields.values(new), {'gas_pressure': 0.35})   # beam is not carried
                self.assertEqual(new.target_name, 'same target')
            finally:
                RunMetadata.query.filter_by(run_number=RUN + 1).delete()
                db.session.commit()


if __name__ == '__main__':
    unittest.main()
