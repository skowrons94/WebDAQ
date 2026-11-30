"""
Checking a dataset: is it the RO-Crate it says it is, and are its files whole.

WebDAQ writes two kinds of ro-crate-metadata.json: one per run directory
(services/ro_crate.py) and one per exported dataset (services/dataset.py).
This checks the part of RO-Crate 1.1 (https://w3id.org/ro/crate/1.1) those
two use — not the whole specification, and nothing of JSON-LD beyond the
flattened form the specification asks for:

    the document     @context names the RO-Crate 1.1 context; @graph is a list
                     of entities, each with an @id that occurs once and a @type
    the descriptor   an entity `ro-crate-metadata.json` that conforms to the
                     specification and is about the root
    the root         a Dataset with a name, a description, a licence and a
                     date of publication in ISO 8601
    references       every {"@id": …} points at an entity of the graph
    data entities    every File and Dataset with a relative @id is reachable
                     from the root through hasPart, and exists in the payload;
                     a File has the stated size and SHA-256
    context          people have a name (and an ORCID iD that is one, where
                     the @id is one), organisations a name, the licence a
                     name; what an acquisition names as its instruments is
                     described
    nested crates    a run directory with a crate of its own is checked the
                     same way, against its own files

The payload is read through a "tree" (dataset.DirectoryTree, dataset.ZipTree),
so a directory and a zip are checked by the same code; with no tree only the
document is checked. Files are hashed a piece at a time.

`check` returns the problems as sentences; an empty list is a pass. It is used
by the "Check" action of an export (services/exports.py) and by the tests,
which run it over every dataset they generate.
"""

import hashlib
import json
import re
from datetime import datetime
from typing import Any, Callable, Dict, Iterable, List, Optional, Set
from urllib.parse import unquote

CRATE = 'ro-crate-metadata.json'
CONTEXT_1_1 = 'https://w3id.org/ro/crate/1.1/context'
SPECIFICATION_1_1 = 'https://w3id.org/ro/crate/1.1'

_ORCID = re.compile(r'^https://orcid\.org/\d{4}-\d{4}-\d{4}-\d{3}[\dX]$')
_SHA256 = re.compile(r'^[0-9a-f]{64}$')
_ABSOLUTE = re.compile(r'^[a-zA-Z][a-zA-Z0-9+.-]*:')
# A year, a day, or a time with or without a zone.
_ISO_DATE = re.compile(r'^\d{4}(-\d{2}(-\d{2}(T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})?)?)?)?$')

MAX_PROBLEMS = 200


def _types(entity: Dict[str, Any]) -> List[str]:
    kinds = entity.get('@type')
    if isinstance(kinds, str):
        return [kinds]
    return [kind for kind in kinds if isinstance(kind, str)] if isinstance(kinds, list) else []


def _is(entity: Dict[str, Any], kind: str) -> bool:
    return kind in _types(entity)


def _references(value: Any) -> Iterable[str]:
    """Every @id a property value points at."""
    if isinstance(value, dict):
        if set(value) == {'@id'} and isinstance(value['@id'], str):
            yield value['@id']
        else:
            for item in value.values():
                yield from _references(item)
    elif isinstance(value, list):
        for item in value:
            yield from _references(item)


def _is_relative(identifier: str) -> bool:
    return not identifier.startswith('#') and not _ABSOLUTE.match(identifier)


def _has_text(entity: Dict[str, Any], name: str) -> bool:
    value = entity.get(name)
    return isinstance(value, str) and bool(value.strip())


def sha256_of(stream, cancelled: Optional[Callable[[], bool]] = None,
              progress: Optional[Callable[[int], None]] = None) -> Optional[str]:
    digest = hashlib.sha256()
    while True:
        if cancelled is not None and cancelled():
            return None
        block = stream.read(1024 * 1024)
        if not block:
            return digest.hexdigest()
        digest.update(block)
        if progress is not None:
            progress(len(block))


class _Check:
    def __init__(self, tree, prefix: str, hashes: bool, cancelled, progress):
        self.tree = tree
        self.prefix = prefix
        self.hashes = hashes
        self.cancelled = cancelled
        self.progress = progress
        self.problems: List[str] = []
        self.files_checked = 0
        self.bytes_checked = 0

    def say(self, problem: str) -> None:
        if len(self.problems) < MAX_PROBLEMS:
            self.problems.append((f'{self.prefix}: ' if self.prefix else '') + problem)

    def member(self, identifier: str) -> str:
        return self.prefix + unquote(identifier)


def check_document(document: Any, tree=None, prefix: str = '', hashes: bool = True,
                   cancelled: Optional[Callable[[], bool]] = None,
                   progress: Optional[Callable[[int], None]] = None,
                   nested: bool = True) -> Dict[str, Any]:
    """
    Check one crate document; `prefix` is where its directory is in the tree
    ('' for the dataset itself, 'runs/run12/' for a run's own crate).
    """
    c = _Check(tree, prefix, hashes, cancelled, progress)

    if not isinstance(document, dict):
        c.say('the document is not a JSON object')
        return _result(c)
    context = document.get('@context')
    contexts = context if isinstance(context, list) else [context]
    if CONTEXT_1_1 not in contexts:
        c.say(f'@context does not name the RO-Crate 1.1 context ({CONTEXT_1_1})')
    graph = document.get('@graph')
    if not isinstance(graph, list):
        c.say('@graph is not a list: the document is not in the flattened form RO-Crate asks for')
        return _result(c)

    entities: Dict[str, Dict[str, Any]] = {}
    for position, entity in enumerate(graph):
        if not isinstance(entity, dict):
            c.say(f'entry {position} of @graph is not an object')
            continue
        identifier = entity.get('@id')
        if not isinstance(identifier, str) or not identifier:
            c.say(f'entry {position} of @graph has no @id')
            continue
        if identifier in entities:
            c.say(f'{identifier} is described twice')
            continue
        if not _types(entity):
            c.say(f'{identifier} has no @type')
        entities[identifier] = entity

    # The descriptor and the root.
    descriptor = entities.get(CRATE)
    root_id = None
    if descriptor is None:
        c.say(f'there is no metadata descriptor (an entity with @id "{CRATE}")')
    else:
        if not _is(descriptor, 'CreativeWork'):
            c.say('the metadata descriptor is not a CreativeWork')
        conforms = list(_references(descriptor.get('conformsTo')))
        if SPECIFICATION_1_1 not in conforms:
            c.say(f'the metadata descriptor does not conform to {SPECIFICATION_1_1}')
        about = list(_references(descriptor.get('about')))
        if len(about) != 1:
            c.say('the metadata descriptor is not about exactly one root dataset')
        else:
            root_id = about[0]
    root = entities.get(root_id) if root_id else None
    if root_id and root is None:
        c.say(f'the root dataset {root_id} is not described')
    if root is not None:
        if not _is(root, 'Dataset'):
            c.say('the root is not a Dataset')
        if not root_id.endswith('/'):
            c.say('the @id of the root dataset does not end with "/"')
        for name in ('name', 'description'):
            if not _has_text(root, name):
                c.say(f'the root dataset has no {name}')
        published = root.get('datePublished')
        if not isinstance(published, str) or not _ISO_DATE.match(published) or not _parses(published):
            c.say('the root dataset has no datePublished in ISO 8601')
        license = root.get('license')
        if license in (None, '', []):
            c.say('the root dataset states no licence')
        for reference in _references(license):
            licensed = entities.get(reference)
            if licensed is not None and not _has_text(licensed, 'name'):
                c.say(f'the licence {reference} has no name')

    # Every reference leads somewhere.
    for identifier, entity in entities.items():
        for name, value in entity.items():
            if name.startswith('@'):
                continue
            for reference in _references(value):
                if reference not in entities:
                    c.say(f'{identifier} refers to {reference} ({name}), which is not described')

    # People, organisations, instruments.
    for identifier, entity in entities.items():
        if _is(entity, 'Person'):
            if not _has_text(entity, 'name'):
                c.say(f'the person {identifier} has no name')
            if 'orcid.org' in identifier and not _ORCID.match(identifier):
                c.say(f'{identifier} is not the address of an ORCID iD')
        if _is(entity, 'Organization') and not _has_text(entity, 'name'):
            c.say(f'the organisation {identifier} has no name')
        if _is(entity, 'CreateAction'):
            for reference in _references(entity.get('instrument')):
                instrument = entities.get(reference)
                if instrument is not None and not _has_text(instrument, 'name'):
                    c.say(f'the instrument {reference} of {identifier} has no name')
            for reference in _references(entity.get('agent')):
                agent = entities.get(reference)
                if agent is not None and not _is(agent, 'Person') and not _is(agent, 'Organization'):
                    c.say(f'the agent {reference} of {identifier} is neither a person nor an organisation')
        if _is(entity, 'PropertyValue') and ('value' not in entity or not _has_text(entity, 'name')):
            c.say(f'the property {identifier} needs a name and a value')

    # Data entities: reachable from the root, and there.
    reachable: Set[str] = set()
    if root is not None:
        queue = [root_id]
        while queue:
            current = queue.pop()
            if current in reachable:
                continue
            reachable.add(current)
            queue.extend(r for r in _references(entities.get(current, {}).get('hasPart')) if r in entities)
    nested_crates: List[str] = []
    for identifier, entity in entities.items():
        if identifier in (CRATE, root_id) or not _is_relative(identifier):
            continue
        is_file, is_dataset = _is(entity, 'File'), _is(entity, 'Dataset')
        if not (is_file or is_dataset):
            c.say(f'{identifier} has a relative @id but is neither a File nor a Dataset')
            continue
        if identifier not in reachable:
            c.say(f'{identifier} is not part of the root dataset (no hasPart leads to it)')
        if is_dataset:
            if not identifier.endswith('/'):
                c.say(f'the @id of the dataset {identifier} does not end with "/"')
            if tree is not None and not tree.is_dir(c.member(identifier)):
                c.say(f'the directory {identifier} is not in the dataset')
            elif tree is not None and tree.exists(c.member(identifier) + CRATE):
                nested_crates.append(identifier)
            continue
        _check_file(c, identifier, entity)
        if c.cancelled is not None and c.cancelled():
            c.say('the check was stopped before it was finished')
            return _result(c)

    result = _result(c)
    if nested and tree is not None:
        for identifier in nested_crates:
            member = c.member(identifier) + CRATE
            try:
                with tree.open(member) as stream:
                    inner = json.loads(stream.read().decode('utf-8'))
            except (OSError, ValueError, KeyError) as error:
                result['problems'].append(f'{member} cannot be read as JSON ({error})')
                continue
            # Its files were hashed once already, as files of the dataset.
            found = check_document(inner, tree, prefix=c.member(identifier), hashes=False,
                                   cancelled=cancelled, nested=False)
            result['problems'] += found['problems']
            result['nested'] += 1
    return result


def _parses(text: str) -> bool:
    if len(text) <= 7:
        return True                      # a year, or a year and a month
    try:
        datetime.fromisoformat(text.replace('Z', '+00:00'))
        return True
    except ValueError:
        return False


def _check_file(c: _Check, identifier: str, entity: Dict[str, Any]) -> None:
    size = entity.get('contentSize')
    if size is not None and not (isinstance(size, str) and size.isdigit()):
        c.say(f'the contentSize of {identifier} is not a number of bytes written as text')
        size = None
    expected = entity.get('sha256')
    if expected is not None and not (isinstance(expected, str) and _SHA256.match(expected)):
        c.say(f'the sha256 of {identifier} is not a SHA-256')
        expected = None
    if c.tree is None:
        return
    member = c.member(identifier)
    if not c.tree.exists(member):
        c.say(f'{identifier} is listed but is not in the dataset')
        return
    actual = c.tree.size(member)
    if size is not None and actual != int(size):
        c.say(f'{identifier} is {actual} bytes, and listed as {size}')
        return
    if expected and c.hashes:
        with c.tree.open(member) as stream:
            found = sha256_of(stream, c.cancelled, c.progress)
        if found is None:
            return
        if found != expected:
            c.say(f'{identifier} is not what was written: its SHA-256 differs from the one listed')
            return
        c.files_checked += 1
        c.bytes_checked += actual


def _result(c: _Check) -> Dict[str, Any]:
    return {'problems': c.problems, 'files_checked': c.files_checked,
            'bytes_checked': c.bytes_checked, 'nested': 0}


def check(tree, hashes: bool = True, cancelled: Optional[Callable[[], bool]] = None,
          progress: Optional[Callable[[int], None]] = None,
          complete: bool = True) -> Dict[str, Any]:
    """
    Check a whole dataset: its crate, every file it lists, the crate of each
    run in it — and, with complete=True, that it holds no file the crate
    does not list and that every file but the checksum list states its size
    and SHA-256 (true of a dataset WebDAQ exported; a run directory's own
    crate states sizes only).
    """
    if not tree.exists(CRATE):
        return {'ok': False, 'problems': [f'there is no {CRATE}: this is not an RO-Crate'],
                'files_checked': 0, 'bytes_checked': 0, 'nested': 0}
    try:
        with tree.open(CRATE) as stream:
            document = json.loads(stream.read().decode('utf-8'))
    except (OSError, ValueError) as error:
        return {'ok': False, 'problems': [f'{CRATE} cannot be read as JSON ({error})'],
                'files_checked': 0, 'bytes_checked': 0, 'nested': 0}
    result = check_document(document, tree, hashes=hashes, cancelled=cancelled, progress=progress)
    if complete and isinstance(document, dict) and isinstance(document.get('@graph'), list):
        listed = {}
        for entity in document['@graph']:
            if isinstance(entity, dict) and _is(entity, 'File') and isinstance(entity.get('@id'), str):
                listed[unquote(entity['@id'])] = entity
        for member, entity in listed.items():
            if member.endswith('manifest-sha256.txt'):
                continue
            if 'sha256' not in entity or 'contentSize' not in entity:
                result['problems'].append(f'{member} is listed without its size and SHA-256')
        for member in tree.names():
            if member != CRATE and member not in listed:
                result['problems'].append(f'{member} is in the dataset but the crate does not list it')
        result['problems'] += _check_manifest(tree, listed)
    result['problems'] = result['problems'][:MAX_PROBLEMS]
    result['ok'] = not result['problems']
    return result


def _check_manifest(tree, listed: Dict[str, Dict[str, Any]]) -> List[str]:
    """The checksum list agrees with the crate, and has the crate's own checksum right."""
    name = 'manifest-sha256.txt'
    if not tree.exists(name):
        return []
    problems = []
    with tree.open(name) as stream:
        lines = stream.read().decode('utf-8').splitlines()
    for line in lines:
        digest, _, member = line.partition('  ')
        if not _SHA256.match(digest) or not member:
            problems.append(f'{name} has a line that is not a checksum and a file name')
            continue
        if member == CRATE:
            with tree.open(CRATE) as stream:
                if sha256_of(stream) != digest:
                    problems.append(f'{CRATE} is not what {name} says (SHA-256 differs)')
        elif member not in listed:
            problems.append(f'{name} names {member}, which the crate does not list')
        elif listed[member].get('sha256') != digest:
            problems.append(f'{name} and the crate give different checksums for {member}')
    return problems
