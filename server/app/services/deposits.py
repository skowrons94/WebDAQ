"""
Deposits: runs sent to a data repository, and the DOI that comes back.

Which repository is the experiment's setting (conf/repository_settings.json:
its address, an access token, a community, a default licence). The address is
Zenodo's SANDBOX until an administrator chooses otherwise: a first deposit is
a rehearsal, and what the sandbox gives are not real DOIs.

What a deposit goes through, each step kept in conf/deposits.json so that a
page opened later, or a server started again, finds it:

    draft made        the description is sent, the repository answers with a
                      record and reserves a DOI for it
    building          the dataset is written (services/exports.py), with that
                      DOI in its README, its crate and each run's record
    uploading         the files are sent: README.md, runs.csv and the crate to
                      look at on the record's page, and the dataset as one zip
                      per run. A file that arrived is not sent again, so an
                      upload that was interrupted goes on from the run it
                      stopped at
    draft             everything is there, nothing is public. Someone reads it
                      on the repository
    published         by a person: there, or here with "Publish" after being
                      told that it cannot be undone. Never by this program
                      alone. The DOI is then written to each run (its `doi`,
                      its metadata.json and RO-Crate, with the sentence to
                      cite it by)

A new version of a published deposit is the same again, asked of the
repository as a version of that record.

Nothing is published automatically, there is no route for an API token here
(utils/jwt_utils.py), and simulated runs are refused by a repository that
gives real DOIs.
"""

import json
import logging
import os
import re
import secrets
import shutil
import tempfile
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from . import dataset, experiment_info, exports, repository
from .repository import RepositoryError
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

SETTINGS_FILE = os.path.join('conf', 'repository_settings.json')
DEPOSITS_FILE = os.path.join('conf', 'deposits.json')
VERSION = 1

# Sent next to the archives, so that the record's page shows what it holds.
LOOSE_FILES = (dataset.README, dataset.RUN_TABLE_CSV, dataset.CRATE)
# One zip per run up to this many runs; one zip of everything beyond, to stay
# within the number of files a record may hold.
SPLIT_UP_TO_RUNS = 90

WORKING = ('building', 'uploading')
_ID = re.compile(r'^[0-9a-f]{12}$')

_lock = threading.RLock()
_threads: Dict[str, threading.Thread] = {}
_stops: Dict[str, threading.Event] = {}
_app = None


class DepositError(ValueError):
    """A refusal with a message meant for the person at the screen."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def init_app(app) -> None:
    global _app
    _app = app


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _write(path: str, content: Any, private: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.repository.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=2, ensure_ascii=False)
            f.write('\n')
        if os.name == 'posix':
            # The settings hold a token: the server's account only. The list
            # of deposits is as readable as any other settings file.
            from ..utils.board_files import _umask
            os.chmod(temp, 0o600 if private else 0o666 & ~_umask())
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def _read(path: str) -> Dict[str, Any]:
    try:
        with open(path, 'r', encoding='utf-8-sig') as f:
            content = json.load(f)
        return content if isinstance(content, dict) else {}
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logger.error(f'{path} could not be read ({e})')
        return {}


# ── The repository of this experiment ────────────────────────────────────────

def load_settings(with_token: bool = False) -> Dict[str, Any]:
    stored = _read(SETTINGS_FILE)
    try:
        base_url = repository.clean_base_url(stored.get('base_url') or repository.SANDBOX)
    except RepositoryError:
        base_url = repository.SANDBOX
    token = stored.get('token') if isinstance(stored.get('token'), str) else ''
    settings = {
        'kind': 'invenio_rdm',
        'base_url': base_url,
        'community': stored.get('community') if isinstance(stored.get('community'), str) else '',
        'default_license': stored.get('default_license') if isinstance(stored.get('default_license'), str) else '',
        # A repository for trying out: by its address, or said so for one of the laboratory's own.
        'test': repository.is_test_address(base_url) or stored.get('test') is True,
        'has_token': bool(token),
        'token_hint': f'…{token[-4:]}' if len(token) >= 12 else ('set' if token else ''),
    }
    if with_token:
        settings['token'] = token
    return settings


def public_settings() -> Dict[str, Any]:
    settings = load_settings()
    settings.update({
        'sandbox': repository.SANDBOX, 'production': repository.PRODUCTION,
        'test_by_address': repository.is_test_address(settings['base_url']),
        'licenses': [dict(item) for item in experiment_info.LICENSES],
    })
    return settings


def save_settings(change: Any) -> Dict[str, Any]:
    """
    Change what is named in `change`. The token: left as it is when not
    named, removed by ''. A token belongs to the address it was entered for:
    changing the address without giving a token removes the old one, so that
    it is never sent somewhere else.
    """
    if not isinstance(change, dict):
        raise DepositError('The repository settings are an object of their fields.')
    stored = _read(SETTINGS_FILE)
    current = load_settings(with_token=True)
    new = {'base_url': current['base_url'], 'token': current['token'], 'community': current['community'],
           'default_license': current['default_license'], 'test': stored.get('test') is True}
    if 'base_url' in change:
        try:
            new['base_url'] = repository.clean_base_url(change['base_url'])
        except RepositoryError as e:
            raise DepositError(str(e))
        if new['base_url'] != current['base_url'] and not change.get('token'):
            new['token'] = ''
    if 'token' in change and change['token'] is not None:
        token = change['token']
        if not isinstance(token, str) or len(token) > 500 or any(c.isspace() for c in token.strip()):
            raise DepositError('The access token is one word, as the repository shows it.')
        new['token'] = token.strip()
    if 'community' in change:
        community = change['community'] or ''
        if not isinstance(community, str) or not re.fullmatch(r'[A-Za-z0-9_-]{0,100}', community.strip()):
            raise DepositError('The community is its short name on the repository (letters, digits, - and _), '
                               'as in the address of its page.')
        new['community'] = community.strip()
    if 'default_license' in change:
        try:
            new['default_license'] = experiment_info.clean_license(change['default_license'])
        except experiment_info.ExperimentInfoError as e:
            raise DepositError(str(e))
    if 'test' in change:
        if not isinstance(change['test'], bool):
            raise DepositError('test is true or false.')
        new['test'] = change['test']
    try:
        _write(SETTINGS_FILE, {'version': VERSION, 'kind': 'invenio_rdm', **new}, private=True)
    except OSError as e:
        raise DepositError(f'The settings could not be written to {SETTINGS_FILE}: {e}')
    return public_settings()


def _repository() -> repository.Repository:
    settings = load_settings(with_token=True)
    if not settings['token']:
        raise DepositError('No access token is set for the repository. An administrator of this '
                           'experiment enters one under Settings, Data repository.', 409)
    return repository.connect(settings)


def test_connection() -> Dict[str, Any]:
    settings = load_settings()
    try:
        _repository().check()
    except RepositoryError as e:
        return {'ok': False, 'message': str(e), 'base_url': settings['base_url']}
    return {'ok': True, 'base_url': settings['base_url'],
            'message': f"{settings['base_url']} accepts the access token."}


# ── The list ─────────────────────────────────────────────────────────────────

def _all() -> List[Dict[str, Any]]:
    stored = _read(DEPOSITS_FILE).get('deposits')
    return [item for item in stored if isinstance(item, dict) and item.get('id')] if isinstance(stored, list) else []


def _save_all(deposits: List[Dict[str, Any]]) -> None:
    _write(DEPOSITS_FILE, {'version': VERSION, 'deposits': deposits})


def _change(identifier: str, _unless_discarded: bool = False, **fields) -> Dict[str, Any]:
    """Read, change and write one deposit as one step. `_unless_discarded`:
    a background step finishing late leaves a discarded deposit discarded."""
    with _lock:
        deposits = _all()
        for deposit in deposits:
            if deposit['id'] == identifier:
                if _unless_discarded and deposit.get('status') == 'discarded':
                    return deposit
                deposit.update(fields)
                deposit['updated'] = _now()
                _save_all(deposits)
                return deposit
    raise DepositError('This deposit does not exist (any more).', 404)


def _alive(identifier: str) -> bool:
    thread = _threads.get(identifier)
    return thread is not None and thread.is_alive()


def _settle(deposit: Dict[str, Any]) -> Dict[str, Any]:
    """A deposit that says it is working while nothing is: the server was stopped under it."""
    if deposit.get('status') in WORKING and not _alive(deposit['id']):
        # Between the dataset being written and the first file being sent
        # there is no upload yet, and the export's own thread is at work.
        if deposit.get('export_id') and exports.in_hand(deposit['export_id']):
            return deposit
        return _change(deposit['id'], status='interrupted',
                       error='The server was stopped before everything was sent. Press "Go on": '
                             'what has arrived is not sent again.')
    return deposit


def public(deposit: Dict[str, Any]) -> Dict[str, Any]:
    shown = dict(deposit)
    files = shown.get('files') or []
    shown['total_bytes'] = sum(f.get('bytes') or 0 for f in files)
    shown['done_bytes'] = sum((f.get('bytes') or 0) if f.get('status') == 'done' else (f.get('sent') or 0)
                              for f in files)
    shown['working'] = shown.get('status') in WORKING
    if shown.get('status') == 'building' and shown.get('export_id'):
        try:
            export = exports.get(shown['export_id'])
            shown['build'] = {'done_bytes': export.get('done_bytes'), 'total_bytes': export.get('total_bytes'),
                              'status': export.get('status')}
        except exports.ExportError:
            pass
    return shown


def list_deposits() -> List[Dict[str, Any]]:
    """Newest first."""
    with _lock:
        found = [_settle(deposit) for deposit in _all()]
    return [public(deposit) for deposit in sorted(found, key=lambda d: d.get('created') or '', reverse=True)]


def get(identifier: Any) -> Dict[str, Any]:
    if not isinstance(identifier, str) or not _ID.match(identifier):
        raise DepositError('That is not the name of a deposit.', 404)
    with _lock:
        for deposit in _all():
            if deposit['id'] == identifier:
                return _settle(deposit)
    raise DepositError('This deposit does not exist (any more).', 404)


def for_run(run_number: int) -> List[Dict[str, Any]]:
    """The deposits a run is in, newest first: what its page shows."""
    return [{key: deposit.get(key) for key in ('id', 'status', 'doi', 'html_url', 'title', 'test', 'created',
                                               'published_at', 'base_url', 'citation')}
            for deposit in list_deposits()
            if run_number in (deposit.get('runs') or []) and deposit.get('status') != 'discarded']


def metadata_for_doi(doi: str) -> Optional[Dict[str, Any]]:
    """What was sent to the repository for the deposit with this DOI: how a run of it is cited."""
    for deposit in _all():
        if deposit.get('doi') == doi and isinstance(deposit.get('form'), dict):
            form = deposit['form']
            return {'title': form.get('title'), 'creators': form.get('creators'),
                    'publication_date': form.get('publication_date'), 'version': form.get('version'),
                    'publisher': form.get('publisher') or deposit.get('publisher')}
    return None


# ── The form ─────────────────────────────────────────────────────────────────

def _text(value: Any, limit: int, what: str, lines: bool = False) -> str:
    if value is None:
        return ''
    if not isinstance(value, str):
        raise DepositError(f'{what} is text.')
    value = value.strip() if lines else ' '.join(value.split())
    if len(value) > limit:
        raise DepositError(f'{what} is at most {limit} characters.')
    return value


def _day(value: Any, what: str, required: bool = False) -> str:
    if value in (None, ''):
        if required:
            raise DepositError(f'{what} is needed: a date like 2026-03-14.')
        return ''
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value.strip()):
        raise DepositError(f'{what} is a date like 2026-03-14.')
    try:
        datetime.strptime(value.strip(), '%Y-%m-%d')
    except ValueError:
        raise DepositError(f'{what} is not a day of the calendar.')
    return value.strip()


def clean_form(raw: Any) -> Dict[str, Any]:
    """What is said about a deposit, checked: the same whichever repository it goes to."""
    if not isinstance(raw, dict):
        raise DepositError('The description of the deposit is an object of its fields.')
    try:
        creators = experiment_info.clean_creators(raw.get('creators'))
        license = experiment_info.clean_license(raw.get('license'))
        keywords = experiment_info._texts(raw.get('keywords'), 60, experiment_info.MAX_KEYWORDS,
                                          'The keywords', 'A keyword')
        funding = experiment_info._texts(raw.get('funding'), 300, experiment_info.MAX_FUNDING,
                                         'The funding lines', 'A funding line')
    except experiment_info.ExperimentInfoError as e:
        raise DepositError(str(e))
    title = _text(raw.get('title'), 250, 'The title')
    if len(title) < 3:
        raise DepositError('Give the deposit a title: it is what people will find it by.')
    if not creators:
        raise DepositError('Name at least one creator: a deposit without one cannot be cited.')
    related = []
    given = raw.get('related') or []
    if not isinstance(given, list) or len(given) > 50:
        raise DepositError('The related works are a list.')
    for item in given:
        if not isinstance(item, dict):
            raise DepositError('A related work is an identifier and how it relates.')
        identifier = _text(item.get('identifier'), 300, 'The identifier of a related work')
        if not identifier:
            continue
        identifier = re.sub(r'^(https?://(dx\.)?doi\.org/|doi:\s*)', '', identifier, flags=re.IGNORECASE)
        relation = item.get('relation') or 'ispartof'
        if relation not in repository.RELATIONS:
            raise DepositError(f'"{relation}" is not a way two works relate. One of: '
                               + ', '.join(repository.RELATIONS) + '.')
        if not re.match(r'^(10\.\d{4,9}/\S+|https?://\S+|urn:\S+|arxiv:\S+)$', identifier, flags=re.IGNORECASE):
            raise DepositError(f'"{identifier}" is not a DOI, a web address or a URN.')
        related.append({'identifier': identifier, 'relation': relation})
    since = _day(raw.get('collected_from'), 'The first day of data taking')
    until = _day(raw.get('collected_to'), 'The last day of data taking')
    if since and until and since > until:
        raise DepositError('The data taking ends before it starts.')
    return {
        'title': title,
        'description': _text(raw.get('description'), 20000, 'The description', lines=True),
        'creators': creators,
        'keywords': keywords,
        'license': license,
        'funding': funding,
        'publication_date': _day(raw.get('publication_date'), 'The publication date', required=True),
        'version': _text(raw.get('version'), 40, 'The version'),
        'publisher': _text(raw.get('publisher'), 200, 'The publisher'),
        'related': related,
        'collected_from': since,
        'collected_to': until or since,
    }


def prefill(selection: Any, contents: Any = None, version_of: Optional[str] = None) -> Dict[str, Any]:
    """The form of a new deposit, filled from the experiment's description and the chosen runs."""
    selection = dataset.clean_selection(selection)
    contents = dataset.clean_contents(contents)
    planned = dataset.plan(selection, contents)
    runs = dataset.select_runs({'runs': planned['run_numbers']})
    info = experiment_info.load()
    settings = load_settings()
    starts = sorted(run.start_time for run in runs if run.start_time)
    stops = sorted(run.end_time for run in runs if run.end_time)
    related = []
    if info.get('doi'):
        related.append({'identifier': info['doi'], 'relation': 'ispartof'})
    form = {
        'title': info['title'],
        'description': info['description'],
        'creators': [dict(c) for c in info['creators']],
        'keywords': list(info['keywords']),
        'license': info['license'] or settings['default_license'],
        'funding': list(info['funding']),
        'publication_date': datetime.now().date().isoformat(),
        'version': '',
        'publisher': '',
        'related': related,
        'collected_from': starts[0].date().isoformat() if starts else '',
        'collected_to': (stops[-1] if stops else starts[-1]).date().isoformat() if starts else '',
    }
    previous = None
    if version_of:
        previous = get(version_of)
        if previous.get('status') != 'published':
            raise DepositError('A new version is made of a published deposit.', 409)
        form.update({key: value for key, value in (previous.get('form') or {}).items() if key in form})
        form['publication_date'] = datetime.now().date().isoformat()
        form['version'] = ''
    simulated = _simulated(runs)
    warnings = []
    if not form['license']:
        warnings.append('No licence is chosen. Without one nobody else may reuse the data.')
    if not form['creators']:
        warnings.append('No creators are named in the experiment description.')
    if not form['description']:
        warnings.append('There is no description. Say in a few sentences what was measured and how.')
    if simulated:
        warnings.append(f"{'These runs are' if len(simulated) == len(runs) else 'Some of these runs are'} "
                        f"simulated (demo or test mode). Only a test repository takes them.")
    if planned['total_bytes'] > repository.MAX_RECORD_BYTES:
        warnings.append(f"The dataset is about {dataset._human_bytes(planned['total_bytes'])}. Zenodo takes "
                        f"{dataset._human_bytes(repository.MAX_RECORD_BYTES)} in one record: leave out the raw "
                        f"data or deposit fewer runs at a time.")
    for item in planned['skipped']:
        warnings.append(f"Run {item['run_number']} is {item['reason']} and is left out.")
    return {
        'form': form,
        'runs': planned['run_numbers'],
        'description': planned['description'],
        'total_bytes': planned['total_bytes'],
        'warnings': warnings,
        'repository': {key: settings[key] for key in ('base_url', 'test', 'community', 'has_token')},
        'relations': repository.RELATIONS,
        'licenses': [dict(item) for item in experiment_info.LICENSES],
        'version_of': {'id': previous['id'], 'doi': previous.get('doi'), 'title': previous.get('title')}
        if previous else None,
        **exports.room(planned['total_bytes'], exports.folder()),
    }


def _simulated(runs: List[Any]) -> List[int]:
    from . import demo
    return [run.run_number for run in runs if demo.record_is_simulated(run.get_software_versions())]


# ── Making a deposit ─────────────────────────────────────────────────────────

def start(selection: Any, contents: Any, form: Any, by: Optional[str] = None,
          version_of: Optional[str] = None) -> Dict[str, Any]:
    """
    Make the draft on the repository and start sending. The draft and its DOI
    are asked for here, so that a token that does not work or a description
    the repository refuses is said at once; the dataset is then written and
    sent in the background.
    """
    selection = dataset.clean_selection(selection)
    contents = dataset.clean_contents(contents)
    form = clean_form(form)
    settings = load_settings()
    planned = dataset.plan(selection, contents)
    runs = dataset.select_runs({'runs': planned['run_numbers']})
    simulated = _simulated(runs)
    if simulated and not settings['test']:
        raise DepositError(f"Run {simulated[0]} is simulated (demo or test mode): it is not measured data "
                           f"and is not deposited in a repository that gives real DOIs. Use the sandbox to "
                           f"try a deposit out.")
    space = exports.room(planned['total_bytes'], exports.folder())
    if not space['fits']:
        raise DepositError('Not enough room on the disk to write the dataset before it is sent. '
                           'Leave out the raw data, or deposit fewer runs at a time.', 507)
    previous = None
    if version_of:
        previous = get(version_of)
        if previous.get('status') != 'published' or not previous.get('record_id'):
            raise DepositError('A new version is made of a published deposit.', 409)
        if previous.get('base_url') != settings['base_url']:
            raise DepositError(f"That deposit is on {previous.get('base_url')}; the repository set now is "
                               f"{settings['base_url']}.", 409)
    repo = _repository()
    try:
        record = repo.new_version(previous['record_id']) if previous else repo.create_draft(form)
        if not record.get('id'):
            raise RepositoryError('The repository made a draft but did not say which.')
        try:
            if previous:
                repo.update_draft(record['id'], form)
            reserved = repo.reserve_doi(record['id'])
            if settings['community'] and not previous and hasattr(repo, 'request_community'):
                repo.request_community(record['id'], settings['community'])
        except BaseException:
            # A draft nobody knows about must not be left behind.
            try:
                repo.discard(record['id'])
            except Exception:
                logger.warning('The draft %s could not be removed again', record['id'])
            raise
    except RepositoryError as e:
        raise DepositError(str(e), 502)
    doi = reserved.get('doi') or record.get('doi')
    if not doi:
        try:
            repo.discard(record['id'])
        except Exception:
            pass
        raise DepositError('The repository did not reserve a DOI for the draft. Nothing was sent, and the '
                           'draft was removed again.', 502)

    identifier = secrets.token_hex(6)
    deposit = {
        'id': identifier, 'created': _now(), 'updated': _now(), 'by': by,
        'kind': settings['kind'], 'base_url': settings['base_url'], 'test': settings['test'],
        'community': settings['community'] if not previous else '',
        'record_id': record['id'], 'doi': doi, 'html_url': reserved.get('html_url') or record.get('html_url'),
        'all_versions_doi': reserved.get('all_versions_doi'),
        'status': 'building', 'error': None,
        'title': form['title'], 'form': form,
        'selection': selection, 'contents': contents,
        'runs': planned['run_numbers'], 'description': planned['description'],
        'version_of': previous['id'] if previous else None,
        'dataset_identifier': experiment_info.urn(experiment_info.mint()),
        'export_id': None, 'files': [], 'published_at': None, 'previous_dois': {},
        'publisher': form['publisher'] or _publisher_of(settings['base_url']),
        'citation': None,
    }
    with _lock:
        _save_all(_all() + [deposit])
    _build(deposit)
    return public(get(identifier))


def _publisher_of(base_url: str) -> str:
    host = (base_url.split('://', 1)[-1].split('/', 1)[0]).lower()
    return 'Zenodo' if host.endswith('zenodo.org') else host


def _meta(deposit: Dict[str, Any]) -> Dict[str, Any]:
    form = deposit['form']
    return {'identifier': deposit['dataset_identifier'], 'title': form['title'],
            'description': form['description'], 'creators': form['creators'], 'license': form['license'],
            'keywords': form['keywords'], 'doi': deposit['doi'], 'version': form['version'],
            'publisher': deposit.get('publisher') or '', 'publication_date': form['publication_date']}


def _build(deposit: Dict[str, Any]) -> None:
    """Have the dataset written; the upload follows it."""
    identifier = deposit['id']
    fmt = 'split' if len(deposit['runs']) <= SPLIT_UP_TO_RUNS else 'zip'
    try:
        export = exports.create({'runs': deposit['runs']}, deposit['contents'], fmt, False, None,
                                by=deposit.get('by'), meta=_meta(deposit), kind='deposit',
                                then=lambda state: _built(identifier, state))
    except (exports.ExportError, dataset.DatasetError) as e:
        _change(identifier, status='failed', error=str(e))
        return
    _change(identifier, status='building', export_id=export['id'], error=None, files=[])


def _built(identifier: str, export: Dict[str, Any]) -> None:
    """In the export's thread, when the dataset is written (or was not)."""
    try:
        deposit = get(identifier)
    except DepositError:
        return
    if deposit.get('status') != 'building':
        if deposit.get('status') == 'discarded':
            # Discarded while its dataset was written: the dataset goes too,
            # or it stays on the disk with nothing pointing at it.
            _drop_export({**deposit, 'export_id': export.get('id') or deposit.get('export_id')})
        return                                  # discarded meanwhile
    if export['status'] != 'done':
        _change(identifier, status='failed' if export['status'] == 'failed' else 'interrupted',
                error=export.get('error') or 'The dataset was not written.')
        return
    _change(identifier, citation=export.get('citation'))
    _start_upload(identifier)


def _start_upload(identifier: str) -> None:
    with _lock:
        if _alive(identifier):
            return
        stop = _stops[identifier] = threading.Event()
        thread = _threads[identifier] = threading.Thread(
            target=_upload, args=(identifier, stop), name=f'deposit-{identifier}', daemon=True)
        _change(identifier, status='uploading', error=None)
        thread.start()


def _loose_dir(export_id: str) -> str:
    return os.path.join(exports._job_dir(export_id), 'loose')


def _files_to_send(export: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The files of a deposit: three to read on the record's page, and the archives."""
    loose = _loose_dir(export['id'])
    os.makedirs(loose, exist_ok=True)
    tree = exports.open_tree(export)
    files = []
    try:
        for name in LOOSE_FILES:
            if not tree.exists(name):
                continue
            path = os.path.join(loose, name)
            with tree.open(name) as source, open(path, 'wb') as target:
                shutil.copyfileobj(source, target, 1024 * 1024)
            files.append({'name': name, 'path': path, 'bytes': os.path.getsize(path)})
    finally:
        tree.close()
    for output in export.get('outputs') or []:
        path = os.path.join(export['directory'], output['name'])
        files.append({'name': output['name'], 'path': path, 'bytes': os.path.getsize(path)})
    return files


def _upload(identifier: str, stop: threading.Event) -> None:
    try:
        deposit = get(identifier)
        export = exports.get(deposit['export_id'])
        repo = _repository()
        files = _files_to_send(export)
        there = {item['name']: item for item in repo.files(deposit['record_id'])}
        known = {item['name']: item for item in deposit.get('files') or []}
        state = []
        for item in files:
            before = known.get(item['name']) or {}
            remote = there.get(item['name'])
            # Arrived before: the repository has it whole, of this size, and
            # with the checksum noted when it was sent.
            arrived = bool(remote and remote['complete'] and remote['bytes'] == item['bytes']
                           and before.get('md5') and remote.get('md5') in (None, before['md5']))
            state.append({'name': item['name'], 'bytes': item['bytes'],
                          'md5': before.get('md5') if arrived else None,
                          'status': 'done' if arrived else 'waiting', 'sent': 0})
        _change(identifier, files=state)
        wanted = {item['name'] for item in files}
        for name, remote in there.items():
            # Left from an upload that broke off, or from an earlier dataset.
            if name not in wanted or not any(s['name'] == name and s['status'] == 'done' for s in state):
                repo.delete_file(deposit['record_id'], name)

        for item, entry in zip(files, state):
            if entry['status'] == 'done':
                continue
            if stop.is_set():
                raise repository.Cancelled()
            entry.update(status='sending', sent=0)
            _change(identifier, files=state)
            last = [0]

            def progress(count, entry=entry):
                entry['sent'] += count
                # Written down every 32 MB: the page asks the file, and a
                # write per piece would be most of the work.
                if entry['sent'] - last[0] >= 32 * 1024 * 1024:
                    last[0] = entry['sent']
                    _change(identifier, files=state)

            with open(item['path'], 'rb') as stream:
                sent = repo.upload(deposit['record_id'], item['name'], stream, item['bytes'],
                                   progress=progress, cancelled=stop.is_set)
            entry.update(status='done', md5=sent['md5'], sent=item['bytes'])
            _change(identifier, files=state)
        _change(identifier, _unless_discarded=True, status='draft', error=None, uploaded_at=_now())
    except repository.Cancelled:
        _mark_unsent(identifier)
        _change(identifier, _unless_discarded=True, status='interrupted', error='Stopped. Press "Go on" to send the rest.')
    except RepositoryError as e:
        _mark_unsent(identifier)
        _change(identifier, _unless_discarded=True, status='interrupted', error=str(e))
    except (DepositError, exports.ExportError) as e:
        _mark_unsent(identifier)
        _change(identifier, _unless_discarded=True, status='interrupted', error=str(e))
    except Exception as e:
        logger.exception('Deposit %s', identifier)
        try:
            _mark_unsent(identifier)
            _change(identifier, _unless_discarded=True, status='interrupted', error=f'The upload stopped on an error: {e}')
        except DepositError:
            pass


def _mark_unsent(identifier: str) -> None:
    try:
        deposit = get(identifier)
    except DepositError:
        return
    files = deposit.get('files') or []
    for entry in files:
        if entry.get('status') == 'sending':
            entry.update(status='waiting', sent=0)
    _change(identifier, files=files)


def resume(identifier: Any) -> Dict[str, Any]:
    """Go on with a deposit that stopped: write the dataset again if it is gone, send what is missing."""
    deposit = get(identifier)
    if deposit['status'] not in ('interrupted', 'failed'):
        raise DepositError('This deposit is not waiting to be gone on with.', 409)
    repo = _repository()
    try:
        if repo.draft(deposit['record_id']) is None:
            raise DepositError('The draft is no longer on the repository: it was removed there. '
                               'Remove this deposit here and start a new one.', 409)
    except RepositoryError as e:
        raise DepositError(str(e), 502)
    export = None
    if deposit.get('export_id'):
        try:
            export = exports.get(deposit['export_id'])
            if export['status'] != 'done':
                export = None
            else:
                exports.open_tree(export).close()
        except exports.ExportError:
            export = None
    if export is None:
        if deposit.get('export_id'):
            try:
                exports.delete(deposit['export_id'])
            except exports.ExportError:
                pass
        _build(deposit)
    else:
        _start_upload(deposit['id'])
    return public(get(deposit['id']))


def stop(identifier: Any) -> Dict[str, Any]:
    deposit = get(identifier)
    if deposit['status'] not in WORKING:
        raise DepositError('Nothing is being sent for this deposit.', 409)
    if deposit['status'] == 'building' and deposit.get('export_id'):
        try:
            exports.cancel(deposit['export_id'])
        except exports.ExportError:
            pass
    event = _stops.get(deposit['id'])
    if event is not None:
        event.set()
    thread = _threads.get(deposit['id'])
    if thread is not None:
        thread.join(timeout=10)
    return public(get(deposit['id']))


# ── Publishing, and the DOI on the runs ──────────────────────────────────────

CONFIRMATION = 'publish'


def publish(identifier: Any, confirmation: Any) -> Dict[str, Any]:
    """
    Publish the draft. Only when asked by a person who was told what it
    means: the request must carry confirm = "publish".
    """
    deposit = get(identifier)
    if confirmation != CONFIRMATION:
        raise DepositError('Publishing cannot be undone: the record and its files stay public for good. '
                           'Confirm it to go on.', 428)
    if deposit['status'] != 'draft':
        raise DepositError('Only a draft with all its files sent can be published.', 409)
    repo = _repository()
    try:
        there = {item['name'] for item in repo.files(deposit['record_id']) if item['complete']}
        missing = [f['name'] for f in deposit.get('files') or [] if f['name'] not in there]
        if missing:
            raise DepositError(f"The repository does not have {missing[0]} (and {len(missing) - 1} more): "
                               f"it was removed there. Nothing was published.", 409)
        result = repo.publish(deposit['record_id'], through_community=bool(deposit.get('community')))
    except RepositoryError as e:
        raise DepositError(str(e), 502)
    if result.get('submitted') and not result.get('published'):
        return public(_change(deposit['id'], status='submitted', submitted_at=_now(),
                              html_url=result.get('html_url') or deposit.get('html_url')))
    return public(_published(deposit, result))


def _published(deposit: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
    doi = record.get('doi') or deposit['doi']
    previous = write_back(deposit['runs'], doi)
    changed = _change(deposit['id'], status='published', published_at=_now(), doi=doi,
                      html_url=record.get('html_url') or deposit.get('html_url'),
                      all_versions_doi=record.get('all_versions_doi') or deposit.get('all_versions_doi'),
                      previous_dois=previous, error=None)
    # Its metadata.json cites the deposit, which had to be marked published first.
    _sync_runs(deposit['runs'])
    _drop_export(deposit)
    return changed


def _drop_export(deposit: Dict[str, Any]) -> None:
    """The dataset written for a deposit, once it is no longer needed to go on."""
    if deposit.get('export_id'):
        try:
            exports.delete(deposit['export_id'])
        except exports.ExportError:
            pass


def _metadata_lock():
    try:
        from ..routes.experiment import _metadata_lock as lock
        return lock
    except Exception:
        return threading.Lock()


def write_back(run_numbers: List[int], doi: Optional[str], only_if: Optional[str] = None) -> Dict[str, Any]:
    """
    Record a DOI on runs (or take it off, with None), in the database. Returns
    what each run had before. only_if: change only the runs whose DOI is this.
    """
    from app import db
    from ..models.run_metadata import RunMetadata
    previous: Dict[str, Any] = {}
    with _metadata_lock():
        db.session.expire_all()
        for number in run_numbers:
            run = RunMetadata.query.filter_by(run_number=number).first()
            if run is None or (only_if is not None and run.doi != only_if):
                continue
            previous[str(number)] = run.doi
            run.doi = doi
        db.session.commit()
    return previous


def _sync_runs(run_numbers: List[int]) -> None:
    from ..models.run_metadata import RunMetadata
    from .run_metadata_snapshot import sync_run_metadata_file
    from . import run_data
    for number in run_numbers:
        run = RunMetadata.query.filter_by(run_number=number).first()
        if run is not None and os.path.isdir(run_data.run_dir(number)):
            sync_run_metadata_file(run)


def refresh(identifier: Any) -> Dict[str, Any]:
    """Ask the repository what became of a draft: published there, still a draft, or removed."""
    deposit = get(identifier)
    if deposit['status'] not in ('draft', 'submitted', 'interrupted'):
        return public(deposit)
    repo = _repository()
    try:
        record = repo.published(deposit['record_id'])
        if record is not None:
            return public(_published(deposit, record))
        if repo.draft(deposit['record_id']) is None:
            _drop_export(deposit)
            return public(_change(deposit['id'], status='discarded',
                                  error='The draft was removed on the repository.'))
    except RepositoryError as e:
        raise DepositError(str(e), 502)
    return public(_change(deposit['id'], checked_at=_now()))


def discard(identifier: Any) -> Dict[str, Any]:
    """Remove the draft from the repository. A published record cannot be removed."""
    deposit = get(identifier)
    if deposit['status'] == 'published':
        raise DepositError('A published record cannot be removed, here or on the repository.', 409)
    if deposit['status'] == 'submitted':
        raise DepositError('This deposit is with the curators of its community: withdraw it on the repository.', 409)
    if deposit['status'] in WORKING:
        stop(deposit['id'])
    if deposit['status'] != 'discarded':
        try:
            _repository().discard(deposit['record_id'])
        except RepositoryError as e:
            raise DepositError(str(e), 502)
    _drop_export(deposit)
    return public(_change(deposit['id'], status='discarded', error=None))


def remove(identifier: Any) -> None:
    """
    Take a deposit off the list here. A discarded one; or one published on a
    test repository, whose DOI means nothing — it is then taken off the runs
    again. A record with a real DOI stays on the list: it is the proof of
    where the DOI on the runs came from.
    """
    deposit = get(identifier)
    if deposit['status'] == 'published':
        if not deposit.get('test'):
            raise DepositError('This deposit is published with a real DOI. It stays on the list.', 409)
        previous = deposit.get('previous_dois') or {}
        for number in deposit.get('runs') or []:
            write_back([number], previous.get(str(number)), only_if=deposit['doi'])
    elif deposit['status'] != 'discarded':
        raise DepositError('Remove the draft from the repository first ("Discard the draft").', 409)
    with _lock:
        _save_all([item for item in _all() if item['id'] != deposit['id']])
    if deposit['status'] == 'published':
        _sync_runs(deposit.get('runs') or [])
    _drop_export(deposit)
