"""
The run directory described the way repositories and other people's tools read.

metadata.json says everything about a run, in WebDAQ's own words. A repository,
a data catalogue or a colleague's script does not know those words. So the same
content is written a second time as an RO-Crate (https://w3id.org/ro/crate/1.1):
`ro-crate-metadata.json`, a JSON-LD file in the vocabulary of schema.org, which
is what Zenodo, WorkflowHub, Dataverse and the usual research-data tools
understand. A run directory with this file in it is a research object that can
be deposited as it is.

What it states:

    the run          the root dataset "./": identifier, name, description,
                     dates, creators, licence, the experiment it is part of,
                     and what funded it (Grant entities)
    the files        every file in the directory, with its size, format and
                     what it is
    the parameters   each as a schema.org PropertyValue: name, value, unit,
                     and the vocabulary term where one was given
    how it was made  one CreateAction: who started the run, with which boards
                     (model, serial number, firmware) and which software
    what was said    the logbook entries about the run, each a schema.org
                     Comment: when, by whom, of which type, its text

The document is built from the metadata.json snapshot alone (build), so the two
files cannot disagree, and a crate can be rebuilt from an old metadata.json.
Nothing here needs the network or a JSON-LD library.
"""

import json
import logging
import os
import re
import tempfile
from typing import Any, Dict, List, Optional
from urllib.parse import quote

from . import experiment_info
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

CRATE_FILENAME = 'ro-crate-metadata.json'
CONTEXT = 'https://w3id.org/ro/crate/1.1/context'
SPECIFICATION = 'https://w3id.org/ro/crate/1.1'

# Said in the place of a licence when none was chosen. A crate must state one,
# and the honest statement is that there is none: without a licence nobody but
# the creators may reuse the data.
NO_LICENSE = ('No licence has been chosen for these data: they may not be reused without '
              'asking their creators.')

ROLE_DESCRIPTIONS = {
    'raw-data': 'Raw list-mode data as written by the acquisition',
    'root': 'The run converted to a ROOT file',
    'beam-current': 'Beam current logged during the run (time in s, current per channel)',
    'statistics': 'Monitored quantities sampled during the run',
    'board-configuration': 'The registers a digitizer board ran with',
    'metadata': 'The run record in WebDAQ\'s own format: parameters, notes, boards, software, files',
    'other': 'Other file of the run',
}

# Files known by their name. The roles above go by extension, which makes every
# .json a board's registers; these say what the file really is (doc/run-data.md).
_NAMED = {
    'coincidences.json': 'The coincidence gates and per-channel time offsets the online spectra used',
    'histograms.json': 'The histogram ranges, rebinning and regions of interest in force',
    'roi.json': 'The regions of interest defined when the run stopped, with their counts',
    'roi_history.csv': 'The counts in each region of interest during the run, against time and beam charge',
    'calib_history.jsonl': 'Each energy calibration changed during the run, one per line',
    'register_history.jsonl': 'Each register written to a board during the run, one per line',
    'coincidences_history.jsonl': 'The coincidence gates and time offsets each time they were changed',
    'settings_history.jsonl': 'The settings of an SIS3316 each time they were changed during the run',
}


def _file_description(name: str, role: Optional[str]) -> str:
    if name in _NAMED:
        return _NAMED[name]
    if name.endswith('.cal'):
        return 'Energy calibration of a board: offset and slope per channel'
    if name.endswith('.wdqc'):
        from . import coincidence_file
        return coincidence_file.DESCRIPTION
    if name == 'coincidences_summary.json':
        return 'What the coincidence file holds: events, hits, and the hits that could not reach the gates'
    if name.endswith('.wdlm'):
        # Said in full: with this sentence the file can be read without WebDAQ.
        from ..boards.drivers import listmode
        return listmode.DESCRIPTION
    if name.startswith('stats.csv.part'):
        return 'Earlier rows of the monitored quantities, from before the statistics were restarted'
    return ROLE_DESCRIPTIONS.get(role, ROLE_DESCRIPTIONS['other'])


# By extension, and not from the system's table of types: that table differs
# from one machine to the next, and the same run must be described the same.
_FORMATS = {
    '.json': 'application/json', '.csv': 'text/csv', '.txt': 'text/plain', '.log': 'text/plain',
    '.root': 'application/x-root', '.h5': 'application/x-hdf5', '.png': 'image/png',
    '.pdf': 'application/pdf', '.caendat': 'application/octet-stream',
    '.jsonl': 'application/jsonl', '.cal': 'text/plain',
    '.wdlm': 'application/x-webdaq-listmode',
    '.wdqc': 'application/x-webdaq-coincidences',
}

# What a board's snapshot calls its firmware and the like, and how it is said.
_BOARD_PROPERTIES = (
    ('roc_firmware', 'ROC firmware'), ('amc_firmware', 'AMC firmware'), ('firmware', 'Firmware'),
    ('license', 'DPP licence'), ('configured_dpp', 'DPP firmware type'), ('link_type', 'Link'),
    ('channels', 'Channels'), ('adc_bits', 'ADC bits'),
    # Which driver read the board (boards/drivers), and its version.
    ('driver_label', 'WebDAQ driver'), ('driver', 'WebDAQ driver key'), ('driver_version', 'WebDAQ driver version'),
)

_SOFTWARE_NAMES = {'webdaq': 'WebDAQ', 'caendaq': 'CaenDAQ', 'sis3316daq': 'SIS3316DAQ', 'python': 'Python'}


def _slug(text: Any) -> str:
    return re.sub(r'[^a-z0-9]+', '-', str(text).lower()).strip('-') or 'x'


def _reference(entity_id: str) -> Dict[str, str]:
    return {'@id': entity_id}


class _Graph:
    """The entities of the crate, each once, in the order they were first described."""

    def __init__(self):
        self._entities: Dict[str, Dict[str, Any]] = {}

    def add(self, entity: Dict[str, Any]) -> Dict[str, str]:
        """Add an entity, or complete the one already there; returns the reference to it."""
        known = self._entities.setdefault(entity['@id'], {})
        for key, value in entity.items():
            if value is None or value == '' or value == []:
                continue
            known.setdefault(key, value)
        return _reference(entity['@id'])

    def local_id(self, prefix: str, text: Any) -> str:
        """An id inside this crate for something that has no identifier of its own."""
        base = f'#{prefix}-{_slug(text)}'
        candidate, n = base, 1
        while candidate in self._entities:
            n += 1
            candidate = f'{base}-{n}'
        return candidate

    def entities(self) -> List[Dict[str, Any]]:
        return list(self._entities.values())


def _organization(graph: _Graph, name: str, ror: Optional[str] = None) -> Dict[str, str]:
    if ror:
        return graph.add({'@id': f'https://ror.org/{ror}', '@type': 'Organization', 'name': name})
    # The same institution named by two people is one institution.
    return graph.add({'@id': f'#organization-{_slug(name)}', '@type': 'Organization', 'name': name})


def _creators(graph: _Graph, creators: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    references = []
    for creator in creators or []:
        if not isinstance(creator, dict) or not creator.get('name'):
            continue
        orcid = creator.get('orcid')
        person: Dict[str, Any] = {
            '@id': f'https://orcid.org/{orcid}' if orcid else graph.local_id('person', creator['name']),
            '@type': 'Person', 'name': creator['name'],
        }
        if creator.get('affiliation'):
            person['affiliation'] = _organization(graph, creator['affiliation'], creator.get('ror'))
        references.append(graph.add(person))
    return references


def _license(graph: _Graph, value: Optional[str]):
    details = experiment_info.license_details(value or '')
    if details:
        entity = {'@id': details['url'], '@type': 'CreativeWork', 'name': details['name']}
        if details['id']:
            entity['identifier'] = details['id']
        return graph.add(entity)
    return value or NO_LICENSE


def _funding(graph: _Graph, lines: List[str], funded: List[Dict[str, str]]) -> None:
    # Free text, so a Grant that is named and nothing more: which funder and
    # which number is what the line itself says. The grant points at what it
    # paid for (fundedItem); the property the other way round is not part of
    # the vocabulary RO-Crate 1.1 is written in.
    for n, line in enumerate(lines or [], start=1):
        if line:
            graph.add({'@id': f'#funding-{n}', '@type': 'Grant', 'name': line, 'fundedItem': funded})


def _doi_address(doi: Optional[str]) -> Optional[str]:
    return f'https://doi.org/{doi}' if doi else None


def _identifiers(*values: Optional[str]):
    given = [v for v in values if v]
    return given[0] if len(given) == 1 else (given or None)


def _encoding_format(name: str) -> str:
    return _FORMATS.get(os.path.splitext(name)[1].lower(), 'application/octet-stream')


def _files(graph: _Graph, snapshot: Dict[str, Any], directory: Optional[str]) -> List[Dict[str, str]]:
    files = snapshot.get('Files') or {}
    manifest = list(files.get('Manifest') or [])
    metadata_name = files.get('Metadata')
    if metadata_name:
        # metadata.json cannot state its own size; it is on disk by now.
        size = None
        if directory:
            try:
                size = os.path.getsize(os.path.join(directory, metadata_name))
            except OSError:
                pass
        manifest.append({'Name': metadata_name, 'Role': 'metadata', 'Bytes': size})
    references = []
    for item in sorted(manifest, key=lambda entry: entry.get('Name', '')):
        name = item.get('Name')
        if not name or name == CRATE_FILENAME:
            continue
        entity: Dict[str, Any] = {
            # A relative address: spaces and the like are written the way a link writes them.
            '@id': quote(name), '@type': 'File', 'name': name,
            'encodingFormat': _encoding_format(name),
            'description': _file_description(name, item.get('Role')),
        }
        if isinstance(item.get('Bytes'), int):
            entity['contentSize'] = str(item['Bytes'])      # in bytes, as text: what schema.org expects
        references.append(graph.add(entity))
    return references


def _property(entity_id: str, name: str, value: Any, unit: Optional[str] = None,
              description: Optional[str] = None, term: Optional[str] = None,
              key: Optional[str] = None) -> Dict[str, Any]:
    entity: Dict[str, Any] = {'@id': entity_id, '@type': 'PropertyValue', 'name': name, 'value': value}
    if key and key != name:
        entity['alternateName'] = key           # what files and programs call it
    if unit:
        entity['unitText'] = unit
    if term:
        entity['propertyID'] = term
    if description:
        entity['description'] = description
    return entity


def _parameters(graph: _Graph, snapshot: Dict[str, Any]) -> List[Dict[str, str]]:
    references = []
    for parameter in snapshot.get('Parameters') or []:
        key = parameter.get('Key')
        if not key or parameter.get('Value') is None:
            continue
        references.append(graph.add(_property(
            f'#parameter-{_slug(key)}', parameter.get('Label') or key, parameter['Value'],
            unit=parameter.get('Unit'), description=parameter.get('Description'),
            term=parameter.get('Term'), key=key)))
    # The quantities every run has, which are not in the experiment's list.
    fixed = (('accumulated-charge', 'Accumulated charge', snapshot.get('Accumulated Charge'), 'uC',
              'Beam charge collected on target during the run'),
             ('duration', 'Duration', snapshot.get('Duration (s)'), 's', 'From start to stop'))
    for slug, name, value, unit, description in fixed:
        if value is not None:
            references.append(graph.add(_property(f'#{slug}', name, value, unit=unit, description=description)))
    return references


def _boards(graph: _Graph, boards: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    references = []
    for n, board in enumerate(boards or []):
        if not isinstance(board, dict):
            continue
        model = board.get('model_name') or board.get('model') or board.get('configured_name')
        name = board.get('configured_name') or model or f'Board {n}'
        entity: Dict[str, Any] = {
            '@id': graph.local_id('board', board.get('board_id', board.get('id', n))),
            '@type': 'IndividualProduct',
            'name': f'Digitizer {name}',
            'model': str(model) if model is not None else None,
            'serialNumber': str(board['serial_number']) if board.get('serial_number') is not None else None,
            'manufacturer': board.get('vendor'),
        }
        formats = [f for f in (board.get('data_formats') or []) if isinstance(f, dict)]
        if formats:
            # What this board's driver wrote into the run directory, in words.
            entity['description'] = ' '.join(
                f"Writes {f.get('pattern')}: {f.get('description')}" for f in formats)[:2000]
        properties = []
        for source, label in _BOARD_PROPERTIES:
            if board.get(source) not in (None, ''):
                properties.append(graph.add(_property(
                    f"{entity['@id']}-{_slug(source)}", label, board[source])))
        entity['additionalProperty'] = properties
        references.append(graph.add(entity))
    return references


def _software(graph: _Graph, versions: Dict[str, Any]) -> List[Dict[str, str]]:
    references = []
    for key, name in _SOFTWARE_NAMES.items():
        version = (versions or {}).get(key) or (versions or {}).get(name)
        if not version:
            continue
        entity = {'@id': f'#software-{key}', '@type': 'SoftwareApplication', 'name': name,
                  'softwareVersion': str(version), 'version': str(version)}
        if key == 'webdaq':
            entity['description'] = 'The data acquisition that took this run'
            if (versions or {}).get('acquisition_mode') == 'mock':
                # Said where a reader of the crate will see it: these are not measured data.
                entity['description'] += ' — in simulation mode: no hardware was read'
        references.append(graph.add(entity))
    return references


def _experiment(graph: _Graph, experiment: Dict[str, Any], creators, license) -> Dict[str, str]:
    entity: Dict[str, Any] = {
        '@id': experiment.get('Identifier') or '#experiment',
        # A collection the run is part of — not a second dataset inside this directory.
        '@type': 'Collection',
        'name': experiment.get('Title') or 'Experiment without a title',
        'description': experiment.get('Description'),
        'identifier': _identifiers(experiment.get('Identifier'), _doi_address(experiment.get('DOI'))),
        'keywords': ', '.join(experiment.get('Keywords') or []),
        'creator': creators,
        'license': license,
        'hasPart': [_reference('./')],
    }
    if experiment.get('Facility'):
        entity['sourceOrganization'] = _organization(graph, experiment['Facility'])
    return graph.add(entity)


def _description(snapshot: Dict[str, Any], experiment: Dict[str, Any]) -> str:
    sentence = f"Run {snapshot.get('Run Number')}"
    if experiment.get('Title'):
        sentence += f" of the experiment \"{experiment['Title']}\""
    details = []
    if snapshot.get('Run Type'):
        details.append(f"type: {snapshot['Run Type']}")
    if snapshot.get('Target Name'):
        details.append(f"name: {snapshot['Target Name']}")
    if snapshot.get('Flag') and snapshot['Flag'] != 'unknown':
        details.append(f"quality flag: {snapshot['Flag']}")
    text = sentence + (f" ({', '.join(details)})" if details else '') + ', taken with WebDAQ.'
    if snapshot.get('Simulated'):
        # First thing a reader of the crate sees about the data.
        text = 'SIMULATED DATA: no hardware was read; these are not measured data. ' + text
    if snapshot.get('Notes'):
        text += f"\n\n{snapshot['Notes']}"
    return text


def _logbook_entries(graph: _Graph, entries: List[Dict[str, Any]]) -> List[Dict[str, str]]:
    """The logbook entries that refer to the run (services/logbook.py), as Comments."""
    references = []
    known = {entry.get('Identifier') for entry in entries if isinstance(entry, dict)}
    for entry in entries:
        if not isinstance(entry, dict) or not entry.get('Identifier'):
            continue
        comment: Dict[str, Any] = {
            '@id': entry['Identifier'], '@type': 'Comment',
            'name': entry.get('Subject') or entry.get('Type') or 'Logbook entry',
            'text': entry.get('Text') or None,
            'dateCreated': entry.get('Time'),
            'dateModified': entry.get('Edited'),
            'additionalType': entry.get('Type') or None,
            'keywords': ', '.join(entry.get('Tags') or []) or None,
            'about': _reference('./'),
        }
        if entry.get('Author'):
            comment['author'] = graph.add({
                '@id': f"#author-{_slug(entry['Author'])}", '@type': 'Person', 'name': entry['Author']})
        # Only where the entry answered is itself about this run: a reference
        # must lead to something the crate describes.
        if entry.get('In Reply To') in known:
            comment['parentItem'] = _reference(entry['In Reply To'])
        references.append(graph.add(comment))
    return references


def build(snapshot: Dict[str, Any], directory: Optional[str] = None) -> Dict[str, Any]:
    """
    The RO-Crate document of one run, from its metadata.json content.

    directory: where the run is, to state the size of metadata.json itself.
    """
    graph = _Graph()
    experiment = snapshot.get('Experiment') or {}
    acquisition = snapshot.get('Acquisition') or {}
    start, stop = snapshot.get('Start Time'), snapshot.get('Stop Time')

    graph.add({'@id': CRATE_FILENAME, '@type': 'CreativeWork',
               'conformsTo': _reference(SPECIFICATION), 'about': _reference('./')})
    # The root comes second by convention; its place is taken now and it is
    # completed below, once what it refers to exists.
    graph.add({'@id': './', '@type': 'Dataset'})
    graph.add({'@id': SPECIFICATION, '@type': 'CreativeWork',
               'name': 'RO-Crate Metadata Specification 1.1', 'version': '1.1'})

    name = f"Run {snapshot.get('Run Number')}"
    if snapshot.get('Target Name'):
        name += f" — {snapshot['Target Name']}"
    # The run has the creators and the licence of its experiment: described
    # once, referred to from both.
    creators = _creators(graph, experiment.get('Creators') or [])
    license = _license(graph, experiment.get('License'))
    part_of = _experiment(graph, experiment, creators, license)
    root: Dict[str, Any] = {
        '@id': './',
        'identifier': _identifiers(snapshot.get('Identifier'), _doi_address(snapshot.get('DOI'))),
        'name': name,
        'description': _description(snapshot, experiment),
        'dateCreated': start,
        # A crate states when it was published. Nothing is published here: the
        # nearest true date is when the data were complete.
        'datePublished': stop or start or snapshot.get('Updated At'),
        'temporalCoverage': f"{start}/{stop or '..'}" if start else None,
        'creator': creators,
        'license': license,
        'keywords': ', '.join(experiment.get('Keywords') or []),
        'isPartOf': part_of,
        'hasPart': _files(graph, snapshot, directory),
        'variableMeasured': _parameters(graph, snapshot),
    }
    # The laboratory the installation names (Settings → Installation), where
    # it names one: who makes these data available.
    organisation = (snapshot.get('Installation') or {}).get('Organisation')
    if isinstance(organisation, str) and organisation.strip():
        root['publisher'] = _organization(graph, organisation.strip())
    if snapshot.get('Simulated'):
        root['additionalProperty'] = [graph.add({
            '@id': '#simulated', '@type': 'PropertyValue', 'name': 'simulated', 'value': True,
            'description': 'The run was taken in demo or test mode: no hardware was read.'})]
    _funding(graph, experiment.get('Funding') or [], [_reference('./'), part_of])

    # How the data came to be: one action, with the people and things involved.
    instruments = _boards(graph, acquisition.get('Boards') or []) \
        + _software(graph, acquisition.get('Software') or {})
    action: Dict[str, Any] = {
        '@id': '#acquisition', '@type': 'CreateAction', 'name': f'Acquisition of {name.lower()}',
        'startTime': start, 'endTime': stop, 'instrument': instruments, 'result': _reference('./'),
        'description': f"Board synchronisation: {acquisition['Synchronisation']}"
        if acquisition.get('Synchronisation') else None,
    }
    if snapshot.get('User'):
        action['agent'] = graph.add({
            '@id': f"#operator-{_slug(snapshot['User'])}", '@type': 'Person', 'name': snapshot['User'],
            'description': 'The WebDAQ account that started the run'})
    if instruments or snapshot.get('User'):
        graph.add(action)
        # schema.org has no "made by this action" on a dataset; mentions is the
        # link RO-Crate uses from the data to the action that produced them.
        root['mentions'] = [_reference('#acquisition')]
    if snapshot.get('DOI'):
        # How the run is cited: as the deposited record its DOI leads to.
        root['citation'] = graph.add({
            '@id': _doi_address(snapshot['DOI']), '@type': 'CreativeWork',
            'name': snapshot.get('Citation') or f"The deposited dataset {snapshot['DOI']}"})
    comments = _logbook_entries(graph, snapshot.get('Logbook Entries') or [])
    if comments:
        root['comment'] = comments
    graph.add(root)
    return {'@context': CONTEXT, '@graph': graph.entities()}


def write(snapshot: Dict[str, Any], directory: str) -> bool:
    """
    Replace the directory's ro-crate-metadata.json, whole or not at all.

    Never raises: the crate is a second description of a run that
    metadata.json already describes, and must not be what stops a run.
    """
    temp_path = None
    try:
        document = build(snapshot, directory)
        fd, temp_path = tempfile.mkstemp(prefix='.ro-crate.', suffix='.tmp', dir=directory, text=True)
        with os.fdopen(fd, 'w', encoding='utf-8') as output:
            json.dump(document, output, indent=2, ensure_ascii=False)
            output.write('\n')
            output.flush()
            os.fsync(output.fileno())
        # mkstemp makes the file 0600: give it the mode any new file gets.
        from ..utils.board_files import _umask
        os.chmod(temp_path, 0o666 & ~_umask())
        replace_file(temp_path, os.path.join(directory, CRATE_FILENAME))
        return True
    except Exception:
        logger.exception('Could not write %s for run %s', CRATE_FILENAME, snapshot.get('Run Number'))
        return False
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.unlink(temp_path)
            except OSError:
                logger.warning('Could not remove temporary file %s', temp_path)
