"""
What an experiment says about itself, and the identifiers of its runs.

A run directory already describes its own numbers (services/run_fields.py).
What it could not say is which experiment it belongs to, who took the data and
whether anyone else may use them. That is the experiment's description —
`conf/experiment.json` in the measurement directory, edited from the page
(Settings → Experiment description):

    identifier   a UUID made once, when the description is first needed, and
                 never changed: it is how a run says which experiment it is of
    title, description, keywords
    creators     name, and optionally an ORCID iD and an affiliation (with its
                 ROR id) — the people to be named when the data are cited
    license      under what terms others may reuse the data: an SPDX identifier
                 from LICENSES, a web address, or a sentence. Not set by
                 default, and data without a licence cannot be reused by others
    funding      one line per grant or funder
    doi          of the experiment as a whole, once it has been deposited
                 somewhere that gives one. It is recorded here, never made here
    facility     where the experiment is carried out

The identifier belongs to the directory: a copy or a restored backup is the
same experiment and keeps it. It is deliberately not part of what a new
experiment starts from (services/site.py, TEMPLATE_FILES) — two experiments
must never share one.

Each run gets an identifier of its own as well (run_metadata.identifier), made
when the run record is created. Both are written to the run directory's
metadata.json and ro-crate-metadata.json as `urn:uuid:…`.
"""

import json
import logging
import os
import re
import tempfile
import threading
import uuid
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional

from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 1
_FILE = os.path.join('conf', 'experiment.json')
_lock = threading.RLock()

# The licences offered by name. Anything else is kept as the web address or
# the sentence that was entered.
LICENSES: List[Dict[str, str]] = [
    {'id': 'CC-BY-4.0', 'name': 'Creative Commons Attribution 4.0 International',
     'url': 'https://creativecommons.org/licenses/by/4.0/',
     'summary': 'Anyone may reuse the data if they name the creators.'},
    {'id': 'CC0-1.0', 'name': 'Creative Commons Zero 1.0 Universal',
     'url': 'https://creativecommons.org/publicdomain/zero/1.0/',
     'summary': 'No conditions at all (public domain).'},
    {'id': 'CC-BY-SA-4.0', 'name': 'Creative Commons Attribution Share Alike 4.0 International',
     'url': 'https://creativecommons.org/licenses/by-sa/4.0/',
     'summary': 'As CC-BY, and what is derived from the data is shared under the same terms.'},
    {'id': 'CC-BY-NC-4.0', 'name': 'Creative Commons Attribution Non Commercial 4.0 International',
     'url': 'https://creativecommons.org/licenses/by-nc/4.0/',
     'summary': 'As CC-BY, for non-commercial use only.'},
]
_LICENSE_BY_ID = {item['id'].lower(): item for item in LICENSES}

MAX_CREATORS = 100
MAX_KEYWORDS = 50
MAX_FUNDING = 20

_UUID = re.compile(r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$')
_ORCID = re.compile(r'^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$')
# A DOI: the registrant's prefix, a slash, and a suffix that is anything printable.
_DOI = re.compile(r'^10\.\d{4,9}/[^\s]+$')
# A ROR id: 0, six characters of its alphabet (no i, l, o, u), two check digits.
_ROR = re.compile(r'^0[a-hj-km-np-tv-z0-9]{6}[0-9]{2}$')

EMPTY: Dict[str, Any] = {
    'title': '', 'description': '', 'keywords': [], 'creators': [], 'license': '',
    'funding': [], 'doi': '', 'facility': '',
}


class ExperimentInfoError(ValueError):
    """A refusal with a message meant for the person at the screen."""


# ── Identifiers ──────────────────────────────────────────────────────────────

def mint() -> str:
    """A new identifier. Random (version 4): it says nothing about the machine or the time."""
    return str(uuid.uuid4())


def urn(identifier: Optional[str]) -> Optional[str]:
    """An identifier as it is written into files: urn:uuid:…"""
    return f'urn:uuid:{identifier}' if identifier else None


def is_identifier(value) -> bool:
    return isinstance(value, str) and bool(_UUID.match(value))


def _orcid_check_character(digits: str) -> str:
    """The last character of an ORCID iD, from the fifteen before it (ISO 7064, 11-2)."""
    total = 0
    for digit in digits:
        total = (total + int(digit)) * 2
    result = (12 - total % 11) % 11
    return 'X' if result == 10 else str(result)


def clean_orcid(value, whose='') -> str:
    """An ORCID iD as 0000-0002-1825-0097, from that or from its address; '' for none."""
    who = f' of {whose}' if whose else ''
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ExperimentInfoError(f'The ORCID iD{who} is text, like 0000-0002-1825-0097.')
    text = value.strip()
    if not text:
        return ''
    text = re.sub(r'^https?://(www\.)?orcid\.org/', '', text, flags=re.IGNORECASE).upper()
    if re.fullmatch(r'\d{15}[\dX]', text):          # typed without the dashes
        text = '-'.join(text[i:i + 4] for i in range(0, 16, 4))
    if not _ORCID.match(text):
        raise ExperimentInfoError(f'The ORCID iD{who} is sixteen digits in four groups, like '
                                  f'0000-0002-1825-0097.')
    digits = text.replace('-', '')
    if _orcid_check_character(digits[:15]) != digits[15]:
        # The last character is computed from the others, so that a mistyped
        # iD is caught here rather than crediting somebody else.
        raise ExperimentInfoError(f'{text} is not an ORCID iD: one of its digits is mistyped '
                                  f'(its check digit does not match).')
    return text


def clean_doi(value, what='The DOI') -> str:
    """A DOI as 10.5281/zenodo.1234567, from that or from its address; '' for none."""
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ExperimentInfoError(f'{what} is text, like 10.5281/zenodo.1234567.')
    text = value.strip()
    if not text:
        return ''
    text = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:\s*)', '', text, flags=re.IGNORECASE)
    if len(text) > 255 or not _DOI.match(text):
        raise ExperimentInfoError(f'{what} looks like 10.5281/zenodo.1234567: "10.", the '
                                  f'publisher\'s number, a slash, and the rest.')
    return text


def clean_ror(value, whose='') -> str:
    """A ROR id as 05a28rw58, from that or from its address; '' for none."""
    who = f' of {whose}' if whose else ''
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ExperimentInfoError(f'The ROR id{who} is text, like https://ror.org/05a28rw58.')
    text = value.strip()
    if not text:
        return ''
    text = re.sub(r'^https?://(www\.)?ror\.org/', '', text, flags=re.IGNORECASE).lower()
    if not _ROR.match(text):
        raise ExperimentInfoError(f'The ROR id{who} is nine characters starting with 0, like '
                                  f'https://ror.org/05a28rw58.')
    return text


# ── The description ──────────────────────────────────────────────────────────

def _text(value, limit, what, lines=False) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ExperimentInfoError(f'{what} is text.')
    value = value.strip()
    if not lines:
        value = ' '.join(value.split())
    if len(value) > limit:
        raise ExperimentInfoError(f'{what} is at most {limit} characters.')
    return value


def _texts(value, limit, most, what, each) -> List[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ExperimentInfoError(f'{what} are a list.')
    if len(value) > most:
        raise ExperimentInfoError(f'At most {most} {what.lower().replace("the ", "")}.')
    cleaned: List[str] = []
    for item in value:
        if not isinstance(item, str):
            raise ExperimentInfoError(f'{each} is text.')
        item = _text(item, limit, each)
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


def clean_license(value) -> str:
    """
    One of the offered licences by its SPDX identifier (however it was
    capitalised), a web address, or a sentence. '' for "not chosen".
    """
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ExperimentInfoError('The licence is one of ' + ', '.join(l['id'] for l in LICENSES)
                                  + ', a web address, or a sentence.')
    text = ' '.join(value.split())
    if len(text) > 300:
        raise ExperimentInfoError('The licence is at most 300 characters: give its name or its '
                                  'web address, not its text.')
    offered = _LICENSE_BY_ID.get(text.lower())
    if offered:
        return offered['id']
    if re.match(r'^https?:', text, flags=re.IGNORECASE) and not re.match(r'^https?://[^\s/]+\S*$', text):
        raise ExperimentInfoError('The address of the licence is not a web address (https://…).')
    return text


def license_details(value: str) -> Optional[Dict[str, str]]:
    """Name and address of an offered licence, or of one given by its address; None for a sentence."""
    if not value:
        return None
    offered = _LICENSE_BY_ID.get(value.lower())
    if offered:
        return dict(offered)
    if re.match(r'^https?://', value, flags=re.IGNORECASE):
        return {'id': '', 'name': value, 'url': value}
    return None


def clean_creator(raw) -> Dict[str, str]:
    if not isinstance(raw, dict):
        raise ExperimentInfoError('A creator is an object with a name.')
    name = _text(raw.get('name'), 120, 'The name of a creator')
    if not name:
        raise ExperimentInfoError('Every creator needs a name.')
    creator = {'name': name}
    orcid = clean_orcid(raw.get('orcid'), name)
    if orcid:
        creator['orcid'] = orcid
    affiliation = _text(raw.get('affiliation'), 200, f'The affiliation of {name}')
    ror = clean_ror(raw.get('ror'), f'the affiliation of {name}')
    if ror and not affiliation:
        raise ExperimentInfoError(f'{name}: give the name of the affiliation with its ROR id.')
    if affiliation:
        creator['affiliation'] = affiliation
    if ror:
        creator['ror'] = ror
    return creator


def clean_creators(raw) -> List[Dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        raise ExperimentInfoError('The creators are a list.')
    if len(raw) > MAX_CREATORS:
        raise ExperimentInfoError(f'At most {MAX_CREATORS} creators.')
    creators, seen = [], set()
    for item in raw:
        creator = clean_creator(item)
        orcid = creator.get('orcid')
        if orcid and orcid in seen:
            raise ExperimentInfoError(f'Two creators share the ORCID iD {orcid}.')
        seen.add(orcid)
        creators.append(creator)
    return creators


# One checker per field, so that a file edited by hand into something invalid
# loses only the field that is wrong (see load).
_CLEAN = {
    'title': lambda v: _text(v, 200, 'The title'),
    'description': lambda v: _text(v, 5000, 'The description', lines=True),
    'keywords': lambda v: _texts(v, 60, MAX_KEYWORDS, 'The keywords', 'A keyword'),
    'creators': clean_creators,
    'license': clean_license,
    'funding': lambda v: _texts(v, 300, MAX_FUNDING, 'The funding lines', 'A funding line'),
    'doi': lambda v: clean_doi(v, 'The DOI of the experiment'),
    'facility': lambda v: _text(v, 200, 'The facility'),
}


def _empty() -> Dict[str, Any]:
    return {key: (list(value) if isinstance(value, list) else value) for key, value in EMPTY.items()}


def _write(content: Dict[str, Any]) -> None:
    os.makedirs(os.path.dirname(_FILE), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.experiment.', suffix='.tmp', dir=os.path.dirname(_FILE))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=4, ensure_ascii=False)
            f.write('\n')
        from ..utils.board_files import _umask
        os.chmod(temp, 0o666 & ~_umask())
        replace_file(temp, _FILE)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)
    # The last good copy, which a file cut short is restored from (the
    # identifier above all: it cannot be entered again).
    try:
        from ..utils import conf_files
        conf_files._write(_FILE + '.bak', content, 4, None)
    except OSError as e:
        logger.warning(f'{_FILE}: the last good copy could not be kept: {e}')


def _read() -> Dict[str, Any]:
    """
    The file as it is: {'stored': {...} or None, 'identifier': …, 'problem': …}.

    A file that is no longer JSON may still show its identifier, and the
    identifier is the one thing in it that cannot be entered again: it is
    looked for in the text before anything gives up on the file.
    """
    # Damaged or missing with a good last copy beside it: that copy comes
    # back first (and the damaged file is set aside and reported), so a file
    # emptied by a power cut never leads to a new identifier.
    if os.path.exists(_FILE + '.bak'):
        try:
            from ..utils import conf_files
            conf_files.load_json(_FILE, None, validate=lambda d: None if isinstance(d, dict) else 'not an object',
                                 what='the experiment description')
        except Exception as e:
            logger.error(f'{_FILE}: its last good copy could not be checked: {e}')
    try:
        with open(_FILE, 'r', encoding='utf-8-sig') as f:
            raw = f.read()
    except FileNotFoundError:
        return {'stored': None, 'identifier': None, 'problem': None}
    except (OSError, UnicodeDecodeError) as e:
        return {'stored': None, 'identifier': None, 'problem': f'cannot be read ({e})', 'kept': True}
    try:
        stored = json.loads(raw)
        if not isinstance(stored, dict):
            raise ValueError('not an object')
    except ValueError as e:
        found = re.search(r'"identifier"\s*:\s*"([0-9a-f-]{36})"', raw)
        identifier = found.group(1) if found and is_identifier(found.group(1)) else None
        return {'stored': None, 'identifier': identifier, 'problem': f'is not valid JSON ({e})'}
    identifier = stored.get('identifier')
    return {'stored': stored, 'identifier': identifier if is_identifier(identifier) else None,
            'problem': None}


def _from_stored(stored: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    info = _empty()
    for key, clean in _CLEAN.items():
        if not stored or key not in stored:
            continue
        try:
            info[key] = clean(stored[key])
        except ExperimentInfoError as e:
            logger.error(f'{_FILE}: {e} "{key}" is taken as not given.')
    return info


def load(create: bool = True) -> Dict[str, Any]:
    """
    This experiment's description, with its identifier.

    The identifier is made, and written, the first time it is asked for. It is
    None only where it could be neither read nor written (a conf/ this account
    may not write to): reporting a made-up one that is gone at the next start
    would be worse than reporting none. create=False only looks.
    """
    with _lock:
        state = _read()
        if state['problem']:
            logger.error(f"{_FILE} {state['problem']}; the experiment is described as far as it can be")
        info = _from_stored(state['stored'])
        identifier = state['identifier']
        if identifier is None and create and not state.get('kept'):
            identifier = mint()
            try:
                _persist(dict(info, identifier=identifier), state)
            except OSError as e:
                logger.error(f'The identifier of this experiment could not be written to {_FILE}: {e}')
                identifier = None
        info['identifier'] = identifier
        return info


def _persist(info: Dict[str, Any], state: Dict[str, Any]) -> None:
    """Write the description; a file that could not be parsed is kept beside it first."""
    if state.get('problem') and os.path.exists(_FILE):
        aside = f"{_FILE}.unreadable-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        os.replace(_FILE, aside)
        logger.error(f'{_FILE} was not valid: kept as {aside}')
    content = {'version': SCHEMA_VERSION, 'identifier': info['identifier']}
    content.update({key: info[key] for key in EMPTY})
    _write(content)


def save(change) -> Dict[str, Any]:
    """
    Change the fields named in `change`; what is not named stays.

    The identifier cannot be changed: it is what runs already taken, and
    whatever cites them, refer to.
    """
    if not isinstance(change, dict):
        raise ExperimentInfoError('The experiment description is an object of its fields.')
    cleaned = {key: clean(change[key]) for key, clean in _CLEAN.items() if key in change}
    with _lock:
        state = _read()
        if state.get('kept'):
            raise ExperimentInfoError(f'{_FILE} {state["problem"]}: nothing was changed.')
        identifier = state['identifier'] or mint()
        given = change.get('identifier')
        if given not in (None, '', identifier, urn(identifier)):
            raise ExperimentInfoError('The identifier of an experiment is made here and cannot be '
                                      'set or changed: runs already taken refer to it.')
        info = _from_stored(state['stored'])
        info.update(cleaned)
        info['identifier'] = identifier
        try:
            _persist(info, state)
        except OSError as e:
            raise ExperimentInfoError(f'The description could not be written to {_FILE}: {e}')
        return info


def public(info: Dict[str, Any]) -> Dict[str, Any]:
    """What the page is sent: the description, the identifier both ways, and the licences on offer."""
    return {**info, 'identifier_uri': urn(info.get('identifier')), 'licenses': [dict(l) for l in LICENSES]}


def summary(info: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """
    The experiment as a run directory's metadata.json states it.

    Never raises: a run is recorded whatever state the description is in.
    """
    try:
        info = load() if info is None else info
    except Exception:
        logger.exception('The experiment description could not be read')
        info = dict(_empty(), identifier=None)
    return {
        'Identifier': urn(info.get('identifier')),
        'Title': info['title'] or None,
        'Description': info['description'] or None,
        'Keywords': list(info['keywords']),
        'Creators': [dict(c) for c in info['creators']],
        'License': info['license'] or None,
        'DOI': info['doi'] or None,
        'Funding': list(info['funding']),
        'Facility': info['facility'] or None,
    }


# ── Runs ─────────────────────────────────────────────────────────────────────

def ensure_run_identifiers(runs: Iterable) -> None:
    """
    Give an identifier to every run record here that has none, and keep it.

    Runs get theirs when they are recorded, and the ones recorded before that
    got theirs from the migration. What is left is a database whose column was
    added without the migration running (utils/db_repair.py): those runs are
    named here, the first time anything asks. Written only where the record
    still has none, so two requests arriving together agree on one.
    """
    missing = [run for run in runs
               if getattr(run, 'identifier', None) is None and getattr(run, 'id', None) is not None
               and hasattr(run, '_sa_instance_state')]
    if not missing:
        return
    try:
        from app import db
        from ..models.run_metadata import RunMetadata
        for run in missing:
            RunMetadata.query.filter(RunMetadata.id == run.id, RunMetadata.identifier.is_(None)) \
                .update({'identifier': mint()}, synchronize_session=False)
        db.session.commit()
        for run in missing:
            db.session.refresh(run)
    except Exception:
        logger.exception('Could not give identifiers to the runs that have none')
        try:
            from app import db
            db.session.rollback()
        except Exception:
            pass


def run_identifier(run) -> Optional[str]:
    """The identifier of a run, made now if the record has none (ensure_run_identifiers)."""
    ensure_run_identifiers([run])
    return getattr(run, 'identifier', None)
