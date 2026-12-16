"""
What a laboratory sets once for its installation, rather than per experiment.

    name      what the pages call the program (the browser tab, the header,
              the sign-off of a drafted logbook entry, a test notification)
    organisation
              the laboratory or institute, where it wants to be named: under
              the name on the login page, and as the publisher of a run that
              is packaged for a repository (services/ro_crate.py)
    accent    the colour of links, buttons and the logo mark ('#rrggbb'), or
              '' for the built-in one
    logo      an image shown next to the name (site-logo.<type>, next to
              site.json; see save_logo)
    symbol    the mark next to the name where no logo was uploaded: one of
              SYMBOLS, drawn by the pages (frontend/src/lib/site-symbols.ts)
    time_zone, date_format
              how the pages show dates and times: the time zone ('browser':
              each person's own; 'UTC'; or one zone for everybody, such as
              'Europe/Rome') and the order of a date ('browser', 'iso', 'dmy',
              'mdy'). Only how they are shown: what is stored and exported
              does not depend on it (utils/times.py)
    modules   which optional parts this laboratory uses; one that is switched
              off is not offered anywhere in the pages
    registration
              whether people may make their own account on the login page:
              'off', 'approval' (it waits for an administrator, who gives it a
              role; the default) or 'open' (a viewer at once)
    update_check, update_repository
              whether the server asks GitHub once a day for the latest release,
              and of which repository (services/updates.py)

Kept in the installation's own directory (site.json, next to the accounts —
app/utils/instance.py) and edited by an administrator under Settings →
Installation.

The same directory holds the **experiment template**: copies of the settings
files a new measurement directory should start with (the current module and its
address, the monitoring server, the run parameters, the logbook's entry types, the ELOG server, the
notification channels). A laboratory configures one experiment the way its
set-up is, saves it as the template, and every experiment started after that
begins there instead of from the built-in defaults — which are deliberately
empty: no address of anybody's instrument is built into the program.
"""

import json
import logging
import os
import re
import shutil
import tempfile
import threading
from typing import Any, Dict, List

from ..utils import instance
from ..utils.files import replace as replace_file

logger = logging.getLogger(__name__)

# What the program is called until a laboratory gives its installation a name.
DEFAULT_NAME = 'WebDAQ'

DATE_FORMATS = ('browser', 'iso', 'dmy', 'mdy')

# The marks the pages can draw next to the name; the first is the default.
SYMBOLS = ('activity', 'moon-star', 'moon', 'star', 'sparkles', 'sun', 'atom', 'orbit',
           'radiation', 'telescope', 'satellite', 'waves', 'zap', 'flask')
_ACCENT = re.compile(r'#[0-9a-fA-F]{6}')
_TIME_ZONE = re.compile(r'[A-Za-z][A-Za-z0-9_+-]*(?:/[A-Za-z0-9_+-]+){0,2}')

# The logo: small, and only what a browser draws without running anything.
LOGO_MAX_BYTES = 512 * 1024
LOGO_TYPES = {'png': 'image/png', 'jpg': 'image/jpeg', 'gif': 'image/gif', 'webp': 'image/webp',
              'svg': 'image/svg+xml'}
# Where releases are looked for (services/updates.py); a fork names its own.
DEFAULT_UPDATE_REPOSITORY = 'skowrons94/WebDAQ'

# key: (label, what switching it off removes). The order is the page's.
MODULES: Dict[str, Dict[str, str]] = {
    'monitoring': {'label': 'Monitoring (trends, Grafana)',
                   'description': 'The Stats page, metrics recorded with a run, Grafana alerts'},
    'elog': {'label': 'Logbook server (ELOG)',
             'description': 'Posting run entries to a PSI ELOG logbook'},
    'sis3316': {'label': 'Struck SIS3316 boards',
                'description': 'Adding and configuring SIS3316 digitizers next to the CAEN ones'},
    'coincidences': {'label': 'Online coincidences',
                     'description': 'Coincidence gates and their spectra'},
    'analysis': {'label': 'Analysis',
                 'description': 'Near-line analysis workflows over converted runs'},
    'tuner': {'label': 'Tuner',
              'description': 'Guided tuning of the digitizer parameters'},
}

# What a new experiment can start from. Not the board list or the run number
# (settings.json), not what belongs to one experiment's history (the alert
# log, the dashboard layout, the calibrations).
TEMPLATE_FILES = (
    'current.json', 'tetram.json', 'rbd9103.json', 'stats.json', 'run_fields.json',
    'logbook.json',
    'elog_settings.json', 'grafana_settings.json', 'telegram_settings.json', 'zulip_settings.json',
    'alerts.json',
)
# Template files that can hold a password, token or API key.
SECRET_FILES = frozenset({'elog_settings.json', 'grafana_settings.json', 'telegram_settings.json',
                          'zulip_settings.json'})

_lock = threading.Lock()


class SiteError(ValueError):
    """A refusal with a message meant for the person at the screen."""


def _path() -> str:
    return os.path.join(instance.instance_dir(), 'site.json')


def template_dir() -> str:
    return os.path.join(instance.instance_dir(), 'experiment-template')


# owner/name as GitHub allows them: it becomes part of an address.
_REPOSITORY = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})/[A-Za-z0-9_.-]{1,100}')


def _clean(raw: Any) -> Dict[str, Any]:
    raw = raw if isinstance(raw, dict) else {}
    name = raw.get('name', DEFAULT_NAME)
    if not isinstance(name, str):
        raise SiteError('The name is text.')
    name = ' '.join(name.split())
    if not 1 <= len(name) <= 40:
        raise SiteError('The name is 1 to 40 characters.')
    given = raw.get('modules', {})
    if not isinstance(given, dict):
        raise SiteError('modules is an object of name and true/false.')
    unknown = sorted(set(given) - set(MODULES))
    if unknown:
        raise SiteError(f"Not a module: {', '.join(unknown)}.")
    modules = {}
    for key in MODULES:
        value = given.get(key, True)
        if not isinstance(value, bool):
            raise SiteError(f'{key} is true or false.')
        modules[key] = value
    update_check = raw.get('update_check', True)
    if not isinstance(update_check, bool):
        raise SiteError('update_check is true or false.')
    repository = raw.get('update_repository', DEFAULT_UPDATE_REPOSITORY)
    if not isinstance(repository, str) or not _REPOSITORY.fullmatch(repository.strip()):
        raise SiteError('The repository is written owner/name, as on GitHub (skowrons94/WebDAQ).')
    organisation = raw.get('organisation', '')
    if not isinstance(organisation, str):
        raise SiteError('The organisation is text.')
    organisation = ' '.join(organisation.split())
    if len(organisation) > 100:
        raise SiteError('The organisation is at most 100 characters.')
    registration = raw.get('registration', 'approval')
    if registration not in ('off', 'approval', 'open'):
        raise SiteError('registration is off, approval or open.')
    accent = raw.get('accent', '')
    if not isinstance(accent, str) or (accent.strip() and not _ACCENT.fullmatch(accent.strip())):
        raise SiteError('The accent colour is written #rrggbb (for example #b4235a), or left empty.')
    symbol = raw.get('symbol', SYMBOLS[0])
    if symbol not in SYMBOLS:
        raise SiteError(f"The symbol is one of {', '.join(SYMBOLS)}.")
    return {'name': name, 'modules': modules, 'symbol': symbol,
            'update_check': update_check, 'update_repository': repository.strip(),
            'organisation': organisation, 'accent': accent.strip().lower(),
            'registration': registration,
            'time_zone': clean_time_zone(raw.get('time_zone', 'browser')),
            'date_format': _date_format(raw.get('date_format', 'browser'))}


def _date_format(value: Any) -> str:
    if value not in DATE_FORMATS:
        raise SiteError(f"The date format is one of: {', '.join(DATE_FORMATS)}.")
    return value


def clean_time_zone(value: Any) -> str:
    """'browser', 'UTC', or the name of a time zone (Europe/Rome) this computer knows."""
    if not isinstance(value, str) or not value.strip():
        raise SiteError('The time zone is "browser", "UTC" or a name such as Europe/Rome.')
    value = value.strip()
    if value.lower() == 'browser':
        return 'browser'
    if value.upper() == 'UTC':
        return 'UTC'
    if len(value) > 64 or not _TIME_ZONE.fullmatch(value):
        raise SiteError(f'"{value[:64]}" is not the name of a time zone: write it as Europe/Rome.')
    try:
        from zoneinfo import ZoneInfo
        ZoneInfo(value)
    except ImportError:
        pass                         # no time zone data in this Python: the browser has its own
    except Exception:
        # Windows without the tzdata package knows no zone at all: the name
        # is for the browsers, which do, so a well-formed one is accepted.
        try:
            import zoneinfo
            known = zoneinfo.available_timezones()
        except Exception:
            known = set()
        if known:
            raise SiteError(f'"{value}" is not a time zone this computer knows: write it as Europe/Rome.')
    return value


def load() -> Dict[str, Any]:
    """The installation's settings; everything on, under the default name, where none were made."""
    try:
        with open(_path(), 'r', encoding='utf-8') as f:
            stored = json.load(f)
        # Tolerant on reading: a module added by a later version is on, one
        # this version does not know is ignored.
        if isinstance(stored, dict) and isinstance(stored.get('modules'), dict):
            stored['modules'] = {k: v for k, v in stored['modules'].items()
                                 if k in MODULES and isinstance(v, bool)}
        if isinstance(stored, dict):
            # Likewise: a value edited into nonsense is the default, not a
            # reason to lose the name and the modules.
            if not isinstance(stored.get('update_check', True), bool):
                del stored['update_check']
            repository = stored.get('update_repository')
            if repository is not None and not (isinstance(repository, str)
                                               and _REPOSITORY.fullmatch(repository.strip())):
                del stored['update_repository']
            for key, check in (('organisation', lambda v: isinstance(v, str) and len(v) <= 100),
                               ('accent', lambda v: isinstance(v, str) and (not v or _ACCENT.fullmatch(v))),
                               ('date_format', lambda v: v in DATE_FORMATS),
                               ('symbol', lambda v: isinstance(v, str) and v in SYMBOLS),
                               ('registration', lambda v: v in ('off', 'approval', 'open')),
                               ('time_zone', lambda v: isinstance(v, str) and bool(_TIME_ZONE.fullmatch(v)))):
                if key in stored and not check(stored[key]):
                    del stored[key]
        return _clean(stored)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as e:
        logger.error(f'{_path()} could not be used ({e}); using the default installation settings')
    return _clean({})


def save(raw: Any) -> Dict[str, Any]:
    """Change what is given (name, some modules); the rest stays."""
    if not isinstance(raw, dict):
        raise SiteError('The installation settings are an object.')
    with _lock:
        current = load()
        merged = {'name': raw.get('name', current['name']),
                  'modules': {**current['modules'], **(raw.get('modules') if isinstance(raw.get('modules'), dict) else {})}}
        if 'modules' in raw and not isinstance(raw['modules'], dict):
            raise SiteError('modules is an object of name and true/false.')
        for key in ('update_check', 'update_repository', 'organisation', 'accent', 'symbol', 'time_zone',
                    'date_format', 'registration'):
            merged[key] = raw.get(key, current[key])
        settings = _clean(merged)
        _write_json(_path(), settings)
    return settings


def _write_json(path: str, content: Any) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix='.site.', suffix='.tmp', dir=os.path.dirname(path))
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(content, f, indent=4, ensure_ascii=False)
            f.write('\n')
        replace_file(temp, path)
    finally:
        if os.path.exists(temp):
            os.unlink(temp)


def name() -> str:
    """What this installation is called, for a text that goes out of it."""
    try:
        return load()['name']
    except Exception:
        return DEFAULT_NAME


def public() -> Dict[str, Any]:
    """What everybody may know, signed in or not: the login page shows it."""
    settings = load()
    return {'name': settings['name'], 'modules': settings['modules'],
            'organisation': settings['organisation'], 'accent': settings['accent'],
            'symbol': settings['symbol'], 'registration': settings['registration'],
            'time_zone': settings['time_zone'], 'date_format': settings['date_format'],
            'logo': logo_address()}


def describe() -> Dict[str, Any]:
    """For the pages: the settings, and what each module is."""
    settings = load()
    return {**settings,
            'logo': logo_address(),
            'logo_max_bytes': LOGO_MAX_BYTES,
            'date_formats': list(DATE_FORMATS),
            'symbols': list(SYMBOLS),
            'available_modules': [{'key': key, **info} for key, info in MODULES.items()],
            'template': template_files()}


# ── The logo ─────────────────────────────────────────────────────────────────
#
# One image file next to site.json, named by what it is: site-logo.png, .jpg,
# .gif, .webp or .svg. It is served without a session (the login page shows
# it), so what may be stored is decided here, by the file's content and not by
# the name or type the browser sent:
#
# * at most LOGO_MAX_BYTES;
# * PNG, JPEG, GIF, WebP by their first bytes;
# * SVG only when it is nothing but a drawing. An SVG is a program as far as a
#   browser is concerned (scripts, event handlers, links, other documents
#   pulled in). Cleaning one up reliably is a library's job, so nothing is
#   repaired: an SVG that uses anything outside the short list below is
#   refused with the reason, and a drawing program's "plain SVG" export, or a
#   PNG, is asked for instead. The route also serves it with a policy that
#   lets a browser run nothing from it (routes/site.py).

_SVG_ELEMENTS = frozenset({
    'svg', 'g', 'path', 'rect', 'circle', 'ellipse', 'line', 'polyline', 'polygon', 'text', 'tspan',
    'defs', 'lineargradient', 'radialgradient', 'stop', 'clippath', 'mask', 'title', 'desc', 'symbol', 'use',
})
_SVG_ATTRIBUTES = frozenset({
    'id', 'class', 'd', 'x', 'y', 'x1', 'y1', 'x2', 'y2', 'cx', 'cy', 'r', 'rx', 'ry', 'fx', 'fy', 'dx', 'dy',
    'width', 'height', 'viewbox', 'preserveaspectratio', 'points', 'transform', 'gradienttransform',
    'gradientunits', 'spreadmethod', 'offset', 'fill', 'fill-opacity', 'fill-rule', 'clip-rule', 'clip-path',
    'clippathunits', 'mask', 'maskunits', 'opacity', 'stroke', 'stroke-width', 'stroke-opacity',
    'stroke-linecap', 'stroke-linejoin', 'stroke-miterlimit', 'stroke-dasharray', 'stroke-dashoffset',
    'stop-color', 'stop-opacity', 'font-family', 'font-size', 'font-weight', 'font-style', 'text-anchor',
    'dominant-baseline', 'letter-spacing', 'version', 'href', 'color', 'display', 'visibility', 'role',
    'aria-label', 'aria-hidden', 'xml:space', 'baseprofile', 'paint-order', 'vector-effect',
})
_SVG_NAMESPACE = 'http://www.w3.org/2000/svg'
_XLINK_NAMESPACE = 'http://www.w3.org/1999/xlink'
_XML_NAMESPACE = 'http://www.w3.org/XML/1998/namespace'


def _check_svg(data: bytes) -> None:
    """Refuse an SVG that is more than a drawing; see the comment above."""
    refused = 'This SVG cannot be used as it is: '
    advice = ' Export it as a plain SVG without scripts, styles, links and embedded images, or use a PNG.'
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        raise SiteError(refused + 'it is not written in UTF-8.' + advice)
    lowered = text.lower()
    # Before any parser sees it: entity definitions are how an XML file is
    # made to expand without end or to read other files.
    if '<!doctype' in lowered or '<!entity' in lowered or '<?xml-stylesheet' in lowered:
        raise SiteError(refused + 'it has a document type or a stylesheet instruction.' + advice)
    import xml.etree.ElementTree as ElementTree
    try:
        root = ElementTree.fromstring(text)
    except ElementTree.ParseError as e:
        raise SiteError(f'{refused}it is not well-formed ({e}).')

    def split(tag: str):
        return (tag[1:].split('}', 1) if tag.startswith('{') else ['', tag])

    if split(root.tag) != [_SVG_NAMESPACE, 'svg']:
        raise SiteError(refused + 'it does not start with an <svg> element of the SVG namespace.')
    count = 0
    for element in root.iter():
        count += 1
        if count > 5000:
            raise SiteError(refused + 'it has more than 5000 elements.' + advice)
        if not isinstance(element.tag, str):
            continue                 # a comment
        namespace, name = split(element.tag)
        if namespace != _SVG_NAMESPACE or name.lower() not in _SVG_ELEMENTS:
            raise SiteError(f'{refused}it uses <{name}>, which a logo here may not.{advice}')
        for attribute, value in element.attrib.items():
            attribute_namespace, attribute_name = split(attribute)
            if attribute_namespace == _XML_NAMESPACE:
                attribute_name = 'xml:' + attribute_name
            elif attribute_namespace not in ('', _XLINK_NAMESPACE):
                raise SiteError(f'{refused}it has attributes of another format ({attribute_name}).{advice}')
            attribute_name = attribute_name.lower()
            if attribute_name not in _SVG_ATTRIBUTES:
                # Among others every on… handler, and style (which can load
                # things by url()).
                raise SiteError(f'{refused}it uses the attribute "{attribute_name}" on <{name}>.{advice}')
            compact = ''.join(value.split()).lower()
            if attribute_name == 'href':
                # Only to something in the same drawing.
                if not re.fullmatch(r'#[a-z0-9_.:-]+', compact):
                    raise SiteError(f'{refused}it refers to something outside itself.{advice}')
            elif 'url(' in compact:
                if not re.fullmatch(r'url\(["\']?#[a-z0-9_.:-]+["\']?\)', compact):
                    raise SiteError(f'{refused}it refers to something outside itself.{advice}')
            elif any(bad in compact for bad in ('javascript:', 'data:', 'expression(', '<', '&#')):
                raise SiteError(f'{refused}the attribute "{attribute_name}" holds something that is not a value.{advice}')


def _logo_kind(data: bytes) -> str:
    """Which of LOGO_TYPES these bytes are, by what they start with."""
    if data.startswith(b'\x89PNG\r\n\x1a\n'):
        return 'png'
    if data.startswith(b'\xff\xd8\xff'):
        return 'jpg'
    if data[:6] in (b'GIF87a', b'GIF89a'):
        return 'gif'
    if data[:4] == b'RIFF' and data[8:12] == b'WEBP':
        return 'webp'
    head = data[:2048].lstrip(b'\xef\xbb\xbf \t\r\n').lower()
    if head.startswith(b'<svg') or head.startswith(b'<?xml') or head.startswith(b'<!--'):
        _check_svg(data)
        return 'svg'
    raise SiteError('The logo is a PNG, JPEG, GIF, WebP or SVG image.')


def logo_file():
    """(path, kind) of the stored logo, or (None, None)."""
    home = instance.instance_dir()
    for kind in LOGO_TYPES:
        path = os.path.join(home, f'site-logo.{kind}')
        if os.path.isfile(path):
            return path, kind
    return None, None


def logo_address():
    """Where the pages get the logo, or None. The number changes with the file,
    so a browser that kept the old one asks again."""
    path, _kind = logo_file()
    if not path:
        return None
    try:
        return f'/site/logo?v={int(os.path.getmtime(path))}'
    except OSError:
        return None


def save_logo(data: Any) -> str:
    """Store these bytes as the installation's logo; returns its kind."""
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise SiteError('Choose an image file for the logo.')
    if len(data) > LOGO_MAX_BYTES:
        raise SiteError(f'The logo is at most {LOGO_MAX_BYTES // 1024} kB; this file is '
                        f'{len(data) // 1024} kB. A logo is shown small: reduce it first.')
    data = bytes(data)
    kind = _logo_kind(data)
    home = instance.instance_dir()
    with _lock:
        os.makedirs(home, exist_ok=True)
        fd, temp = tempfile.mkstemp(prefix='.site-logo.', suffix='.tmp', dir=home)
        try:
            with os.fdopen(fd, 'wb') as f:
                f.write(data)
            # Readable by whoever may read the installation's other public
            # settings; mkstemp made it private.
            try:
                os.chmod(temp, 0o644)
            except OSError:
                pass
            replace_file(temp, os.path.join(home, f'site-logo.{kind}'))
        finally:
            if os.path.exists(temp):
                os.unlink(temp)
        # One logo: the one of another type it replaces goes.
        for other in LOGO_TYPES:
            if other != kind:
                try:
                    os.unlink(os.path.join(home, f'site-logo.{other}'))
                except OSError:
                    pass
    return kind


def delete_logo() -> bool:
    removed = False
    with _lock:
        for kind in LOGO_TYPES:
            try:
                os.unlink(os.path.join(instance.instance_dir(), f'site-logo.{kind}'))
                removed = True
            except OSError:
                pass
    return removed


# ── The experiment template ──────────────────────────────────────────────────

def template_files() -> List[str]:
    try:
        return sorted(name for name in os.listdir(template_dir()) if name in TEMPLATE_FILES)
    except OSError:
        return []


def save_template(conf_dir: str = 'conf') -> List[str]:
    """
    Make this experiment's settings what a new experiment starts with.

    Replaces the template as a whole: a file this experiment does not have is
    not in it afterwards.
    """
    with _lock:
        target = template_dir()
        staging = tempfile.mkdtemp(prefix='.template.', dir=instance.instance_dir())
        try:
            copied = []
            for name in TEMPLATE_FILES:
                source = os.path.join(conf_dir, name)
                if not os.path.isfile(source):
                    continue
                if name == 'current.json':
                    # The charge a target has seen belongs to that experiment.
                    try:
                        with open(source, 'r', encoding='utf-8') as f:
                            content = json.load(f)
                    except ValueError:
                        raise SiteError('conf/current.json of this experiment is not readable: '
                                        'open Settings → Current module and save it again.')
                    if isinstance(content, dict):
                        content['total_accumulated'] = 0
                        # The simulated beam of demo mode (services/demo.py) is
                        # not a laboratory's instrument: a template saved while
                        # trying the program starts new experiments without one.
                        if content.get('module_type') == 'simulated':
                            content['module_type'] = 'none'
                    with open(os.path.join(staging, name), 'w', encoding='utf-8') as f:
                        json.dump(content, f, indent=4)
                else:
                    shutil.copyfile(source, os.path.join(staging, name))
                copied.append(name)
            if not copied:
                raise SiteError('This experiment has no settings to use as a template yet.')
            # They can hold a logbook or a bot password: nobody else's to read.
            for name in copied:
                os.chmod(os.path.join(staging, name), 0o600)
            os.chmod(staging, 0o700)
            old = target + '.old'
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(target):
                os.replace(target, old)
            os.replace(staging, target)
            shutil.rmtree(old, ignore_errors=True)
            return sorted(copied)
        finally:
            shutil.rmtree(staging, ignore_errors=True)


def clear_template() -> None:
    with _lock:
        shutil.rmtree(template_dir(), ignore_errors=True)


def apply_template(conf_dir: str = 'conf') -> List[str]:
    """
    Give a measurement directory the template's files it does not have.

    Called when the server starts in a directory, before anything reads conf/.
    Never replaces a file: an experiment that has its own settings keeps them.
    """
    copied = []
    try:
        names = template_files()
        if not names:
            return copied
        # Only an experiment that has not been started before. The server
        # writes settings.json (boards, run number) the first time it runs in
        # a directory; one that has it is an existing experiment, and must not
        # be handed the laboratory's logbook password or alert rules because
        # it happens never to have set its own.
        if os.path.exists(os.path.join(conf_dir, 'settings.json')):
            return copied
        os.makedirs(conf_dir, exist_ok=True)
        from ..utils.board_files import _umask
        for name in names:
            destination = os.path.join(conf_dir, name)
            if os.path.exists(destination):
                continue
            shutil.copyfile(os.path.join(template_dir(), name), destination)
            # The ones that hold a password or token stay private, as in the
            # template itself; the rest are ordinary settings.
            os.chmod(destination, 0o600 if name in SECRET_FILES else 0o666 & ~_umask())
            copied.append(name)
    except Exception as e:
        # A start must not fail over a convenience.
        logger.error(f'The experiment template could not be applied: {e}')
    return copied
