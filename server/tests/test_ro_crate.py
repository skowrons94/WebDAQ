"""
A run directory is a research object other people's tools can read.

Next to metadata.json, every run directory gets ro-crate-metadata.json: the
same content as an RO-Crate 1.1 (JSON-LD in the vocabulary of schema.org).

* The document has the shape the specification asks for, and every entity it
  refers to is in it — checked here by hand, without a JSON-LD library.
* It describes the files that are there, each parameter with its unit, the
  boards and the software, the creators and the licence.
* A run of an experiment nobody described yet still gets a valid crate, which
  says that no licence was chosen rather than nothing.
* It is written whenever metadata.json is, and never stands in a run's way.
"""

import json
import os
import shutil
import tempfile
import unittest
from datetime import datetime
from unittest import mock
from urllib.parse import unquote

import tests  # noqa: F401  (scratch installation directory and run database)

from app.services import experiment_info, ro_crate                 # noqa: E402
from app.runs import files as run_data                 # noqa: E402
from app.services.run_metadata_snapshot import (                              # noqa: E402
    build_run_metadata_snapshot, sync_run_metadata_file)

ADA = {'name': 'Ada Lovelace', 'orcid': '0000-0002-1825-0097',
       'affiliation': 'Analytical Engine Laboratory', 'ror': '05a28rw58'}
BO = {'name': 'Bo Åkesson', 'affiliation': 'Analytical Engine Laboratory'}
RUN_ID = '3f0c8a4e-6f1d-4c58-9d6b-0e2a51c7b9aa'

FILES = {
    'run_42_0000.caendat': b'\x01\x02\x03',
    'V1730_0.json': b'{"register": 12}',
    'current.txt': b'0 1.0\n1 2.0\n',
    'stats.csv': b'time,rate\n0,123\n',
    'run_42.root': b'ROOT',
    'shift notes.log': b'complete\n',
}


# The example run's start and end as they are written: local time with the
# offset this computer had on that date (utils/times.py).
STARTED = datetime(2026, 7, 29, 10, 0, 0).astimezone().isoformat()
STOPPED = datetime(2026, 7, 29, 10, 1, 2, 345000).astimezone().isoformat()


class _ExampleRun:
    """A run record as the snapshot reads it, without a database."""
    run_number = 42
    identifier = RUN_ID
    doi = None
    start_time = datetime(2026, 7, 29, 10, 0, 0)
    end_time = datetime(2026, 7, 29, 10, 1, 2, 345000)
    terminal_voltage = 380.0
    probe_voltage = None
    run_type = 'longrun'
    target_name = 'TaN #3'
    accumulated_charge = 3.75
    user_id = 7
    username = 'shifter'
    notes = 'Beam was stable.'
    flag = 'good'
    sync_mode = 'daisy-chain'
    parameters = json.dumps({
        'terminal_voltage': {'value': 380.0, 'label': 'Terminal voltage', 'type': 'number', 'unit': 'kV',
                             'description': 'Accelerator terminal voltage during the run'},
        'gas_pressure': {'value': 0.35, 'label': 'Gas pressure', 'type': 'number', 'unit': 'mbar',
                         'description': 'Target chamber pressure',
                         'term': 'https://example.org/vocab/pressure'},
        'beam': {'value': 'alpha', 'label': 'Beam', 'type': 'choice'},
    })

    @staticmethod
    def get_software_versions():
        return {'webdaq': '2.4.0', 'caendaq': '1.2.0', 'python': '3.12.1', 'platform': 'Linux',
                'acquisition_mode': 'hardware', 'caendaq_has_caen': True}

    @staticmethod
    def get_board_info():
        return [{'board_id': '0', 'model_name': 'V1730S', 'model': 54, 'serial_number': 1234,
                 'roc_firmware': '04.25', 'amc_firmware': '139.137', 'configured_name': 'V1730',
                 'configured_dpp': 'DPP-PSD', 'link_type': 'USB', 'channels': 16},
                {'board_id': '1', 'model_name': 'V1725', 'serial_number': 77, 'roc_firmware': '04.25'}]


def problems(document):
    """
    What is wrong with a document as an RO-Crate 1.1; [] for nothing.

    The checks a JSON-LD library and the RO-Crate specification would make,
    as far as they can be made on the flattened form the crate is written in.
    """
    found = []
    if document.get('@context') != 'https://w3id.org/ro/crate/1.1/context':
        found.append('the context is not that of RO-Crate 1.1')
    graph = document.get('@graph')
    if not isinstance(graph, list):
        return found + ['@graph is not a list']
    by_id = {}
    for entity in graph:
        if not isinstance(entity, dict):
            found.append(f'not an entity: {entity!r}')
            continue
        entity_id, kind = entity.get('@id'), entity.get('@type')
        if not isinstance(entity_id, str) or not entity_id:
            found.append(f'an entity without an @id: {entity!r}')
            continue
        if not kind or not all(isinstance(k, str) and k for k in (kind if isinstance(kind, list) else [kind])):
            found.append(f'{entity_id} has no @type')
        if entity_id in by_id:
            found.append(f'{entity_id} is described twice')
        by_id[entity_id] = entity

    def references(value, where):
        """Every {"@id": …} anywhere in a value: flattened JSON-LD nests nothing else."""
        if isinstance(value, list):
            for item in value:
                references(item, where)
        elif isinstance(value, dict):
            if set(value) != {'@id'}:
                found.append(f'{where} nests an object instead of referring to an entity: {value!r}')
            elif value['@id'] not in by_id:
                found.append(f'{where} refers to {value["@id"]}, which is not described')
        elif value is None:
            found.append(f'{where} is null')

    for entity_id, entity in by_id.items():
        for key, value in entity.items():
            if key not in ('@id', '@type'):
                references(value, f'{entity_id}.{key}')

    descriptor = by_id.get('ro-crate-metadata.json')
    if not descriptor:
        return found + ['there is no metadata descriptor (ro-crate-metadata.json)']
    if descriptor.get('@type') != 'CreativeWork':
        found.append('the descriptor is not a CreativeWork')
    if descriptor.get('conformsTo') != {'@id': 'https://w3id.org/ro/crate/1.1'}:
        found.append('the descriptor does not say it conforms to RO-Crate 1.1')
    root = by_id.get((descriptor.get('about') or {}).get('@id'))
    if not root:
        return found + ['the descriptor is about nothing']
    if root['@id'] != './':
        found.append('the root is not "./"')
    if 'Dataset' not in (root['@type'] if isinstance(root['@type'], list) else [root['@type']]):
        found.append('the root is not a Dataset')
    # What the specification says a root MUST have.
    for key in ('name', 'description', 'datePublished', 'license'):
        if not root.get(key):
            found.append(f'the root has no {key}')
    try:
        datetime.fromisoformat(root.get('datePublished') or '')
    except ValueError:
        found.append('datePublished is not an ISO 8601 date')
    for part in root.get('hasPart', []):
        entity = by_id.get(part.get('@id'), {})
        if entity.get('@type') != 'File':
            found.append(f'{part} is part of the dataset and is not a File')
    json.loads(json.dumps(document))                 # and it is plain JSON throughout
    return found


class InARunDirectory(unittest.TestCase):
    """A scratch working directory with data/run42 and the files a run leaves."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._tmp = tempfile.mkdtemp(prefix='ro-crate-')
        os.chdir(self._tmp)
        self.directory = os.path.join('data', 'run42')
        os.makedirs(self.directory)
        for name, contents in FILES.items():
            with open(os.path.join(self.directory, name), 'wb') as output:
                output.write(contents)

    def tearDown(self):
        os.chdir(self._cwd)
        shutil.rmtree(self._tmp)

    def describe(self):
        experiment_info.save({
            'title': 'Alpha capture on 14N', 'description': 'Cross section below 400 keV.',
            'keywords': ['nuclear astrophysics', 'CNO cycle'], 'creators': [ADA, BO],
            'license': 'CC-BY-4.0', 'funding': ['ERC StG 852016'], 'doi': '10.5281/zenodo.42',
            'facility': 'Bellotti Ion Beam Facility'})

    def crate(self, run=_ExampleRun):
        self.assertTrue(sync_run_metadata_file(run()))
        with open(os.path.join(self.directory, 'ro-crate-metadata.json'), encoding='utf-8') as source:
            document = json.load(source)
        return document, {entity['@id']: entity for entity in document['@graph']}


class CrateTests(InARunDirectory):
    def test_the_crate_is_well_formed(self):
        self.describe()
        document, _ = self.crate()
        self.assertEqual(problems(document), [])

    def test_the_check_itself_finds_what_is_wrong(self):
        # Otherwise "no problems" would say nothing.
        self.describe()
        document, entities = self.crate()
        broken = json.loads(json.dumps(document))
        broken['@graph'] = [e for e in broken['@graph'] if e['@id'] != 'https://orcid.org/0000-0002-1825-0097']
        self.assertTrue(any('0000-0002-1825-0097, which is not described' in p for p in problems(broken)))
        broken = json.loads(json.dumps(document))
        broken['@graph'] = [e for e in broken['@graph'] if e['@id'] != 'ro-crate-metadata.json']
        self.assertIn('there is no metadata descriptor (ro-crate-metadata.json)', problems(broken))
        broken = json.loads(json.dumps(document))
        next(e for e in broken['@graph'] if e['@id'] == './').pop('license')
        self.assertIn('the root has no license', problems(broken))
        broken = json.loads(json.dumps(document))
        broken['@graph'].append(dict(entities['./']))
        self.assertIn('./ is described twice', problems(broken))
        self.assertIn('the context is not that of RO-Crate 1.1', problems({'@graph': []}))

    def test_the_root_is_the_run(self):
        self.describe()
        _, entities = self.crate()
        root = entities['./']
        self.assertEqual(root['identifier'], f'urn:uuid:{RUN_ID}')
        self.assertEqual(root['name'], 'Run 42 — TaN #3')
        self.assertIn('Alpha capture on 14N', root['description'])
        self.assertIn('Beam was stable.', root['description'])
        # The run's times with their offset from UTC, as metadata.json has them.
        self.assertEqual(root['dateCreated'], STARTED)
        self.assertEqual(root['datePublished'], STOPPED)
        self.assertEqual(root['temporalCoverage'], f'{STARTED}/{STOPPED}')
        self.assertRegex(STARTED, r'^2026-07-29T10:00:00[+-]\d\d:\d\d$')
        self.assertEqual(root['keywords'], 'nuclear astrophysics, CNO cycle')

    def test_the_run_is_part_of_its_experiment(self):
        self.describe()
        _, entities = self.crate()
        urn = experiment_info.urn(experiment_info.load()['identifier'])
        self.assertEqual(entities['./']['isPartOf'], {'@id': urn})
        collection = entities[urn]
        self.assertEqual((collection['@type'], collection['name']), ('Collection', 'Alpha capture on 14N'))
        self.assertEqual(collection['identifier'], [urn, 'https://doi.org/10.5281/zenodo.42'])
        self.assertEqual(collection['hasPart'], [{'@id': './'}])
        self.assertEqual(entities[collection['sourceOrganization']['@id']]['name'], 'Bellotti Ion Beam Facility')

    def test_creators_are_people_with_their_orcid_and_affiliation(self):
        self.describe()
        _, entities = self.crate()
        creators = [entities[c['@id']] for c in entities['./']['creator']]
        self.assertEqual([(c['@type'], c['name']) for c in creators],
                         [('Person', 'Ada Lovelace'), ('Person', 'Bo Åkesson')])
        self.assertEqual(creators[0]['@id'], 'https://orcid.org/0000-0002-1825-0097')
        self.assertTrue(creators[1]['@id'].startswith('#'))              # nothing to identify Bo by
        affiliation = entities[creators[0]['affiliation']['@id']]
        self.assertEqual(affiliation, {'@id': 'https://ror.org/05a28rw58', '@type': 'Organization',
                                       'name': 'Analytical Engine Laboratory'})
        # The same people, not copies of them, are the creators of the experiment.
        urn = experiment_info.urn(experiment_info.load()['identifier'])
        self.assertEqual(entities[urn]['creator'], entities['./']['creator'])
        self.assertEqual(sum(1 for e in entities.values() if e['@type'] == 'Person' and e['name'] == 'Bo Åkesson'), 1)

    def test_the_licence_and_the_funding_are_stated(self):
        self.describe()
        _, entities = self.crate()
        licence = entities[entities['./']['license']['@id']]
        self.assertEqual(licence, {'@id': 'https://creativecommons.org/licenses/by/4.0/',
                                   '@type': 'CreativeWork', 'identifier': 'CC-BY-4.0',
                                   'name': 'Creative Commons Attribution 4.0 International'})
        grants = [e for e in entities.values() if e['@type'] == 'Grant']
        self.assertEqual([g['name'] for g in grants], ['ERC StG 852016'])
        self.assertIn({'@id': './'}, grants[0]['fundedItem'])

    def test_a_licence_given_as_an_address_or_a_sentence_is_stated_as_given(self):
        experiment_info.save({'license': 'https://opendatacommons.org/licenses/odbl/1-0/'})
        document, entities = self.crate()
        self.assertEqual(entities['./']['license'], {'@id': 'https://opendatacommons.org/licenses/odbl/1-0/'})
        self.assertEqual(problems(document), [])
        experiment_info.save({'license': 'Embargoed until 2028'})
        document, entities = self.crate()
        self.assertEqual(entities['./']['license'], 'Embargoed until 2028')
        self.assertEqual(problems(document), [])

    def test_the_files_that_are_there_are_described(self):
        self.describe()
        _, entities = self.crate()
        parts = [entities[p['@id']] for p in entities['./']['hasPart']]
        # By name: the address of a file with a space in it is written as a link writes it.
        self.assertEqual(sorted(p['name'] for p in parts), sorted(list(FILES) + ['metadata.json']))
        self.assertEqual({unquote(p['@id']) for p in parts}, {p['name'] for p in parts})
        by_name = {p['name']: p for p in parts}
        for name, contents in FILES.items():
            self.assertEqual(by_name[name]['contentSize'], str(len(contents)), name)
            self.assertTrue(os.path.isfile(os.path.join(self.directory, unquote(by_name[name]['@id']))))
        self.assertEqual(by_name['metadata.json']['contentSize'],
                         str(os.path.getsize(os.path.join(self.directory, 'metadata.json'))))
        self.assertEqual({n: p['encodingFormat'] for n, p in by_name.items()}, {
            'run_42_0000.caendat': 'application/octet-stream', 'V1730_0.json': 'application/json',
            'current.txt': 'text/plain', 'stats.csv': 'text/csv', 'run_42.root': 'application/x-root',
            'shift notes.log': 'text/plain', 'metadata.json': 'application/json'})
        self.assertIn('Raw', by_name['run_42_0000.caendat']['description'])
        self.assertIn('registers', by_name['V1730_0.json']['description'])
        self.assertIn('current', by_name['current.txt']['description'])
        self.assertNotEqual(by_name['stats.csv']['description'], by_name['run_42.root']['description'])
        # The crate does not list itself as data, and neither file is taken
        # for a board's registers.
        self.assertNotIn('ro-crate-metadata.json', by_name)
        with open(os.path.join(self.directory, 'metadata.json'), encoding='utf-8') as source:
            metadata = json.load(source)
        self.assertEqual(metadata['Files']['Board Configuration'], ['V1730_0.json'])
        self.assertEqual(metadata['Files']['RO-Crate'], 'ro-crate-metadata.json')
        self.assertEqual([e['name'] for e in run_data.list_files(42)['board_config']], ['V1730_0.json'])

    def test_a_settings_file_is_not_described_as_a_boards_registers(self):
        for name in ('coincidences.json', 'roi.json', 'register_history.jsonl', 'V1730_0.cal'):
            with open(os.path.join(self.directory, name), 'w', encoding='utf-8') as output:
                output.write('{}')
        _, entities = self.crate()
        self.assertIn('coincidence', entities['coincidences.json']['description'])
        self.assertIn('regions of interest', entities['roi.json']['description'])
        self.assertIn('register', entities['register_history.jsonl']['description'])
        self.assertIn('calibration', entities['V1730_0.cal']['description'])
        self.assertIn('registers', entities['V1730_0.json']['description'])

    def test_a_file_added_later_is_in_the_next_crate(self):
        _, entities = self.crate()
        self.assertNotIn('spectrum.png', entities)
        with open(os.path.join(self.directory, 'spectrum.png'), 'wb') as output:
            output.write(b'\x89PNG')
        os.remove(os.path.join(self.directory, 'run_42.root'))
        _, entities = self.crate()
        self.assertEqual(entities['spectrum.png']['encodingFormat'], 'image/png')
        self.assertNotIn('run_42.root', entities)

    def test_every_parameter_is_a_property_value_with_its_unit(self):
        self.describe()
        _, entities = self.crate()
        measured = {entities[v['@id']].get('alternateName', entities[v['@id']]['name']): entities[v['@id']]
                    for v in entities['./']['variableMeasured']}
        for entity in measured.values():
            self.assertEqual(entity['@type'], 'PropertyValue')
        self.assertEqual(measured['gas_pressure'], {
            '@id': '#parameter-gas-pressure', '@type': 'PropertyValue', 'name': 'Gas pressure',
            'alternateName': 'gas_pressure', 'value': 0.35, 'unitText': 'mbar',
            'propertyID': 'https://example.org/vocab/pressure', 'description': 'Target chamber pressure'})
        self.assertEqual((measured['terminal_voltage']['value'], measured['terminal_voltage']['unitText']),
                         (380.0, 'kV'))
        # A parameter without a unit or a term claims neither.
        self.assertEqual(measured['beam']['value'], 'alpha')
        self.assertNotIn('unitText', measured['beam'])
        self.assertNotIn('propertyID', measured['beam'])
        # What every run has besides the experiment's list.
        self.assertEqual((measured['Accumulated charge']['value'], measured['Accumulated charge']['unitText']),
                         (3.75, 'uC'))
        self.assertEqual((measured['Duration']['value'], measured['Duration']['unitText']), (62.345, 's'))
        # Every parameter of metadata.json is there, none more.
        with open(os.path.join(self.directory, 'metadata.json'), encoding='utf-8') as source:
            keys = {p['Key'] for p in json.load(source)['Parameters']}
        self.assertEqual(set(measured) - {'Accumulated charge', 'Duration'}, keys)

    def test_the_boards_and_the_software_are_what_the_run_was_taken_with(self):
        self.describe()
        _, entities = self.crate()
        self.assertEqual(entities['./']['mentions'], [{'@id': '#acquisition'}])
        action = entities['#acquisition']
        self.assertEqual((action['@type'], action['result']), ('CreateAction', {'@id': './'}))
        self.assertEqual((action['startTime'], action['endTime']),
                         (STARTED, STOPPED))
        self.assertEqual(entities[action['agent']['@id']]['name'], 'shifter')
        instruments = [entities[i['@id']] for i in action['instrument']]
        boards = [i for i in instruments if i['@type'] == 'IndividualProduct']
        self.assertEqual([(b['model'], b['serialNumber']) for b in boards], [('V1730S', '1234'), ('V1725', '77')])
        firmware = {entities[p['@id']]['name']: entities[p['@id']]['value'] for p in boards[0]['additionalProperty']}
        self.assertEqual((firmware['ROC firmware'], firmware['AMC firmware']), ('04.25', '139.137'))
        software = {i['name']: i['softwareVersion'] for i in instruments if i['@type'] == 'SoftwareApplication'}
        self.assertEqual(software, {'WebDAQ': '2.4.0', 'CaenDAQ': '1.2.0', 'Python': '3.12.1'})

    def test_a_deposited_run_states_its_doi(self):
        class Deposited(_ExampleRun):
            doi = '10.5281/zenodo.4242'
        document, entities = self.crate(Deposited)
        self.assertEqual(entities['./']['identifier'], [f'urn:uuid:{RUN_ID}', 'https://doi.org/10.5281/zenodo.4242'])
        self.assertEqual(problems(document), [])

    def test_a_run_of_an_experiment_nobody_described_still_has_a_valid_crate(self):
        document, entities = self.crate()
        self.assertEqual(problems(document), [])
        root = entities['./']
        self.assertEqual(root['identifier'], f'urn:uuid:{RUN_ID}')
        # No licence was chosen, and the crate says so in words instead of
        # passing the data off as free to use.
        self.assertEqual(root['license'], ro_crate.NO_LICENSE)
        self.assertNotIn('creator', root)
        self.assertNotIn('keywords', root)
        # It still belongs to an experiment, which has its identifier already.
        self.assertRegex(root['isPartOf']['@id'], r'^urn:uuid:[0-9a-f-]{36}$')
        self.assertEqual(root['isPartOf']['@id'], experiment_info.urn(experiment_info.load()['identifier']))

    def test_a_run_that_recorded_next_to_nothing_still_has_a_valid_crate(self):
        class Bare:
            run_number = 42
            start_time = end_time = None
            terminal_voltage = probe_voltage = run_type = target_name = accumulated_charge = None
            user_id = notes = flag = sync_mode = None

            @staticmethod
            def get_software_versions():
                return {}

            @staticmethod
            def get_board_info():
                return []

        for name in FILES:
            os.remove(os.path.join(self.directory, name))
        document, entities = self.crate(Bare)
        self.assertEqual(problems(document), [])
        self.assertEqual(entities['./']['name'], 'Run 42')
        self.assertEqual([p['@id'] for p in entities['./']['hasPart']], ['metadata.json'])
        self.assertNotIn('#acquisition', entities)
        self.assertNotIn('identifier', entities['./'])

    def test_a_simulated_run_says_that_it_is_one(self):
        snapshot = build_run_metadata_snapshot(_ExampleRun(), self.directory)
        snapshot['Acquisition']['Software']['acquisition_mode'] = 'mock'
        entities = {e['@id']: e for e in ro_crate.build(snapshot)['@graph']}
        self.assertIn('simulation', entities['#software-webdaq']['description'])

    def test_the_crate_can_be_rebuilt_from_metadata_json_alone(self):
        self.describe()
        document, _ = self.crate()
        with open(os.path.join(self.directory, 'metadata.json'), encoding='utf-8') as source:
            metadata = json.load(source)
        self.assertEqual(ro_crate.build(metadata, self.directory), document)


class WritingTests(InARunDirectory):
    def test_the_crate_is_rewritten_whole_and_leaves_nothing_behind(self):
        self.crate()

        class Renamed(_ExampleRun):
            target_name = 'Another name'
        _, entities = self.crate(Renamed)
        self.assertEqual(entities['./']['name'], 'Run 42 — Another name')
        self.assertEqual([n for n in os.listdir(self.directory) if n.startswith('.')], [])

    def test_a_crate_that_cannot_be_written_does_not_cost_the_run_its_record(self):
        with mock.patch.object(ro_crate, 'build', side_effect=RuntimeError('no')), \
                self.assertLogs('app.services.ro_crate', level='ERROR'):
            self.assertTrue(sync_run_metadata_file(_ExampleRun()))
        self.assertTrue(os.path.isfile(os.path.join(self.directory, 'metadata.json')))
        self.assertFalse(os.path.exists(os.path.join(self.directory, 'ro-crate-metadata.json')))
        self.assertEqual([n for n in os.listdir(self.directory) if n.startswith('.')], [])

    def test_a_description_that_cannot_be_read_does_not_cost_the_run_its_record(self):
        os.makedirs('conf')
        with open(os.path.join('conf', 'experiment.json'), 'w', encoding='utf-8') as output:
            output.write('{not json')
        with self.assertLogs('app.services.experiment_info', level='ERROR'):
            document, entities = self.crate()
        self.assertEqual(problems(document), [])
        self.assertEqual(entities['./']['identifier'], f'urn:uuid:{RUN_ID}')

    def test_there_is_no_crate_without_a_run_directory(self):
        class Elsewhere(_ExampleRun):
            run_number = 43
        with self.assertLogs('app.services.run_metadata_snapshot', level='WARNING'):
            self.assertFalse(sync_run_metadata_file(Elsewhere()))
        self.assertFalse(os.path.exists(os.path.join('data', 'run43')))


if __name__ == '__main__':
    unittest.main()
