"""
An experiment and its runs can be referred to from outside the directory.

* The experiment's description (conf/experiment.json) carries an identifier
  made once: it survives a restart, an edit, and a file edited by hand.
* What is entered is checked where a mistake would credit the wrong person or
  point at the wrong record: ORCID iD, DOI, ROR id, licence.
* Every run has an identifier: made at its start, given to the runs of before
  by the migration, and to the ones the migration never saw when first read.
* The run directory's metadata.json states both, and keeps what it had.
"""

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app, db                               # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.routes import experiment                            # noqa: E402
from app.services import experiment_info, site               # noqa: E402
from app.services.experiment_info import ExperimentInfoError  # noqa: E402
from app.services.run_metadata_snapshot import build_run_metadata_snapshot  # noqa: E402
from app.utils.jwt_utils import generate_token               # noqa: E402

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UUID = r'^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
URN = r'^urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$'
ADA = {'name': 'Ada Lovelace', 'orcid': '0000-0002-1825-0097',
       'affiliation': 'Analytical Engine Laboratory', 'ror': '05a28rw58'}
RUN = 990101
FILE = os.path.join('conf', 'experiment.json')


class InAScratchDirectory(unittest.TestCase):
    """conf/ is relative to the working directory: give each test its own."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()


class IdentifierTests(InAScratchDirectory):
    def test_the_identifier_is_made_once_and_is_there_after_a_restart(self):
        first = experiment_info.load()['identifier']
        self.assertRegex(first, UUID)
        # A restart reads the file again: nothing is remembered in the process.
        with open(FILE, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['identifier'], first)
        self.assertEqual(experiment_info.load()['identifier'], first)
        self.assertEqual(experiment_info.urn(first), f'urn:uuid:{first}')

    def test_looking_does_not_make_one(self):
        self.assertIsNone(experiment_info.load(create=False)['identifier'])
        self.assertFalse(os.path.exists(FILE))

    def test_editing_the_description_keeps_the_identifier(self):
        first = experiment_info.load()['identifier']
        saved = experiment_info.save({'title': 'Alpha capture on 14N', 'creators': [ADA]})
        again = experiment_info.save({'title': 'Renamed', 'license': 'CC-BY-4.0'})
        self.assertEqual((saved['identifier'], again['identifier']), (first, first))
        # What was not named stayed.
        self.assertEqual(again['creators'], [ADA])
        self.assertEqual(experiment_info.load()['title'], 'Renamed')

    def test_the_identifier_cannot_be_changed(self):
        first = experiment_info.load()['identifier']
        with self.assertRaises(ExperimentInfoError):
            experiment_info.save({'identifier': experiment_info.mint()})
        # Sent back as it was read, in either form, it is not a change.
        experiment_info.save({'identifier': first, 'title': 'a'})
        experiment_info.save({'identifier': f'urn:uuid:{first}', 'title': 'b'})
        self.assertEqual(experiment_info.load()['identifier'], first)

    def test_two_experiments_do_not_share_an_identifier(self):
        first = experiment_info.load()['identifier']
        os.remove(FILE)
        os.remove(FILE + '.bak')         # a new experiment has neither
        self.assertNotEqual(experiment_info.load()['identifier'], first)

    def test_a_new_experiment_does_not_start_with_another_ones_identifier(self):
        # The template is what a new experiment is copied from.
        self.assertNotIn('experiment.json', site.TEMPLATE_FILES)

    def test_a_file_edited_into_nonsense_keeps_its_identifier(self):
        first = experiment_info.save({'title': 'Kept'})['identifier']
        os.remove(FILE + '.bak')         # no last good copy: the identifier is read from the text
        with open(FILE, encoding='utf-8') as f:
            content = f.read()
        # A comma lost by hand: no longer JSON, but the identifier is legible.
        with open(FILE, 'w', encoding='utf-8') as f:
            f.write(content.replace(',', '', 1))
        with self.assertLogs('app.services.experiment_info', level='ERROR'):
            self.assertEqual(experiment_info.load()['identifier'], first)
        # Saving again repairs it, and the broken file is kept beside it and reported.
        with self.assertLogs('app.utils.conf_files', level='ERROR'):
            self.assertEqual(experiment_info.save({'title': 'Again'})['identifier'], first)
        from app.utils import conf_files
        self.assertIn(FILE, [p['file'] for p in conf_files.problems()])
        self.assertEqual(experiment_info.load(), dict(experiment_info.EMPTY, title='Again', identifier=first))
        self.assertTrue(any(name.startswith('experiment.json.unreadable-') for name in os.listdir('conf')))

    def test_one_field_edited_wrongly_loses_only_that_field(self):
        first = experiment_info.save({'title': 'Kept', 'creators': [ADA]})['identifier']
        with open(FILE, encoding='utf-8') as f:
            content = json.load(f)
        content['creators'][0]['orcid'] = '0000-0002-1825-0098'
        with open(FILE, 'w', encoding='utf-8') as f:
            json.dump(content, f)
        with self.assertLogs('app.services.experiment_info', level='ERROR'):
            info = experiment_info.load()
        self.assertEqual((info['identifier'], info['title'], info['creators']), (first, 'Kept', []))


class ValidationTests(InAScratchDirectory):
    def test_an_orcid_id_is_checked_to_its_last_digit(self):
        # Both are published examples; the second ends in the check character X.
        self.assertEqual(experiment_info.clean_orcid('0000-0002-1825-0097'), '0000-0002-1825-0097')
        self.assertEqual(experiment_info.clean_orcid('0000-0002-1694-233x'), '0000-0002-1694-233X')
        self.assertEqual(experiment_info.clean_orcid(' https://orcid.org/0000-0001-5109-3700 '),
                         '0000-0001-5109-3700')
        self.assertEqual(experiment_info.clean_orcid('0000000218250097'), '0000-0002-1825-0097')
        self.assertEqual(experiment_info.clean_orcid(''), '')
        for bad in ('0000-0002-1825-0098',        # one digit off
                    '0000-0002-1852-0097',        # two digits swapped
                    '0000-0002-1825-009', '0000-0002-1825-00977', 'X000-0002-1825-0097',
                    'Ada Lovelace', 42, ['0000-0002-1825-0097']):
            with self.assertRaises(ExperimentInfoError, msg=bad):
                experiment_info.clean_orcid(bad)

    def test_a_doi_has_the_shape_of_one(self):
        for given in ('10.5281/zenodo.1234567', 'https://doi.org/10.5281/zenodo.1234567',
                      'doi:10.5281/zenodo.1234567', ' DOI: 10.5281/zenodo.1234567 '):
            self.assertEqual(experiment_info.clean_doi(given), '10.5281/zenodo.1234567')
        self.assertEqual(experiment_info.clean_doi('10.1103/PhysRevC.105.L022801'), '10.1103/PhysRevC.105.L022801')
        self.assertEqual(experiment_info.clean_doi(None), '')
        for bad in ('zenodo.1234567', '10.5281', '10.5281/', '11.5281/x', '10.52/x', '10.5281/a b',
                    'https://zenodo.org/records/1234567', '10.5281/' + 'x' * 300, 5, {'doi': 'x'}):
            with self.assertRaises(ExperimentInfoError, msg=bad):
                experiment_info.clean_doi(bad)

    def test_a_licence_is_an_offered_one_an_address_or_a_sentence(self):
        self.assertEqual([l['id'] for l in experiment_info.LICENSES],
                         ['CC-BY-4.0', 'CC0-1.0', 'CC-BY-SA-4.0', 'CC-BY-NC-4.0'])
        self.assertEqual(experiment_info.clean_license('cc-by-4.0'), 'CC-BY-4.0')
        self.assertEqual(experiment_info.clean_license(' https://opendatacommons.org/licenses/odbl/1-0/ '),
                         'https://opendatacommons.org/licenses/odbl/1-0/')
        self.assertEqual(experiment_info.clean_license('Embargoed until  2028; ask the spokesperson'),
                         'Embargoed until 2028; ask the spokesperson')
        self.assertEqual(experiment_info.clean_license(None), '')
        for bad in (['CC-BY-4.0'], 4, True, 'x' * 301, 'https://', 'http:// not an address'):
            with self.assertRaises(ExperimentInfoError, msg=bad):
                experiment_info.clean_license(bad)
        self.assertEqual(experiment_info.license_details('CC0-1.0')['url'],
                         'https://creativecommons.org/publicdomain/zero/1.0/')
        self.assertIsNone(experiment_info.license_details('Ask us'))

    def test_no_licence_is_the_default(self):
        self.assertEqual(experiment_info.load()['license'], '')
        self.assertIsNone(experiment_info.summary()['License'])

    def test_a_description_is_kept_as_entered(self):
        saved = experiment_info.save({
            'title': '  Alpha capture  on 14N ', 'description': 'First line.\n\nSecond.',
            'keywords': ['nuclear astrophysics', 'CNO', 'CNO', ' '], 'creators': [ADA, {'name': 'Bo'}],
            'license': 'CC0-1.0', 'funding': ['ERC StG 852016'], 'doi': 'https://doi.org/10.5281/zenodo.42',
            'facility': 'Bellotti Ion Beam Facility'})
        self.assertEqual(saved['title'], 'Alpha capture on 14N')
        self.assertEqual(saved['description'], 'First line.\n\nSecond.')
        self.assertEqual(saved['keywords'], ['nuclear astrophysics', 'CNO'])
        self.assertEqual(saved['creators'], [ADA, {'name': 'Bo'}])
        self.assertEqual((saved['doi'], saved['funding']), ('10.5281/zenodo.42', ['ERC StG 852016']))
        self.assertEqual(experiment_info.load(), saved)
        # An affiliation given by its address is kept as its id.
        saved = experiment_info.save({'creators': [dict(ADA, ror='https://ror.org/05a28rw58')]})
        self.assertEqual(saved['creators'][0]['ror'], '05a28rw58')

    def test_descriptions_that_could_not_be_relied_on_are_refused_and_change_nothing(self):
        before = experiment_info.save({'title': 'Before'})
        for bad in ({'creators': [{'orcid': '0000-0002-1825-0097'}]},            # nobody
                    {'creators': [{'name': ' '}]},
                    {'creators': [dict(ADA, orcid='0000-0002-1825-0098')]},
                    {'creators': [ADA, dict(ADA, name='Somebody else')]},        # one iD, two people
                    {'creators': [{'name': 'Ada', 'ror': '05a28rw58'}]},         # an id of nothing
                    {'creators': [dict(ADA, ror='not-a-ror')]},
                    {'creators': 'Ada'}, {'creators': ['Ada']},
                    {'creators': [{'name': 'x'}] * 101},
                    {'title': 5}, {'title': 'x' * 201}, {'keywords': 'a, b'}, {'keywords': [1]},
                    {'funding': 'ERC'}, {'funding': ['x' * 301]}, {'doi': 'zenodo.42'},
                    {'license': ['CC-BY-4.0']}, {'facility': {}},
                    # one bad field among good ones: none of them is applied
                    {'title': 'After', 'doi': 'nonsense'},
                    'text', None, [], 7):
            with self.assertRaises(ExperimentInfoError, msg=bad):
                experiment_info.save(bad)
        self.assertEqual(experiment_info.load(), before)


class RunIdentifierTests(InAScratchDirectory):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.auth = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.viewer = {'Authorization': f"Bearer {generate_token(test_account('viewer'))}"}
        cls.client = cls.app.test_client()

    def setUp(self):
        super().setUp()
        # An experiment that records the terminal voltage with its runs.
        from app.services import run_fields
        run_fields.save(fields=run_fields.LEGACY_FIELDS)
        self._forget()

    def tearDown(self):
        self._forget()
        super().tearDown()

    def _forget(self):
        with self.app.app_context():
            RunMetadata.query.filter(RunMetadata.run_number.in_([RUN, RUN + 1])).delete(synchronize_session=False)
            db.session.commit()

    def record(self, run=RUN):
        response = self.client.get(f'/experiment/get_run_metadata/{run}', headers=self.auth)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def label(self, **body):
        return self.client.post('/experiment/add_run_metadata', headers=self.auth,
                                json={'run_number': RUN, **body})

    def start(self, run=RUN):
        # As a start does: an earlier run under the number is archived first.
        from app.runs import directories, records
        with self.app.app_context():
            directories.archive(run)
            records.create_record(run, provenance=([], {}, None))

    def stored(self, run=RUN):
        with self.app.app_context():
            db.session.expire_all()
            return RunMetadata.query.filter_by(run_number=run).first().identifier

    # ── The description, through the routes ──

    def test_the_description_is_read_and_changed(self):
        got = self.client.get('/experiment/info', headers=self.auth).get_json()
        self.assertRegex(got['identifier'], UUID)
        self.assertEqual(got['identifier_uri'], f"urn:uuid:{got['identifier']}")
        self.assertEqual(got['license'], '')
        self.assertEqual([l['id'] for l in got['licenses']][:2], ['CC-BY-4.0', 'CC0-1.0'])

        put = self.client.put('/experiment/info', headers=self.auth,
                              json={'title': 'Alpha capture on 14N', 'creators': [ADA], 'license': 'CC-BY-4.0'})
        self.assertEqual(put.status_code, 200, put.get_json())
        again = self.client.get('/experiment/info', headers=self.auth).get_json()
        self.assertEqual((again['identifier'], again['title'], again['creators'], again['license']),
                         (got['identifier'], 'Alpha capture on 14N', [ADA], 'CC-BY-4.0'))
        # The page sends back all it was given, the identifier and the list of
        # licences included: that is not an attempt to change them.
        self.assertEqual(self.client.put('/experiment/info', headers=self.auth, json=again).status_code, 200)

    def test_a_bad_description_is_a_400_that_says_why(self):
        for body in ({'creators': [dict(ADA, orcid='0000-0002-1825-0098')]}, {'doi': 'x'}, {'title': 3},
                     {'identifier': 'something else'}, None, [], 'text', 5):
            response = self.client.put('/experiment/info', headers=self.auth, json=body)
            self.assertEqual(response.status_code, 400, body)
            self.assertTrue(response.get_json()['message'])
        response = self.client.put('/experiment/info', headers=self.auth, data='{not json',
                                   content_type='application/json')
        self.assertEqual(response.status_code, 400)

    def test_a_viewer_reads_the_description_and_cannot_change_it(self):
        self.assertEqual(self.client.get('/experiment/info', headers=self.viewer).status_code, 200)
        self.assertEqual(self.client.put('/experiment/info', headers=self.viewer,
                                         json={'title': 'x'}).status_code, 403)
        self.assertEqual(self.client.get('/experiment/info').status_code, 401)

    # ── Runs ──

    def test_a_run_gets_its_identifier_when_it_starts_and_keeps_it(self):
        self.start()
        first = self.record()['identifier']
        self.assertRegex(first, URN)
        self.label(target_name='labelled since', parameters={'terminal_voltage': 380})
        self.client.post('/experiment/update_run_flag', headers=self.auth, json={'run_number': RUN, 'flag': 'good'})
        self.assertEqual(self.record()['identifier'], first)
        self.assertEqual(self.stored(), first[len('urn:uuid:'):])
        # In the list of runs and in the run's page too.
        rows = self.client.get('/experiment/get_run_metadata', headers=self.auth).get_json()
        self.assertEqual(next(r for r in rows if r['run_number'] == RUN)['identifier'], first)
        detail = self.client.get(f'/data/runs/{RUN}', headers=self.auth).get_json()
        self.assertEqual((detail['identifier'], detail['doi']), (first, None))

    def test_no_two_runs_share_an_identifier(self):
        self.start(RUN)
        self.start(RUN + 1)
        self.assertNotEqual(self.record(RUN)['identifier'], self.record(RUN + 1)['identifier'])

    def test_new_data_under_an_old_number_are_another_dataset(self):
        self.start()
        first = self.record()['identifier']
        self.assertEqual(self.label(doi='10.5281/zenodo.42').status_code, 200)
        self.start()                                     # the run is overwritten
        record = self.record()
        self.assertNotEqual(record['identifier'], first)
        self.assertIsNone(record['doi'])

    def test_a_run_recorded_without_an_identifier_gets_one_when_first_read(self):
        # What a database looks like whose column was added without the
        # migration running (utils/db_repair.py).
        with self.app.app_context():
            db.session.add_all([RunMetadata(run_number=RUN), RunMetadata(run_number=RUN + 1)])
            db.session.commit()
        self.assertIsNone(self.stored())
        first = self.record()['identifier']
        self.assertRegex(first, URN)
        self.assertEqual(self.stored(), first[len('urn:uuid:'):])       # kept, not made up per request
        self.assertEqual(self.record()['identifier'], first)
        # The list names the rest in one go.
        rows = self.client.get('/experiment/get_run_metadata', headers=self.auth).get_json()
        by_run = {r['run_number']: r['identifier'] for r in rows}
        self.assertEqual(by_run[RUN], first)
        self.assertRegex(by_run[RUN + 1], URN)
        self.assertEqual(self.record(RUN + 1)['identifier'], by_run[RUN + 1])

    def test_the_doi_of_a_run_is_recorded_and_taken_away(self):
        self.start()
        self.assertIsNone(self.record()['doi'])
        self.assertEqual(self.label(doi='https://doi.org/10.5281/zenodo.1234567').status_code, 200)
        self.assertEqual(self.record()['doi'], '10.5281/zenodo.1234567')
        # Labelling the run otherwise leaves it.
        self.label(target_name='x')
        self.assertEqual(self.record()['doi'], '10.5281/zenodo.1234567')
        self.assertEqual(self.label(doi='').status_code, 200)
        self.assertIsNone(self.record()['doi'])

    def test_a_doi_that_is_not_one_is_refused_and_nothing_else_is_saved(self):
        self.start()
        for bad in ('zenodo.1234567', 5, ['10.5281/zenodo.1'], {'a': 1}, True):
            response = self.label(doi=bad, target_name='kept out')
            self.assertEqual(response.status_code, 400, bad)
            self.assertTrue(response.get_json()['message'])
        record = self.record()
        self.assertEqual((record['doi'], record['target_name']), (None, None))

    # ── metadata.json ──

    def test_the_run_directory_says_what_the_run_and_its_experiment_are_called(self):
        experiment_info.save({'title': 'Alpha capture on 14N', 'creators': [ADA], 'license': 'CC-BY-4.0',
                              'funding': ['ERC StG 852016'], 'doi': '10.5281/zenodo.42'})
        self.start()
        self.label(doi='10.5281/zenodo.43', target_name='TaN', parameters={'terminal_voltage': 380})
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=RUN).first()
            snapshot = build_run_metadata_snapshot(run, directory=self._tmp.name)
        self.assertEqual(snapshot['Schema Version'], 5)
        self.assertEqual(snapshot['Identifier'], self.record()['identifier'])
        self.assertEqual(snapshot['DOI'], '10.5281/zenodo.43')
        self.assertEqual(snapshot['Experiment'], {
            'Identifier': experiment_info.urn(experiment_info.load()['identifier']),
            'Title': 'Alpha capture on 14N', 'Description': None, 'Keywords': [], 'Creators': [ADA],
            'License': 'CC-BY-4.0', 'DOI': '10.5281/zenodo.42', 'Funding': ['ERC StG 852016'],
            'Facility': None})
        # Everything the earlier format had is where it was.
        # ('Probe Voltage' too, for a run that recorded one: this one did not.)
        self.assertNotIn('Probe Voltage', snapshot)
        for key in ('Run Number', 'Start Time', 'Stop Time', 'Duration (s)', 'Terminal Voltage',
                    'Run Type', 'Target Name', 'Accumulated Charge', 'Parameters',
                    'Units', 'User ID', 'User', 'Notes', 'Flag', 'Acquisition', 'Files', 'Updated At'):
            self.assertIn(key, snapshot)
        self.assertEqual((snapshot['Terminal Voltage'], snapshot['Target Name']), (380.0, 'TaN'))
        for key in ('Data', 'Board Configuration', 'Current', 'Statistics', 'ROOT', 'Other', 'Metadata',
                    'Total Artifact Bytes', 'Manifest'):
            self.assertIn(key, snapshot['Files'])
        json.dumps(snapshot)

    def test_a_run_without_a_doi_does_not_claim_one(self):
        self.start()
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=RUN).first()
            snapshot = build_run_metadata_snapshot(run, directory=self._tmp.name)
        self.assertNotIn('DOI', snapshot)
        self.assertIsNone(snapshot['Experiment']['License'])
        self.assertRegex(snapshot['Experiment']['Identifier'], URN)


class MigrationTests(unittest.TestCase):
    """scripts/ensure_db.py is what brings a project's database up to date at start."""

    OLD = """
        CREATE TABLE user (id INTEGER NOT NULL PRIMARY KEY, username VARCHAR(64),
                           email VARCHAR(120), password_hash VARCHAR(128));
        CREATE TABLE run_metadata (id INTEGER NOT NULL PRIMARY KEY, run_number INTEGER,
            start_time DATETIME, end_time DATETIME, notes TEXT, accumulated_charge FLOAT,
            target_name VARCHAR(64), terminal_voltage FLOAT, probe_voltage FLOAT,
            run_type VARCHAR(64), flag VARCHAR(32), user_id INTEGER, board_info TEXT,
            software_versions TEXT, sync_mode VARCHAR(32), username VARCHAR(64), parameters TEXT);
        INSERT INTO run_metadata (id, run_number, notes) VALUES (1, 41, 'first');
        INSERT INTO run_metadata (id, run_number, notes) VALUES (2, 42, 'second');
        CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY);
    """

    def _ensure(self, path):
        env = dict(os.environ, DATABASE_URL=f'sqlite:///{path}', TEST_FLAG='True')
        res = subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'ensure_db.py'),
                              os.path.join(SERVER_DIR, 'migrations')],
                             env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)

    def _rows(self, path):
        con = sqlite3.connect(path)
        try:
            return con.execute('SELECT run_number, notes, identifier, doi FROM run_metadata '
                               'ORDER BY run_number').fetchall()
        finally:
            con.close()

    def _database(self, path, revision):
        con = sqlite3.connect(path)
        con.executescript(self.OLD + f"INSERT INTO alembic_version VALUES ('{revision}');")
        con.commit()
        con.close()

    def test_the_migration_names_the_runs_already_recorded(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'app.db')
            self._database(path, 'd7e1b4a02c96')
            self._ensure(path)
            rows = self._rows(path)
            self.assertEqual([(r[0], r[1], r[3]) for r in rows], [(41, 'first', None), (42, 'second', None)])
            for row in rows:
                self.assertRegex(row[2], UUID)
            self.assertNotEqual(rows[0][2], rows[1][2])
            # Bringing it up to date again changes nothing: the names are final.
            self._ensure(path)
            self.assertEqual(self._rows(path), rows)

    def test_a_database_stamped_ahead_of_its_columns_still_gets_them(self):
        # The repair adds the columns without running the migration, then does
        # the migration's data step itself (db_repair.backfill): the runs
        # already recorded get their identifiers there and then.
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'app.db')
            self._database(path, 'e2f8c5b17a40')
            self._ensure(path)
            rows = self._rows(path)
            self.assertEqual([(r[0], r[1], r[3]) for r in rows], [(41, 'first', None), (42, 'second', None)])
            for row in rows:
                self.assertRegex(row[2], UUID)
            self.assertNotEqual(rows[0][2], rows[1][2])


if __name__ == '__main__':
    unittest.main()
