"""
The support bundle — one file to send when help is needed.

A zip an administrator downloads from the System page, or makes from a terminal
when the server will not start (`standalone.py support-bundle`):

    README.txt                  what is in it, what was left out and why
    manifest.json               the same, for a program
    diagnostics.json / .txt     the System page (services/diagnostics.py)
    server.log                  the end of the server log, size-capped
    conf/<file>                 the experiment's settings files, cleaned
    installation/<file>         the installation's settings files, cleaned
    audit-experiment.jsonl      the last entries of the audit trail
    audit-installation.jsonl
    packages.txt                the Python packages installed, with versions
    system.json                 the operating system, Python, the environment

Never in it: run data, the run database, the accounts database, backups, the
session key, the setup code, the control token. Every secret is removed from
what is in it — services/redaction.py says how, and is closed by default: a
settings file it does not know is left out and named in the README.

Standard library only, as redaction.py and the offline part of diagnostics.py:
this has to work in an environment where Flask does not import.
"""

import io
import json
import os
import platform
import sys
import time
import zipfile
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import redaction

MAX_LOG_BYTES = 2 * 1024 * 1024
MAX_SETTINGS_BYTES = 1024 * 1024
AUDIT_ENTRIES = 500
# Where the audit trail keeps its files (services/audit.py).
_AUDIT_EXPERIMENT = os.path.join('conf', 'audit.jsonl')
_AUDIT_INSTALLATION = 'audit.jsonl'

# What the page says before the download, and the README after it.
CONTENTS = (
    ('diagnostics.json, diagnostics.txt', 'Everything the System page shows, for administrators.'),
    ('server.log', f'The last {MAX_LOG_BYTES // (1024 * 1024)} MB of the server log, with tokens and '
                   'passwords taken out of its lines.'),
    ('conf/', 'The settings files of this experiment, without passwords, tokens, bot keys or webhook '
              'addresses. They name the boards, their addresses and registers, the people of the '
              'experiment and who may open it.'),
    ('installation/', "The installation's settings: its name and modules, and the list of experiments "
                      'with their folders.'),
    ('audit-experiment.jsonl, audit-installation.jsonl',
     f'The last {AUDIT_ENTRIES} entries of each audit trail: who did what, with account names and '
     'the addresses they came from.'),
    ('packages.txt', 'The Python packages installed, with their versions.'),
    ('system.json', "The operating system, the Python version and the server's own environment variables."),
)
NEVER = (
    'Run data, spectra and the run database (run names, notes, the logbook).',
    'The accounts: no password, no password hash, no API token or its hash.',
    'The key that signs the sessions, the setup code and the control token.',
    'Backups, and the store of rates and trends.',
    'Any settings file this version of WebDAQ does not know: it is named in the README, not included.',
)


def _installation_dir() -> Optional[str]:
    try:
        from ..utils import instance
        return instance.instance_dir()
    except Exception:
        return None


def _read_json(path: str) -> Tuple[Any, Optional[str]]:
    """(content, None) or (None, why it cannot go in)."""
    try:
        if os.path.getsize(path) > MAX_SETTINGS_BYTES:
            return None, f'larger than {MAX_SETTINGS_BYTES // 1024} kB'
        with open(path, 'r', encoding='utf-8-sig') as f:
            return json.load(f), None
    except OSError as e:
        return None, f'could not be read ({e.strerror or e})'
    except ValueError as e:
        # Unparsed text cannot be cleaned by key, so it stays out; that the
        # file is damaged is said, because it is likely the problem.
        return None, f'is not valid JSON ({e}): left out, and worth looking at'


def _settings_files(area: str, folder: Optional[str]) -> List[Tuple[str, str, Any]]:
    """(name, path, policy) of every plain file directly in a folder."""
    if not folder or not os.path.isdir(folder):
        return []
    out = []
    for name in sorted(os.listdir(folder)):
        path = os.path.join(folder, name)
        if os.path.isfile(path):
            out.append((name, path, redaction.policy_for(area, name)))
        elif os.path.isdir(path):
            out.append((name + '/', path, redaction.Never('a folder: left out')))
    return out


def plan(directory: str = '.') -> Dict[str, Any]:
    """Which settings files a bundle made now would hold and which it would
    leave out: what the page shows before the download. Reads no content."""
    included, left_out = [], []
    for area, prefix, folder in (('experiment', 'conf/', os.path.join(directory, 'conf')),
                                 ('installation', 'installation/', _installation_dir())):
        for name, _path, policy in _settings_files(area, folder):
            if redaction.included(policy):
                included.append(prefix + name)
            else:
                left_out.append({'file': prefix + name, 'why': str(policy)})
    return {'contents': [{'name': name, 'what': what} for name, what in CONTENTS],
            'never': list(NEVER), 'settings_files': included, 'left_out': left_out,
            'max_log_bytes': MAX_LOG_BYTES, 'audit_entries': AUDIT_ENTRIES}


def _tail_lines(path: str, count: int) -> List[str]:
    try:
        size = os.path.getsize(path)
        with open(path, 'rb') as f:
            f.seek(max(0, size - 4 * 1024 * 1024))
            text = f.read().decode('utf-8', 'replace')
    except OSError:
        return []
    return [line for line in text.splitlines() if line.strip()][-count:]


def _known_secrets(scrubber: redaction.Scrubber, directory: str) -> None:
    """Teach the scrubber every secret of this installation before a single
    line is written: what the settings files hold under a secret key, and the
    files that are nothing but a secret."""
    for area, folder in (('experiment', os.path.join(directory, 'conf')),
                         ('installation', _installation_dir())):
        for name, path, policy in _settings_files(area, folder):
            if name.endswith('.json'):
                content, _problem = _read_json(path)
                if content is not None:
                    scrubber.learn(redaction.secrets_in(content, redaction.plain_keys(name)))
            elif name.endswith(('.key', '.code', '.token')):
                try:
                    with open(path, 'r', encoding='utf-8', errors='replace') as f:
                        scrubber.learn(f.read(4096))
                except OSError:
                    pass
    for name in ('SECRET_KEY', 'JWT_SECRET_KEY'):
        scrubber.learn(os.environ.get(name) or '')


def scrubber_for(directory: str = '.') -> redaction.Scrubber:
    """A scrubber that knows the secrets of this experiment and installation."""
    scrubber = redaction.Scrubber()
    _known_secrets(scrubber, directory)
    return scrubber


def packages() -> str:
    """What `pip freeze` would say, without starting pip."""
    try:
        from importlib import metadata
        found = sorted({f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions()
                        if d.metadata['Name']}, key=str.lower)
        return '\n'.join(found) + '\n'
    except Exception as e:
        return f'The installed packages could not be listed: {e}\n'


def system(scrubber: redaction.Scrubber) -> Dict[str, Any]:
    environment = {}
    for name, value in sorted(os.environ.items()):
        if name.startswith(('WEBDAQ_', 'LUNA_')) or name in ('TEST_FLAG', 'DATABASE_URL', 'RUREADER_BIN',
                                                                'CONDA_DEFAULT_ENV', 'VIRTUAL_ENV'):
            environment[name] = redaction.REMOVED if redaction.is_secret_key(name) else scrubber.text(value)
    return {
        'system': platform.system(), 'release': platform.release(), 'version': platform.version(),
        'platform': platform.platform(), 'machine': platform.machine(),
        'python': sys.version, 'executable': sys.executable, 'utf8_mode': bool(sys.flags.utf8_mode),
        'filesystem_encoding': sys.getfilesystemencoding(), 'processors': os.cpu_count(),
        'working_directory': os.getcwd(), 'environment': environment,
    }


def _readme(manifest: Dict[str, Any]) -> str:
    lines = ['WebDAQ support bundle', '=====================', '',
             f"Made {manifest['made_at']} for the experiment \"{manifest['experiment']}\".",
             'Made by the running server.' if manifest['live'] else
             'Made from a terminal, without the running server.', '',
             'Send this one file to whoever is helping you. Read it first if you wish:',
             'it is a plain zip of text files.', '', 'What is in it', '-------------']
    lines += [f'  {name}\n      {what}' for name, what in CONTENTS]
    lines += ['', 'What is never in it', '-------------------'] + [f'  - {text}' for text in NEVER]
    lines += ['', 'Settings files included (secrets replaced by "[removed]")',
              '---------------------------------------------------------']
    lines += [f'  {name}' for name in manifest['settings_files']] or ['  none']
    lines += ['', 'Left out', '--------']
    lines += [f"  {entry['file']}: {entry['why']}" for entry in manifest['left_out']] or ['  nothing']
    return '\n'.join(lines) + '\n'


def build(target, directory: str = '.', report: Optional[Dict[str, Any]] = None,
          live: bool = True, log_file: Optional[str] = None) -> Dict[str, Any]:
    """Write the bundle to `target` (a path or a binary file object) and
    return its manifest. `report`: the diagnostics to put in it; made here,
    without the running server, when there is none."""
    from . import diagnostics

    scrubber = scrubber_for(directory)
    if report is None:
        report = diagnostics.build(directory, live=False, scrub=scrubber.text)

    def text_of(value: Any) -> str:
        return json.dumps(scrubber.value(value), indent=2, ensure_ascii=False, default=str) + '\n'

    members: Dict[str, str] = {}
    included: List[str] = []
    left_out: List[Dict[str, str]] = []

    for area, prefix, folder in (('experiment', 'conf/', os.path.join(directory, 'conf')),
                                 ('installation', 'installation/', _installation_dir())):
        for name, path, policy in _settings_files(area, folder):
            if not redaction.included(policy):
                left_out.append({'file': prefix + name, 'why': str(policy)})
                continue
            content, problem = _read_json(path)
            if problem:
                left_out.append({'file': prefix + name, 'why': problem})
                continue
            cleaned = scrubber.value(content, redaction.only_keys(policy), redaction.plain_keys(name))
            members[prefix + name] = json.dumps(cleaned, indent=2, ensure_ascii=False, default=str) + '\n'
            included.append(prefix + name)

    # The report as an administrator sees it; its texts scrubbed once more,
    # because a path or an error message can carry what a log line can.
    members['diagnostics.json'] = text_of(report)
    members['diagnostics.txt'] = scrubber.text(diagnostics.as_text(report))

    log_text, log_size = diagnostics.read_log_tail(log_file, MAX_LOG_BYTES)
    if log_text is None:
        left_out.append({'file': 'server.log', 'why': 'this server writes no log file that could be read'})
    else:
        head = (f'[The last {MAX_LOG_BYTES} bytes of {log_size}.]\n' if log_size > MAX_LOG_BYTES else '')
        members['server.log'] = head + '\n'.join(scrubber.text(line) for line in log_text.splitlines()) + '\n'

    for member, path in (('audit-experiment.jsonl', os.path.join(directory, _AUDIT_EXPERIMENT)),
                         ('audit-installation.jsonl',
                          os.path.join(_installation_dir() or '', _AUDIT_INSTALLATION))):
        lines = []
        for line in _tail_lines(path, AUDIT_ENTRIES):
            try:
                lines.append(json.dumps(scrubber.value(json.loads(line)), ensure_ascii=False, default=str))
            except ValueError:
                continue                # a torn line: nothing that can be cleaned by key
        if lines:
            members[member] = '\n'.join(lines) + '\n'

    members['packages.txt'] = packages()
    members['system.json'] = text_of(system(scrubber))

    manifest = {
        'made_at': datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z'),
        'experiment': scrubber.text(os.path.basename(os.path.abspath(directory))),
        'live': bool(live), 'webdaq_version': diagnostics.webdaq_version(live),
        'settings_files': included, 'left_out': left_out,
    }
    members['README.txt'] = _readme(manifest)
    manifest['files'] = sorted(list(members) + ['manifest.json'])
    members['manifest.json'] = json.dumps(manifest, indent=2, ensure_ascii=False) + '\n'

    stamp = time.localtime()[:6]
    with zipfile.ZipFile(target, 'w', zipfile.ZIP_DEFLATED) as archive:
        for name in sorted(members):
            # The last line of defence: whatever a member is, a known secret
            # does not go into the file.
            info = zipfile.ZipInfo(name, stamp)
            # A ZipInfo of its own is stored, not compressed, unless it says so.
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o644 << 16
            archive.writestr(info, scrubber.known_only(members[name]).encode('utf-8'))
    return manifest


def build_bytes(**kwargs) -> Tuple[bytes, Dict[str, Any]]:
    buffer = io.BytesIO()
    manifest = build(buffer, **kwargs)
    return buffer.getvalue(), manifest


def file_name(experiment: str = '') -> str:
    safe = ''.join(c if c.isalnum() or c in '-_' else '-' for c in experiment)[:40].strip('-')
    return f"webdaq-support-{safe + '-' if safe else ''}{time.strftime('%Y%m%d-%H%M%S')}.zip"
