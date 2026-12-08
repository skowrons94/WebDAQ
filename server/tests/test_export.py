"""
Getting data out: a selection of runs as a dataset.

* What goes in is chosen, and its size is known before anything is written.
* The dataset is an RO-Crate: the checker of services/crate_check.py finds
  nothing wrong with any dataset made here, and finds what is made wrong.
* Every file is listed with its size and SHA-256; the "check" action and the
  program included in the dataset both notice a file that changed.
* A data file larger than 4 GB goes through without being held in memory.
* An export can be stopped, is refused when the disk would fill, is marked
  when the server was stopped under it, and is removed after its time.
* Where else it may be written is the installation's list, not the browser's.
* Viewers read; operators and tokens that may act export; the trail says so.
"""

import csv
import errno
import io
import json
import os
import subprocess
import sys
import time
import tracemalloc
import unittest
import zipfile
from datetime import datetime, timedelta, timezone
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_experiment_access as base

from app import db                                           # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app import logbook                                      # noqa: E402
from app.services import (audit, backup, crate_check, dataset, experiment_info,   # noqa: E402
                          exports)

ORCID = '0000-0002-1825-0097'


def write(path, content):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    if isinstance(content, str):
        content = content.encode('utf-8')        # the same bytes on every system
    with open(path, 'wb') as f:
        f.write(content)


class ExportCase(base.InItsOwnExperiment):
    """An experiment with a description, three runs (one without files) and a logbook entry."""

    def setUp(self):
        super().setUp()
        patch = mock.patch.object(audit, 'EXPERIMENT_FILE', os.path.join(os.getcwd(), 'conf', 'audit.jsonl'))
        patch.start()
        self.addCleanup(patch.stop)
        audit.refused_limit.clear()
        self.make('ana', 'admin')
        self.make('oleg', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.oleg, self.vera = (self.login(n) for n in ('ana', 'oleg', 'vera'))
        experiment_info.save({
            'title': 'Alpha capture on 14N', 'description': 'Cross section of 14N(a,g)18F below 1 MeV.',
            'keywords': ['nuclear astrophysics', 'underground'],
            'creators': [{'name': 'Maria Rossi', 'orcid': ORCID, 'affiliation': 'INFN LNGS', 'ror': '02s8k0k61'},
                         {'name': 'Luca Bianchi'}],
            'license': 'CC-BY-4.0', 'funding': ['ERC grant 123456'], 'facility': 'LUNA 400 kV'})
        self.t0 = datetime(2026, 3, 14, 8, 0, 0)
        boards = [{'board_id': 0, 'configured_name': 'V1730', 'model_name': 'V1730S', 'serial_number': 1234,
                   'roc_firmware': '4.25', 'vendor': 'CAEN'}]
        parameters = {'terminal_voltage': {'value': 380.5, 'label': 'Terminal voltage', 'type': 'number',
                                           'unit': 'kV', 'description': 'Accelerator terminal'}}
        with self.app.app_context():
            for number, name, kind, flag in ((41, 'LiF target', 'longrun', 'good'),
                                             (42, 'Background', 'background', 'unknown'),
                                             (43, 'No files', 'scan', 'bad')):
                run = RunMetadata(run_number=number, start_time=self.t0 + timedelta(days=number - 41),
                                  end_time=self.t0 + timedelta(days=number - 41, hours=1),
                                  target_name=name, run_type=kind, flag=flag, username='oleg',
                                  accumulated_charge=12.5 * (number - 40), notes='=SUM(A1) is a note | with a bar',
                                  parameters=json.dumps(parameters), identifier=experiment_info.mint())
                run.set_board_info(boards)
                run.set_software_versions({'webdaq': 'v1.2.3', 'python': '3.12'})
                db.session.add(run)
            db.session.commit()
        self.raw = os.urandom(300 * 1024)
        for number in (41, 42):
            folder = os.path.join('data', f'run{number}')
            write(os.path.join(folder, f'run_{number}_0000.caendat'), self.raw)
            write(os.path.join(folder, 'V1730_0.json'), json.dumps({'dgtzs': {'id': 0}, 'registers': {'0x8000': 1}}))
            write(os.path.join(folder, 'V1730_0.cal'), '0 0.0 1.0\n1 0.5 2.0\n')
            write(os.path.join(folder, 'calib_history.jsonl'), '{"t": 1}\n')
            write(os.path.join(folder, 'roi.json'), '{"rois": []}')
            write(os.path.join(folder, 'current.txt'),
                  '### Start time: 2026-03-14 08:00:00.000000 ###\n# Time(s)\tCh0(uA)\n0.0\t1.0\n1.0\t1.0\n')
            write(os.path.join(folder, 'stats.csv'), '# Metric: TV | unit: kV | source: tv\ntime,TV\n0,380\n')
            write(os.path.join(folder, 'scratch.tmp'), 'half')
            write(os.path.join(folder, 'someone left this.txt'), 'not the acquisition\'s')
        write(os.path.join('data', 'run41', 'run41.root'), b'root' * 1000)
        with self.app.app_context():
            entry = logbook.create({'text': 'Beam retuned before the run.', 'run_number': 41,
                                    'subject': 'Retune'}, 'oleg')
            logbook.add_attachment(entry.identifier, io.BytesIO(b'\x89PNG fake'), 'beam spot.png', 'oleg')
            self.entry = entry.identifier

    # ── helpers ──
    def export(self, auth=None, expect=202, wait=True, **body):
        body.setdefault('selection', {'runs': [41, 42]})
        response = self.client.post('/exports', headers=auth or self.oleg, json=body)
        self.assertEqual(response.status_code, expect, response.get_json())
        if expect != 202:
            return response.get_json()
        made = response.get_json()['export']
        if not wait:
            return made
        with self.app.app_context():
            state = exports.wait(made['id'], 120)
        return state

    def tree(self, state):
        with self.app.app_context():
            tree = exports.open_tree(state)
        self.addCleanup(tree.close)
        return tree

    def read(self, tree, member):
        with tree.open(member) as stream:
            return stream.read()

    def check(self, state, **options):
        # Closed at once: an export that is being read cannot be removed on Windows.
        with self.app.app_context():
            tree = exports.open_tree(state)
        try:
            return crate_check.check(tree, **options)
        finally:
            tree.close()

    def trail(self):
        return [e['summary'] for e in sorted(audit.experiment_log.entries(), key=lambda e: e['ts'])]


class EstimateTests(ExportCase):
    def test_the_size_is_known_before_anything_is_written(self):
        response = self.client.post('/exports/estimate', headers=self.oleg,
                                    json={'selection': {'runs': [41, 42, 43]}, 'contents': ['raw', 'converted']})
        self.assertEqual(response.status_code, 200, response.get_json())
        found = response.get_json()
        self.assertEqual(found['runs'], [41, 42, 43])
        self.assertEqual(found['by_content']['raw'], {'files': 2, 'bytes': 2 * len(self.raw)})
        self.assertEqual(found['by_content']['converted'], {'files': 1, 'bytes': 4000})
        self.assertEqual(found['by_content']['calibration']['files'], 4)
        self.assertEqual(found['total_bytes'], 2 * len(self.raw) + 4000)
        self.assertTrue(found['fits'])
        self.assertEqual(found['left_out'], 2)          # the two files nobody knows the kind of
        self.assertFalse(os.path.exists('exports'))     # asking wrote nothing

    def test_a_viewer_looks_but_does_not_export(self):
        for address in ('/exports/estimate', '/exports'):
            response = self.client.post(address, headers=self.vera, json={'selection': {'runs': [41]}})
            self.assertEqual(response.status_code, 403, address)
        self.assertEqual(self.client.get('/exports', headers=self.vera).status_code, 200)
        self.assertEqual(self.client.get('/exports/options', headers=self.vera).status_code, 200)

    def test_what_is_not_a_selection_is_refused_as_such(self):
        for body in ({}, {'selection': []}, {'selection': {'runs': []}}, {'selection': {'runs': ['41']}},
                     {'selection': {'runs': [41]}, 'contents': ['everything']},
                     {'selection': {'runs': [41]}, 'contents': []},
                     {'selection': {'filter': {}}}, {'selection': {'filter': {'from': 'yesterday'}}},
                     {'selection': {'filter': {'from': '2026-03-15', 'to': '2026-03-14'}}},
                     {'selection': {'runs': [41]}, 'format': 'tar'},
                     {'selection': {'runs': [41]}, 'compress': 'yes'}):
            response = self.client.post('/exports', headers=self.oleg, json=body)
            self.assertEqual(response.status_code, 400, (body, response.get_json()))
            self.assertIn('message', response.get_json())
        response = self.client.post('/exports', headers=self.oleg, json={'selection': {'runs': [41, 999]}})
        self.assertEqual(response.status_code, 404)
        self.assertIn('999', response.get_json()['message'])

    def test_runs_are_chosen_by_date_type_and_flag(self):
        def chosen(**filter):
            response = self.client.post('/exports/estimate', headers=self.oleg, json={'selection': {'filter': filter}})
            self.assertEqual(response.status_code, 200, response.get_json())
            return response.get_json()['runs']
        self.assertEqual(chosen(**{'from': '2026-03-15'}), [42, 43])
        self.assertEqual(chosen(**{'from': '2026-03-14', 'to': '2026-03-15'}), [41, 42])
        self.assertEqual(chosen(run_types=['background', 'scan']), [42, 43])
        self.assertEqual(chosen(flags=['good', 'unknown']), [41, 42])
        self.assertEqual(chosen(flags=['bad']), [43])
        response = self.client.post('/exports/estimate', headers=self.oleg,
                                    json={'selection': {'filter': {'flags': ['good'], 'run_types': ['scan']}}})
        self.assertEqual(response.status_code, 404)
        response = self.client.post('/exports/estimate', headers=self.oleg, json={'selection': {'all': True}})
        self.assertEqual(response.get_json()['runs'], [41, 42, 43])

    def test_the_run_being_taken_is_left_out(self):
        with open(os.path.join('conf', 'settings.json'), 'w', encoding='utf-8') as f:
            json.dump({'running': True, 'run': 42, 'boards': []}, f)
        with mock.patch('app.boards.manager._manager', None):
            response = self.client.post('/exports/estimate', headers=self.oleg,
                                        json={'selection': {'runs': [41, 42]}})
            self.assertEqual(response.get_json()['runs'], [41])
            self.assertEqual(response.get_json()['skipped'], [{'run_number': 42, 'reason': 'still being taken'}])
            response = self.client.post('/exports/estimate', headers=self.oleg, json={'selection': {'runs': [42]}})
            self.assertEqual(response.status_code, 409)


class DatasetTests(ExportCase):
    def test_a_zip_is_laid_out_as_the_readme_says_and_is_a_valid_crate(self):
        state = self.export(selection={'runs': [41, 42, 43]}, contents=list(dataset.CONTENT_KEYS))
        self.assertEqual(state['status'], 'done', state)
        self.assertEqual([o['name'] for o in state['outputs']], [state['name'] + '.zip'])
        self.assertTrue(os.path.isfile(os.path.join('exports', state['id'], state['name'] + '.zip')))
        tree = self.tree(state)
        names = set(tree.names())
        for member in ('ro-crate-metadata.json', 'README.md', 'runs.csv', 'runs.json', 'manifest-sha256.txt',
                       'verify.py', 'logbook/logbook.md', 'logbook/logbook.json',
                       f'logbook/attachments/{self.entry}/beam spot.png',
                       'runs/run41/run_41_0000.caendat', 'runs/run41/run41.root', 'runs/run41/metadata.json',
                       'runs/run41/ro-crate-metadata.json', 'runs/run41/V1730_0.json', 'runs/run41/V1730_0.cal',
                       'runs/run41/calib_history.jsonl', 'runs/run41/roi.json', 'runs/run41/current.txt',
                       'runs/run41/stats.csv', 'runs/run41/report.md', 'runs/run42/run_42_0000.caendat',
                       # a run without a directory still has its record
                       'runs/run43/metadata.json', 'runs/run43/ro-crate-metadata.json'):
            self.assertIn(member, names)
        self.assertFalse([n for n in names if n.endswith('.tmp') or 'someone left' in n])
        # Everything is under one folder of the dataset's name.
        with zipfile.ZipFile(os.path.join('exports', state['id'], state['name'] + '.zip')) as archive:
            self.assertTrue(all(i.filename.startswith(state['name'] + '/') for i in archive.infolist()))
            raw = archive.getinfo(f"{state['name']}/runs/run41/run_41_0000.caendat")
            self.assertEqual(raw.compress_type, zipfile.ZIP_STORED)       # the data are not recompressed
            self.assertEqual(archive.getinfo(f"{state['name']}/README.md").compress_type, zipfile.ZIP_DEFLATED)
        self.assertEqual(self.read(tree, 'runs/run41/run_41_0000.caendat'), self.raw)

        result = crate_check.check(tree)
        self.assertEqual(result['problems'], [])
        self.assertTrue(result['ok'])
        self.assertEqual(result['nested'], 3)
        self.assertEqual(result['files_checked'], len(names) - 2)        # all but the crate and the checksum list

    def test_the_crate_describes_the_experiment_its_people_and_every_run(self):
        state = self.export(selection={'runs': [41, 42]})
        tree = self.tree(state)
        crate = json.loads(self.read(tree, 'ro-crate-metadata.json'))
        self.assertEqual(crate['@context'][0], 'https://w3id.org/ro/crate/1.1/context')
        entities = {e['@id']: e for e in crate['@graph']}
        root = entities['./']
        self.assertEqual(root['name'], 'Alpha capture on 14N')
        self.assertTrue(root['identifier'].startswith('urn:uuid:'))
        self.assertEqual(root['license'], {'@id': 'https://creativecommons.org/licenses/by/4.0/'})
        self.assertEqual(entities['https://creativecommons.org/licenses/by/4.0/']['identifier'], 'CC-BY-4.0')
        person = entities[f'https://orcid.org/{ORCID}']
        self.assertEqual((person['@type'], person['name']), ('Person', 'Maria Rossi'))
        self.assertEqual(entities[person['affiliation']['@id']]['name'], 'INFN LNGS')
        self.assertEqual(person['affiliation']['@id'], 'https://ror.org/02s8k0k61')
        self.assertIn({'@id': 'runs/run41/'}, root['hasPart'])
        run = entities['runs/run41/']
        self.assertEqual(run['@type'], 'Dataset')
        self.assertTrue(run['identifier'].startswith('urn:uuid:'))
        raw = entities['runs/run41/run_41_0000.caendat']
        self.assertEqual(raw['contentSize'], str(len(self.raw)))
        import hashlib
        self.assertEqual(raw['sha256'], hashlib.sha256(self.raw).hexdigest())
        voltage = entities['#run41-parameter-terminal-voltage']
        self.assertEqual((voltage['value'], voltage['unitText']), (380.5, 'kV'))
        action = entities['#run41-acquisition']
        board = entities['#board-v1730s-1234']
        self.assertIn({'@id': board['@id']}, action['instrument'])
        self.assertEqual((board['serialNumber'], board['manufacturer']), ('1234', 'CAEN'))
        # One board in two runs is one entity.
        self.assertEqual(len([e for e in entities if e.startswith('#board-')]), 1)
        self.assertEqual(entities['#funding-1']['name'], 'ERC grant 123456')
        # The run's own crate lists its files with their checksums too.
        inner = {e['@id']: e for e in json.loads(self.read(tree, 'runs/run41/ro-crate-metadata.json'))['@graph']}
        self.assertEqual(inner['run_41_0000.caendat']['sha256'], raw['sha256'])
        self.assertIn('sha256', inner['metadata.json'])

    def test_the_readme_and_the_run_table_say_what_the_dataset_is(self):
        state = self.export(selection={'runs': [41, 42, 43]}, contents=['metadata', 'monitoring', 'calibration'])
        tree = self.tree(state)
        readme = self.read(tree, 'README.md').decode('utf-8')
        for expected in ('# Alpha capture on 14N', 'Cross section of 14N(a,g)18F', 'Maria Rossi (INFN LNGS, ORCID',
                         'Creative Commons Attribution 4.0 International (CC-BY-4.0)', '## How to cite',
                         'Rossi; Luca Bianchi (2026). Alpha capture on 14N [Data set]. LUNA 400 kV. urn:uuid:',
                         '## The runs', '| 41 |', 'Terminal voltage (kV)', '380.5', '## How the files are laid out',
                         'runs/run<N>/', '## How to read the files', 'current.txt', 'energy = offset + slope',
                         'python verify.py', 'Left out on purpose: raw data files', 'ERC grant 123456',
                         '`terminal_voltage`: Terminal voltage, in kV — Accelerator terminal'):
            self.assertIn(expected, readme)
        self.assertNotIn('.caendat', readme)             # nothing about files that are not in it
        self.assertNotIn('SIMULATED', readme)
        self.assertNotIn('runs/run41/run_41_0000.caendat', tree.names())

        rows = list(csv.DictReader(io.StringIO(self.read(tree, 'runs.csv').decode('utf-8'))))
        self.assertEqual([r['run_number'] for r in rows], ['41', '42', '43'])
        self.assertEqual(rows[0]['terminal_voltage'], '380.5')
        self.assertEqual(rows[0]['name'], 'LiF target')
        self.assertEqual(rows[0]['accumulated_charge_uC'], '12.5')
        self.assertEqual(rows[0]['simulated'], 'false')
        self.assertTrue(rows[0]['identifier'].startswith('urn:uuid:'))
        self.assertEqual(rows[0]['directory'], 'runs/run41/')
        # Free text that a spreadsheet would run as a formula is kept as text.
        self.assertTrue(rows[0]['notes'].startswith("'=SUM"))
        table = json.loads(self.read(tree, 'runs.json'))
        self.assertEqual(table['runs'][0]['parameters'][0]['Unit'], 'kV')
        self.assertIn({'key': 'terminal_voltage', 'label': 'Terminal voltage', 'unit': 'kV',
                       'description': 'Accelerator terminal'}, table['columns'])

        record = json.loads(self.read(tree, 'runs/run41/metadata.json'))
        self.assertEqual(record['Files']['Data'], [])
        self.assertIn('run_41_0000.caendat', record['Files']['Not In This Dataset'])
        self.assertEqual({item['Name'] for item in record['Files']['Manifest']},
                         {'V1730_0.cal', 'calib_history.jsonl', 'current.txt', 'stats.csv'})
        self.assertEqual(len(record['Files']['Manifest'][0]['SHA-256']), 64)
        self.assertEqual(self.check(state)['problems'], [])

    def test_simulated_runs_are_said_to_be(self):
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=42).one()
            run.set_software_versions({'webdaq': 'v1', 'acquisition_mode': 'mock'})
            db.session.commit()
        state = self.export()
        tree = self.tree(state)
        self.assertIn('**SIMULATED DATA.** Some of these runs', self.read(tree, 'README.md').decode('utf-8'))
        crate = json.loads(self.read(tree, 'ro-crate-metadata.json'))
        root = next(e for e in crate['@graph'] if e['@id'] == './')
        self.assertTrue(root['description'].startswith('SIMULATED DATA'))

    def test_one_zip_per_run_is_the_same_dataset(self):
        state = self.export(format='split')
        self.assertEqual(sorted(o['name'] for o in state['outputs']),
                         sorted(f"{state['name']}-{part}.zip" for part in ('description', 'run41', 'run42')))
        self.assertEqual(state['outputs'][0]['name'], f"{state['name']}-description.zip")
        with zipfile.ZipFile(os.path.join(state['directory'], f"{state['name']}-run41.zip")) as archive:
            self.assertTrue(all(i.filename.startswith(f"{state['name']}/runs/run41/") for i in archive.infolist()))
        self.assertEqual(self.check(state)['problems'], [])

    def test_a_directory_is_checked_by_the_program_inside_it(self):
        state = self.export(format='directory')
        root = os.path.join(state['directory'], state['name'])
        self.assertTrue(os.path.isdir(root))
        self.assertFalse(os.path.exists(root + '.part'))
        ran = subprocess.run([sys.executable, '-I', os.path.join(root, 'verify.py')], capture_output=True, text=True)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        self.assertIn('Every listed file is whole.', ran.stdout)
        self.assertIn('0 problem(s), 0 file(s) not listed', ran.stdout)
        # The same checksums as sha256sum reads them.
        import hashlib
        with open(os.path.join(root, 'manifest-sha256.txt'), encoding='utf-8') as f:
            lines = f.read().splitlines()
        self.assertEqual(len(lines), len(dataset.DirectoryTree(root).names()) - 1)
        for line in lines:
            digest, member = line.split('  ', 1)
            with open(os.path.join(root, *member.split('/')), 'rb') as f:
                self.assertEqual(hashlib.sha256(f.read()).hexdigest(), digest, member)

        # One byte changed, one file gone, one file too many.
        with open(os.path.join(root, 'runs', 'run41', 'run_41_0000.caendat'), 'r+b') as f:
            f.seek(100)
            f.write(bytes([self.raw[100] ^ 1]))
        os.unlink(os.path.join(root, 'runs', 'run42', 'current.txt'))
        write(os.path.join(root, 'runs', 'run42', 'added later.txt'), 'x')
        ran = subprocess.run([sys.executable, '-I', os.path.join(root, 'verify.py'), root], capture_output=True, text=True)
        self.assertEqual(ran.returncode, 1, ran.stdout)
        self.assertIn('PROBLEM  runs/run41/run_41_0000.caendat: its content is not what was written', ran.stdout)
        self.assertIn('PROBLEM  runs/run42/current.txt: missing', ran.stdout)
        self.assertIn('NOT LISTED  runs/run42/added later.txt', ran.stdout)

        # And the "check" of the export says the same.
        response = self.client.post(f"/exports/{state['id']}/verify", headers=self.oleg)
        self.assertEqual(response.status_code, 202, response.get_json())
        deadline = time.time() + 30
        while time.time() < deadline:
            shown = self.client.get(f"/exports/{state['id']}", headers=self.vera).get_json()['export']
            if shown['verified']:
                break
            time.sleep(0.05)
        self.assertFalse(shown['verified']['ok'])
        problems = ' | '.join(shown['verified']['problems'])
        self.assertIn('runs/run41/run_41_0000.caendat is not what was written', problems)
        self.assertIn('runs/run42/current.txt is listed but is not in the dataset', problems)
        self.assertIn('runs/run42/added later.txt is in the dataset but the crate does not list it', problems)

    def test_a_whole_export_passes_its_check(self):
        state = self.export()
        with self.app.app_context():
            shown = exports.verify(state['id'], wait=True)
        self.assertEqual(shown['verified']['problems'], [])
        self.assertTrue(shown['verified']['ok'])
        self.assertGreater(shown['verified']['bytes_checked'], 2 * len(self.raw))
        self.assertIn('Checked the files of the export of runs 41, 42', self.trail() + [
            audit.sentence('exports.verify_export', 202, {}, {}, {'what': 'runs 41, 42'})])


class ValidatorTests(ExportCase):
    """The checker finds what is wrong, in a crate made wrong on purpose."""

    def setUp(self):
        super().setUp()
        state = self.export(format='directory', contents=['metadata', 'monitoring'])
        self.root = os.path.join(state['directory'], state['name'])
        with open(os.path.join(self.root, 'ro-crate-metadata.json'), encoding='utf-8') as f:
            self.crate = json.load(f)

    def problems(self, change, tree=True):
        document = json.loads(json.dumps(self.crate))
        change(document, {e['@id']: e for e in document['@graph']})
        found = crate_check.check_document(document, dataset.DirectoryTree(self.root) if tree else None)
        return ' | '.join(found['problems'])

    def test_the_untouched_crate_passes(self):
        self.assertEqual(self.problems(lambda d, e: None), '')
        self.assertEqual(self.problems(lambda d, e: None, tree=False), '')

    def test_the_root_entities(self):
        self.assertIn('does not name the RO-Crate 1.1 context',
                      self.problems(lambda d, e: d.update({'@context': 'https://schema.org'})))
        self.assertIn('no metadata descriptor',
                      self.problems(lambda d, e: d['@graph'].remove(e['ro-crate-metadata.json'])))
        self.assertIn('does not conform to',
                      self.problems(lambda d, e: e['ro-crate-metadata.json'].pop('conformsTo')))
        self.assertIn('the root dataset has no name', self.problems(lambda d, e: e['./'].pop('name')))
        self.assertIn('states no licence', self.problems(lambda d, e: e['./'].pop('license')))
        self.assertIn('no datePublished in ISO 8601',
                      self.problems(lambda d, e: e['./'].update(datePublished='14 March 2026')))
        self.assertIn('the root is not a Dataset', self.problems(lambda d, e: e['./'].update({'@type': 'Thing'})))
        self.assertIn('@graph is not a list', self.problems(lambda d, e: d.update({'@graph': {}})))

    def test_references_must_lead_somewhere(self):
        found = self.problems(lambda d, e: d['@graph'].remove(e[f'https://orcid.org/{ORCID}']))
        self.assertIn(f'./ refers to https://orcid.org/{ORCID} (creator), which is not described', found)
        self.assertIn('is described twice', self.problems(lambda d, e: d['@graph'].append(dict(e['./']))))

    def test_files_must_be_there_and_be_what_is_listed(self):
        name = 'runs/run41/current.txt'
        self.assertIn(f'{name}x is listed but is not in the dataset',
                      self.problems(lambda d, e: e[name].update({'@id': name + 'x'}) or
                                    e['runs/run41/']['hasPart'].append({'@id': name + 'x'})))
        self.assertIn(f'{name} is 81 bytes, and listed as 5', self.problems(lambda d, e: e[name].update(contentSize='5')))
        self.assertIn(f'{name} is not what was written', self.problems(lambda d, e: e[name].update(sha256='0' * 64)))
        self.assertIn(f'the sha256 of {name} is not a SHA-256', self.problems(lambda d, e: e[name].update(sha256='abc')))
        self.assertIn(f'{name} is not part of the root dataset',
                      self.problems(lambda d, e: e['runs/run41/']['hasPart'].remove({'@id': name})))
        self.assertIn('the directory runs/run99/ is not in the dataset',
                      self.problems(lambda d, e: d['@graph'].append({'@id': 'runs/run99/', '@type': 'Dataset'}) or
                                    e['./']['hasPart'].append({'@id': 'runs/run99/'})))

    def test_people_organisations_licence_and_instruments(self):
        orcid = f'https://orcid.org/{ORCID}'
        self.assertIn(f'the person {orcid} has no name', self.problems(lambda d, e: e[orcid].pop('name')))
        self.assertIn('is not the address of an ORCID iD', self.problems(
            lambda d, e: [e[orcid].update({'@id': 'https://orcid.org/1234'}),
                          [c.update({'@id': 'https://orcid.org/1234'}) for x in d['@graph']
                           for c in (x.get('creator') or []) if isinstance(c, dict) and c['@id'] == orcid]]))
        self.assertIn('the organisation https://ror.org/02s8k0k61 has no name',
                      self.problems(lambda d, e: e['https://ror.org/02s8k0k61'].pop('name')))
        licence = 'https://creativecommons.org/licenses/by/4.0/'
        self.assertIn(f'the licence {licence} has no name', self.problems(lambda d, e: e[licence].pop('name')))
        self.assertIn('the instrument #board-v1730s-1234 of #run41-acquisition has no name',
                      self.problems(lambda d, e: e['#board-v1730s-1234'].pop('name')))

    def test_a_run_directorys_own_crate_is_checked_too(self):
        path = os.path.join(self.root, 'runs', 'run41', 'ro-crate-metadata.json')
        with open(path, encoding='utf-8') as f:
            inner = json.load(f)
        next(e for e in inner['@graph'] if e['@id'] == './').pop('description')
        with open(path, 'w', encoding='utf-8') as f:
            json.dump(inner, f)
        found = crate_check.check(dataset.DirectoryTree(self.root))
        self.assertIn('runs/run41/: the root dataset has no description', found['problems'])
        # ...and the file itself is no longer what the dataset's crate lists.
        self.assertTrue(any('runs/run41/ro-crate-metadata.json is' in p for p in found['problems']))

    def test_the_crate_a_run_directory_always_had_passes(self):
        """What the server writes next to every run (services/ro_crate.py), with its files beside it."""
        with self.app.app_context():
            from app.services.run_metadata_snapshot import sync_run_metadata_file
            self.assertTrue(sync_run_metadata_file(RunMetadata.query.filter_by(run_number=41).one()))
        found = crate_check.check(dataset.DirectoryTree(os.path.join('data', 'run41')), complete=False)
        # Its two stray files are files of the directory, listed like any other.
        self.assertEqual(found['problems'], [])


class LargeFileTests(ExportCase):
    def test_a_file_larger_than_4_gb_goes_through_without_being_held_in_memory(self):
        size = 4 * 1024 ** 3 + 123456
        path = os.path.join('data', 'run42', 'run_42_0001.caendat')
        with open(path, 'wb') as f:
            f.truncate(size)                      # sparse: no blocks on the disk
        tracemalloc.start()
        try:
            state = self.export(selection={'runs': [42]}, contents=['raw', 'metadata'], compress=True)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(state['status'], 'done', state)
        self.assertLess(peak, 64 * 1024 * 1024)
        archive_path = os.path.join(state['directory'], state['outputs'][0]['name'])
        self.assertLess(os.path.getsize(archive_path), 64 * 1024 * 1024)     # zeros compress
        with zipfile.ZipFile(archive_path) as archive:
            info = archive.getinfo(f"{state['name']}/runs/run42/run_42_0001.caendat")
            self.assertEqual(info.file_size, size)
            self.assertEqual(info.compress_type, zipfile.ZIP_DEFLATED)
        tree = self.tree(state)
        crate = {e['@id']: e for e in json.loads(self.read(tree, 'ro-crate-metadata.json'))['@graph']}
        self.assertEqual(crate['runs/run42/run_42_0001.caendat']['contentSize'], str(size))
        self.assertGreater(state['content_bytes'], size)
        # The check reads it back the same way.
        tracemalloc.start()
        try:
            result = crate_check.check(tree)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertEqual(result['problems'], [])
        self.assertLess(peak, 64 * 1024 * 1024)


class JobTests(ExportCase):
    def slow(self, seconds_per_piece=0.01, piece=16 * 1024):
        """Make writing slow enough to be caught in the act."""
        original = dataset._Hashed.write

        def write(hashed, block):
            time.sleep(seconds_per_piece)
            original(hashed, block)
        for patch in (mock.patch.object(dataset, 'CHUNK', piece), mock.patch.object(dataset._Hashed, 'write', write)):
            patch.start()
            self.addCleanup(patch.stop)

    def test_an_export_shows_its_progress_and_can_be_stopped(self):
        self.slow()
        made = self.export(wait=False)
        self.assertEqual(made['status'], 'waiting')
        deadline = time.time() + 20
        shown = made
        while time.time() < deadline and not (shown['status'] == 'building' and shown['done_bytes'] > 0):
            shown = self.client.get(f"/exports/{made['id']}", headers=self.vera).get_json()['export']
            time.sleep(0.02)
        self.assertEqual(shown['status'], 'building')
        self.assertTrue(shown['active'])
        self.assertLess(shown['done_bytes'], shown['total_bytes'])
        # A page opened now finds it in the list.
        listed = self.client.get('/exports', headers=self.vera).get_json()['exports']
        self.assertEqual([e['id'] for e in listed], [made['id']])
        self.assertEqual(self.client.delete(f"/exports/{made['id']}", headers=self.oleg).status_code, 409)

        response = self.client.post(f"/exports/{made['id']}/cancel", headers=self.oleg)
        self.assertEqual(response.status_code, 200, response.get_json())
        with self.app.app_context():
            state = exports.wait(made['id'], 30)
        self.assertEqual(state['status'], 'cancelled')
        self.assertEqual(state['outputs'], [])
        # Nothing half-written is left.
        self.assertEqual(os.listdir(os.path.join('exports', made['id'])), ['export.json'])
        self.assertEqual(self.client.post(f"/exports/{made['id']}/cancel", headers=self.oleg).status_code, 409)
        self.assertEqual(self.client.get(f"/exports/{made['id']}/download", headers=self.oleg).status_code, 409)
        self.assertIn('Started the export of runs 41, 42', self.trail())
        self.assertIn('Stopped the export of runs 41, 42', self.trail())
        self.assertEqual(self.client.delete(f"/exports/{made['id']}", headers=self.oleg).status_code, 200)
        self.assertFalse(os.path.exists(os.path.join('exports', made['id'])))

    def test_a_second_export_waits_for_the_first(self):
        self.slow(0.005)
        first = self.export(wait=False, contents=['raw'])
        second = self.export(wait=False, contents=['monitoring'])
        with self.app.app_context():
            self.assertEqual(exports.cancel(second['id'])['status'], 'cancelled')    # stopped while waiting
            self.assertEqual(exports.wait(first['id'], 60)['status'], 'done')
            self.assertEqual(exports.get(second['id'])['status'], 'cancelled')

    def test_an_export_that_would_fill_the_disk_is_refused(self):
        with mock.patch.object(exports, 'free_bytes', return_value=exports.RESERVE_BYTES + 100000):
            response = self.client.post('/exports/estimate', headers=self.oleg, json={'selection': {'runs': [41, 42]}})
            self.assertFalse(response.get_json()['fits'])
            self.assertEqual(response.get_json()['free_bytes'], exports.RESERVE_BYTES + 100000)
            refused = self.export(expect=507)
            self.assertIn('Not enough room', refused['message'])
            self.assertIn('always left free for data taking', refused['message'])
            # A small one still fits.
            made = self.client.post('/exports', headers=self.oleg,
                                    json={'selection': {'runs': [43]}, 'contents': ['metadata']})
            self.assertEqual(made.status_code, 202)
            with self.app.app_context():
                exports.wait(made.get_json()['export']['id'], 30)
        self.assertEqual(len(os.listdir('exports')), 1)

    def test_a_disk_that_fills_while_writing_leaves_nothing_behind(self):
        original = dataset.ZipSink.open
        calls = []

        def full(sink, member, **options):
            calls.append(member)
            if len(calls) == 3:
                raise OSError(errno.ENOSPC, 'No space left on device')
            return original(sink, member, **options)
        with mock.patch.object(dataset.ZipSink, 'open', full):
            state = self.export()
        self.assertEqual(state['status'], 'failed')
        self.assertIn('filled up while the dataset was being written', state['error'])
        self.assertEqual(os.listdir(os.path.join('exports', state['id'])), ['export.json'])

    def test_an_export_the_server_was_stopped_under_says_so(self):
        os.makedirs(os.path.join('exports', '20260314T080000Z-abcdef'))
        directory = os.path.abspath(os.path.join('exports', '20260314T080000Z-abcdef'))
        write(os.path.join(directory, 'alpha.zip.part'), b'half a zip')
        write(os.path.join(directory, 'export.json'), json.dumps({
            'id': '20260314T080000Z-abcdef', 'kind': 'export', 'name': 'alpha', 'status': 'building',
            'created': datetime.now(timezone.utc).isoformat(), 'directory': directory, 'outputs': [],
            'description': 'run 41', 'runs': [41], 'total_bytes': 10, 'done_bytes': 4}))
        listed = self.client.get('/exports', headers=self.vera).get_json()['exports']
        self.assertEqual(listed[0]['status'], 'interrupted')
        self.assertIn('server was stopped', listed[0]['error'])
        self.assertFalse(listed[0]['active'])
        self.assertEqual(os.listdir(directory), ['export.json'])

    def test_exports_are_removed_after_their_time(self):
        state = self.export(contents=['metadata'])
        self.assertIsNotNone(state['expires'])
        path = os.path.join('exports', state['id'], 'export.json')
        self.assertEqual(len(self.client.get('/exports', headers=self.vera).get_json()['exports']), 1)
        # Kept for 14 days unless the experiment says otherwise; only its administrators do.
        self.assertEqual(self.client.put('/exports/settings', headers=self.oleg, json={'keep_days': 3}).status_code, 403)
        for bad in (0, -1, 1.5, '3', True, None, 99999):
            self.assertEqual(self.client.put('/exports/settings', headers=self.ana,
                                             json={'keep_days': bad}).status_code, 400, bad)
        with self.app.app_context():
            exports._jobs.clear()
        with open(path, encoding='utf-8') as f:
            stored = json.load(f)
        stored['finished'] = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
        write(path, json.dumps(stored))
        self.assertEqual(len(self.client.get('/exports', headers=self.vera).get_json()['exports']), 1)
        self.assertEqual(self.client.put('/exports/settings', headers=self.ana, json={'keep_days': 3}).status_code, 200)
        self.assertEqual(self.client.get('/exports', headers=self.vera).get_json()['exports'], [])
        self.assertFalse(os.path.exists(os.path.join('exports', state['id'])))
        self.assertIn('Set exports to be kept for 3 days', self.trail())

    def test_the_zip_is_downloaded_whole_or_in_ranges(self):
        state = self.export(contents=['metadata', 'monitoring'])
        path = os.path.join(state['directory'], state['outputs'][0]['name'])
        with open(path, 'rb') as f:
            content = f.read()
        response = self.client.get(f"/exports/{state['id']}/download", headers=self.vera)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data, content)
        self.assertIn(state['name'] + '.zip', response.headers['Content-Disposition'])
        response.close()
        # An interrupted download goes on where it stopped.
        response = self.client.get(f"/exports/{state['id']}/download", headers={**self.vera, 'Range': 'bytes=100-'})
        self.assertEqual(response.status_code, 206)
        self.assertEqual(response.data, content[100:])
        response.close()
        shown = self.client.get(f"/exports/{state['id']}", headers=self.vera).get_json()['export']
        self.assertTrue(shown['downloadable'] and shown['browser_download'])
        for address in ('/exports/nothing/download', '/exports/20260314T080000Z-abcdef',
                        '/exports/..%2F..%2Fconf/download'):
            self.assertEqual(self.client.get(address, headers=self.vera).status_code, 404, address)
        split = self.export(format='split', contents=['metadata'])
        self.assertEqual(self.client.get(f"/exports/{split['id']}/download", headers=self.vera).status_code, 400)
        part = split['outputs'][1]['name']
        response = self.client.get(f"/exports/{split['id']}/download?part={part}", headers=self.vera)
        self.assertEqual(response.status_code, 200)
        response.close()
        self.assertEqual(self.client.get(f"/exports/{split['id']}/download?part=../export.json",
                                         headers=self.vera).status_code, 404)


class LocationTests(ExportCase):
    def test_another_folder_is_one_the_installation_allows_and_an_administrator_chooses(self):
        allowed = os.path.join(self.tmp.name, 'archive disk')
        os.makedirs(allowed)
        with mock.patch.dict(os.environ, {exports.LOCATIONS_ENV: allowed}):
            self.assertEqual(self.client.get('/exports/options', headers=self.ana).get_json()['locations'], [allowed])
            # Nobody else is even told which folders there are.
            self.assertEqual(self.client.get('/exports/options', headers=self.oleg).get_json()['locations'], [])
            self.assertEqual(self.export(self.oleg, expect=403, location=allowed)['message'],
                             'Only an administrator of this experiment chooses another folder.')
            for path in ('/etc', '..', os.path.dirname(allowed), allowed + '/..', 7):
                refused = self.export(self.ana, expect=400, location=path)
                self.assertIn('not a folder this installation allows' if isinstance(path, str) else 'is the name',
                              refused['message'])
            state = self.export(self.ana, location=allowed, contents=['metadata'])
            self.assertEqual(state['status'], 'done', state)
            self.assertEqual(os.listdir(allowed), [state['name'] + '.zip'])
            self.assertIsNone(state['expires'])          # put there to stay
            self.assertEqual(self.check(state)['problems'], [])
            # Its record is in the experiment; an operator cannot remove what an administrator put elsewhere.
            self.assertEqual(self.client.delete(f"/exports/{state['id']}", headers=self.oleg).status_code, 403)
            self.assertEqual(self.client.delete(f"/exports/{state['id']}", headers=self.ana).status_code, 200)
            self.assertEqual(os.listdir(allowed), [])

    def test_the_installations_file_names_the_folders(self):
        from app.utils import instance
        allowed = os.path.join(self.tmp.name, 'nas')
        os.makedirs(allowed)
        path = os.path.join(instance.instance_dir(), exports.LOCATIONS_FILE)
        write(path, json.dumps({'locations': [{'name': 'Archive disk', 'path': allowed},
                                              {'name': 'Gone', 'path': os.path.join(self.tmp.name, 'missing')},
                                              'rubbish', {'path': 5}]}))
        self.addCleanup(os.unlink, path)
        self.assertEqual(self.client.get('/exports/options', headers=self.ana).get_json()['locations'], ['Archive disk'])
        state = self.export(self.ana, location='Archive disk', contents=['metadata'], format='directory')
        self.assertTrue(os.path.isdir(os.path.join(allowed, state['name'])))
        shown = self.client.get(f"/exports/{state['id']}", headers=self.vera).get_json()['export']
        self.assertFalse(shown['downloadable'])


class WithoutAnExportTests(ExportCase):
    def test_the_run_table_is_a_file_for_anyone_who_may_look(self):
        response = self.client.get('/exports/run-table', headers=self.vera)
        self.assertEqual(response.status_code, 200)
        self.assertIn('runs.csv', response.headers['Content-Disposition'])
        rows = list(csv.DictReader(io.StringIO(response.data.decode('utf-8-sig'))))
        self.assertEqual([r['run_number'] for r in rows], ['41', '42', '43'])
        self.assertEqual(rows[2]['terminal_voltage'], '380.5')
        self.assertNotIn('directory', rows[0])
        response = self.client.get('/exports/run-table?format=json&runs=41,43', headers=self.vera)
        table = response.get_json()
        self.assertEqual([r['run_number'] for r in table['runs']], [41, 43])
        self.assertEqual(table['experiment']['Title'], 'Alpha capture on 14N')
        response = self.client.get('/exports/run-table?run_type=background&format=json', headers=self.vera)
        self.assertEqual([r['run_number'] for r in response.get_json()['runs']], [42])
        for query in ('format=xml', 'runs=a', 'runs=5-1', 'from=never'):
            self.assertEqual(self.client.get(f'/exports/run-table?{query}', headers=self.vera).status_code, 400, query)
        self.assertEqual(self.client.get('/exports/run-table?runs=999', headers=self.vera).status_code, 404)

    def test_a_run_and_the_experiment_can_be_cited_without_a_deposit(self):
        cited = self.client.get('/exports/citation', headers=self.vera).get_json()
        self.assertTrue(cited['citation'].startswith(
            'Maria Rossi; Luca Bianchi. Alpha capture on 14N [Data set]. LUNA 400 kV. urn:uuid:'), cited)
        cited = self.client.get('/exports/citation?run=41', headers=self.vera).get_json()
        self.assertTrue(cited['citation'].startswith(
            'Maria Rossi; Luca Bianchi (2026). Run 41 of Alpha capture on 14N [Data set]. LUNA 400 kV. urn:uuid:'))
        self.assertEqual(cited['citation'].rsplit(' ', 1)[1], cited['identifier'])
        detail = self.client.get('/data/runs/41', headers=self.vera).get_json()
        self.assertEqual(detail['citation'], cited['citation'])
        self.assertEqual(detail['deposits'], [])
        # With a DOI recorded by hand, the DOI is what is cited.
        response = self.client.post('/experiment/add_run_metadata', headers=self.oleg,
                                    json={'run_number': 41, 'doi': '10.5281/zenodo.99'})
        self.assertEqual(response.status_code, 200, response.get_json())
        cited = self.client.get('/exports/citation?run=41', headers=self.vera).get_json()
        self.assertEqual(cited['citation'], 'Maria Rossi; Luca Bianchi (2026). Alpha capture on 14N [Data set]. '
                                            'https://doi.org/10.5281/zenodo.99')
        with open(os.path.join('data', 'run41', 'metadata.json'), encoding='utf-8') as f:
            record = json.load(f)
        self.assertEqual((record['Schema Version'], record['Citation']), (5, cited['citation']))
        with open(os.path.join('data', 'run41', 'ro-crate-metadata.json'), encoding='utf-8') as f:
            crate = {e['@id']: e for e in json.load(f)['@graph']}
        self.assertEqual(crate['./']['citation'], {'@id': 'https://doi.org/10.5281/zenodo.99'})
        self.assertEqual(crate['https://doi.org/10.5281/zenodo.99']['name'], cited['citation'])
        self.assertIn('https://doi.org/10.5281/zenodo.99', crate['./']['identifier'])
        self.assertEqual(self.client.get('/exports/citation?run=41,42', headers=self.vera).status_code, 400)


class WhoAndWhereTests(ExportCase):
    def test_a_token_that_may_act_exports_and_one_that_only_reads_does_not(self):
        made = self.client.post('/me/tokens', headers=self.oleg, json={'name': 'nightly copy', 'role': 'operator'})
        self.assertEqual(made.status_code, 201, made.get_json())
        token = {'Authorization': f"Bearer {made.get_json()['token']}"}
        state = self.export(token, contents=['metadata'])
        self.assertEqual(state['status'], 'done')
        response = self.client.get(f"/exports/{state['id']}/download", headers=token)
        self.assertEqual(response.status_code, 200)
        response.close()
        reading = self.client.post('/me/tokens', headers=self.oleg,
                                   json={'name': 'dashboard', 'role': 'operator', 'read_only': True})
        token = {'Authorization': f"Bearer {reading.get_json()['token']}"}
        self.assertEqual(self.client.post('/exports', headers=token, json={'selection': {'runs': [41]}}).status_code, 403)
        self.assertEqual(self.client.get('/exports/run-table', headers=token).status_code, 200)

    def test_exports_are_not_in_a_backup(self):
        state = self.export(contents=['metadata'])
        with self.app.app_context():
            made = backup.create('.', database=os.path.join(self.tmp.name, 'app.db'))
        with zipfile.ZipFile(os.path.join('backups', made['name'])) as archive:
            names = archive.namelist()
        self.assertFalse([n for n in names if n.startswith('exports') or state['id'] in n])
        self.assertIn('conf/export.json' if os.path.exists('conf/export.json') else 'conf/experiment.json', names)

    def test_every_route_says_what_it_did(self):
        for endpoint, extra, expected in (
                ('exports.create_export', {'what': '3 chosen runs (41 to 43)'}, 'Started the export of 3 chosen runs (41 to 43)'),
                ('exports.delete_export', {'what': 'all 3 runs'}, 'Removed the export of all 3 runs'),
                ('exports.cancel_export', {}, 'Stopped an export')):
            self.assertEqual(audit.sentence(endpoint, 200, {}, {}, extra), expected)
        self.assertEqual(audit.kind_of('exports.create_export'), 'export')


if __name__ == '__main__':
    unittest.main()
