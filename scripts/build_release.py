#!/usr/bin/env python3
"""
Build what a release publishes for one kind of computer: WebDAQ with its own
Python and its packages, ready to run where it is unpacked.

    python scripts/build_release.py --version v6.1.0 --pages frontend/out --out dist
    python scripts/build_release.py restamp --tree dist/webdaq-v6.1.0 --version v6.1.1 --out dist

It is run on the system it builds for (the release workflow runs it on a
Windows and on a Linux runner) and writes, into --out:

    webdaq-<version>/                         the tree: what one installed version is
        VERSION  MANIFEST.json  LICENSE  NOTICE
        python/                               a relocatable CPython with everything
                                              of server/requirements.txt installed
        server/  scripts/  doc/  frontend/out/
        webdaq.bat | webdaq  install.sh       to use it where it is unpacked
    webdaq-<version>-windows-x64.zip          the tree, packed: the portable
    webdaq-<version>-linux-x86_64.tar.gz      archive, and what an update downloads

The Windows installer is made from the same tree by Inno Setup
(packaging/windows/webdaq.iss); the Linux archive carries its install.sh.

Python comes from the python-build-standalone project — CPython built to be
copied anywhere, with pip, headers and libraries (which the embeddable
distribution of python.org lacks, and the CAEN module needs to be built
later) — one pinned build per system, checked against the checksum written
here. The packages come from PyPI as binary wheels. The CAEN module is built
here without CAEN's libraries: it reads simulated boards only, until someone
builds it again on the DAQ computer (`webdaq caen build`), where the vendor's
libraries are. Nothing of CAEN's is in a release.

`restamp` copies a tree under another version without building anything: the
CI uses it to have a "newer release" to upgrade to.

Standard library only; it runs on the runner's Python and then uses the
tree's own.
"""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.request
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(REPO, 'server'))
import update_engine as engine          # noqa: E402
import webdaq_version                   # noqa: E402

PYTHON_VERSION = '3.12.7'
_PBS = 'https://github.com/astral-sh/python-build-standalone/releases/download/20241016/'
# One build per system: (file, sha256). To move to another Python, change the
# three lines and PYTHON_VERSION; the checksums are in that release's SHA256SUMS.
PYTHON_BUILDS = {
    'linux-x86_64': ('cpython-3.12.7+20241016-x86_64-unknown-linux-gnu-install_only_stripped.tar.gz',
                     '3a4d53a7ba3916c0c1f35cbbe57068e2571b138389f29cf5c35367fec8f4c617'),
    'linux-aarch64': ('cpython-3.12.7+20241016-aarch64-unknown-linux-gnu-install_only_stripped.tar.gz',
                      'c8f5ed70ee3c19da72d117f7b306adc6ca1eaf26afcbe1cc1be57d1e18df184c'),
    'windows-x64': ('cpython-3.12.7+20241016-x86_64-pc-windows-msvc-install_only_stripped.tar.gz',
                    'fa8ac308a7cd1774d599ad9a29f1e374fbdc11453b12a8c50cc4afdb5c4bfd1a'),
}

# What of the checkout goes into a release, and what never does.
COPIED = ('server', 'scripts', 'doc')
SKIPPED_NAMES = {'__pycache__', '.git', '.github', '.pytest_cache', 'instance', 'node_modules', '_build',
                 'build', 'dist', '.venv', 'app.db', 'server.log', 'cache', 'backups', 'data', 'conf', 'calib'}
SKIPPED_SUFFIXES = ('.pyc', '.pyo', '.db', '.db-wal', '.db-shm', '.log', '.caendat')
# Not skipped where the name means something else.
KEPT_PATHS = {('doc', 'examples', 'data')}


def say(text: str) -> None:
    print(f'  · {text}', flush=True)


def run(command, **kwargs) -> None:
    done = subprocess.run(command, **kwargs)
    if done.returncode != 0:
        sys.exit(f'{" ".join(str(c) for c in command)}\nfailed with code {done.returncode}')


# ── Python ───────────────────────────────────────────────────────────────────

def fetch_python(tag: str, cache: str) -> str:
    """The pinned build for this system, downloaded once and always checked."""
    if tag not in PYTHON_BUILDS:
        sys.exit(f'No Python build is pinned for {tag} (scripts/build_release.py PYTHON_BUILDS).')
    name, expected = PYTHON_BUILDS[tag]
    os.makedirs(cache, exist_ok=True)
    path = os.path.join(cache, name)
    if not os.path.isfile(path) or engine.sha256_of(path) != expected:
        say(f'Downloading {name}')
        with urllib.request.urlopen(_PBS + name.replace('+', '%2B'), timeout=120) as response, \
                open(path + '.part', 'wb') as out:
            shutil.copyfileobj(response, out)
        os.replace(path + '.part', path)
    actual = engine.sha256_of(path)
    if actual != expected:
        sys.exit(f'{name} does not have the checksum pinned for it:\n  expected {expected}\n  this file {actual}')
    return path


def unpack_python(archive: str, tree: str) -> None:
    with tarfile.open(archive, 'r:gz') as t:
        try:
            t.extractall(tree, filter='tar')
        except TypeError:                # a Python older than the extraction filters
            t.extractall(tree)
    if not os.path.isfile(engine.python_of(tree)):
        sys.exit(f'{archive} did not unpack into a Python ({engine.python_of(tree)} is missing).')


def install_packages(tree: str, native, wheels=()) -> None:
    python = engine.python_of(tree)
    pip = [python, '-m', 'pip', 'install', '--disable-pip-version-check', '--no-warn-script-location',
           '--no-compile']
    say("Installing the server's requirements")
    run(pip + ['--only-binary=:all:', '-r', os.path.join(REPO, 'server', 'requirements.txt')])
    for wheel in wheels:
        say(f'Installing {os.path.basename(wheel)}')
        run(pip + ['--no-deps', wheel])
    for name in native:
        source = os.path.join(REPO, 'server', 'native', name)
        if not (os.path.isfile(os.path.join(source, 'pyproject.toml')) or os.path.isfile(os.path.join(source, 'setup.py'))):
            say(f'{name} is not checked out (git submodule update --init): this release is built without it')
            continue
        say(f'Building {name}')
        run(pip + [source], env=engine.compiler_environment())


def compile_tree(tree: str) -> None:
    """Byte-code for everything, valid whatever the files' dates become when
    the archive is unpacked: an installed version is read-only for the account
    that runs it, and would otherwise be compiled again at every start."""
    say('Compiling')
    subprocess.run([engine.python_of(tree), '-m', 'compileall', '-q', '-f', '--invalidation-mode',
                    'unchecked-hash', '-x', r'[\\/](test|tests|idlelib|lib2to3|tkinter|turtledemo)[\\/]',
                    os.path.join(tree, 'python'), os.path.join(tree, 'server'), os.path.join(tree, 'scripts')],
                   stdout=subprocess.DEVNULL)


# ── The sources ──────────────────────────────────────────────────────────────

def _skipped(relative_parts, name: str) -> bool:
    if tuple(relative_parts) + (name,) in KEPT_PATHS:
        return False
    return name in SKIPPED_NAMES or name.endswith(SKIPPED_SUFFIXES)


def copy_sources(tree: str, pages: str, repo: str = REPO) -> None:
    for top in COPIED:
        source = os.path.join(repo, top)
        for folder, directories, files in os.walk(source):
            parts = os.path.relpath(folder, repo).split(os.sep)
            directories[:] = sorted(d for d in directories if not _skipped(parts, d)
                                    and not (parts == ['server'] and d == 'tests'))
            for name in sorted(files):
                if _skipped(parts, name):
                    continue
                target = os.path.join(tree, *parts, name)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                shutil.copy2(os.path.join(folder, name), target)
    for name in ('LICENSE', 'NOTICE', 'README.md'):
        if os.path.isfile(os.path.join(repo, name)):
            shutil.copy2(os.path.join(repo, name), os.path.join(tree, name))
    if not os.path.isfile(os.path.join(pages, 'index.html')):
        sys.exit(f'{pages} does not hold the built pages (npm run build:static in frontend/).')
    shutil.copytree(pages, os.path.join(tree, 'frontend', 'out'), dirs_exist_ok=True)


def copy_launchers(tree: str, tag: str, repo: str = REPO) -> None:
    """What starts it where it is unpacked, and installs it from there."""
    if tag.startswith('windows'):
        shutil.copy2(os.path.join(repo, 'webdaq.bat'), os.path.join(tree, 'webdaq.bat'))
        return
    for source, name in (('webdaq.sh', 'webdaq'), ('install.sh', 'install.sh'), ('uninstall.sh', 'uninstall.sh')):
        target = os.path.join(tree, name)
        shutil.copy2(os.path.join(repo, 'packaging', 'linux', source), target)
        os.chmod(target, 0o755)


def stamp(tree: str, version: str, tag: str, python: str = PYTHON_VERSION) -> dict:
    if not webdaq_version.SAFE.fullmatch(version):
        sys.exit(f'{version!r} cannot be the name of a version.')
    manifest = {'format': engine.FORMAT, 'name': 'webdaq', 'version': version, 'platform': tag,
                'python': python, 'built': time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())}
    with open(os.path.join(tree, engine.MANIFEST), 'w', encoding='utf-8') as f:
        json.dump(manifest, f, indent=2)
        f.write('\n')
    for path in (os.path.join(tree, webdaq_version.VERSION_FILE), os.path.join(tree, 'frontend', 'out', 'VERSION')):
        if os.path.isdir(os.path.dirname(path)):
            with open(path, 'w', encoding='utf-8', newline='\n') as f:
                f.write(version + '\n')
    return manifest


# ── The archive ──────────────────────────────────────────────────────────────

def pack(tree: str, out: str, version: str, tag: str) -> str:
    """The tree as the file a release publishes for this system."""
    path = os.path.join(out, engine.artefact_name(version, tag))
    say(f'Packing {os.path.basename(path)}')
    if tag.startswith('windows'):
        with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
            for folder, directories, files in os.walk(tree):
                directories.sort()
                for name in sorted(files):
                    full = os.path.join(folder, name)
                    z.write(full, os.path.relpath(full, tree).replace(os.sep, '/'))
    else:
        top = f'webdaq-{version}'

        def nobody(info: tarfile.TarInfo) -> tarfile.TarInfo:
            info.uid = info.gid = 0
            info.uname = info.gname = 'root'
            return info
        with tarfile.open(path, 'w:gz', compresslevel=6) as t:
            t.add(tree, arcname=top, filter=nobody)
    return path


def sha256_line(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, 'rb') as f:
        for block in iter(lambda: f.read(1024 * 1024), b''):
            digest.update(block)
    return f'{digest.hexdigest()}  {os.path.basename(path)}'


# ── Commands ─────────────────────────────────────────────────────────────────

def build(args) -> int:
    tag = args.platform or engine.platform_tag()
    out = os.path.abspath(args.out)
    tree = os.path.join(out, f'webdaq-{args.version}')
    shutil.rmtree(tree, ignore_errors=True)
    os.makedirs(tree)
    print(f'Building WebDAQ {args.version} for {tag} in {tree}')
    unpack_python(fetch_python(tag, args.cache or os.path.join(out, 'cache')), tree)
    native = [] if args.skip_native else ['sis3316daq'] + ([] if args.caendaq_wheel else ['caendaq'])
    install_packages(tree, native, [os.path.abspath(args.caendaq_wheel)] if args.caendaq_wheel else [])
    copy_sources(tree, os.path.abspath(args.pages))
    copy_launchers(tree, tag)
    stamp(tree, args.version, tag)
    if not args.no_compile:
        compile_tree(tree)
    # The tree must be what an installation will accept, checked the same way.
    if not engine.usable(tree, windows=tag.startswith('windows')):
        sys.exit('The tree that was built is not a complete version (update_engine.usable).')
    run([engine.python_of(tree), '-X', 'utf8', '-c',
         'import flask, waitress, numpy, scipy, h5py, uproot, psutil, serial, requests; print("  · packages import")'])
    if not args.no_archive:
        print(sha256_line(pack(tree, out, args.version, tag)))
    return 0


def restamp(args) -> int:
    source = os.path.abspath(args.tree)
    manifest = engine.read_manifest(source)
    if manifest is None:
        sys.exit(f'{source} is not a built tree.')
    out = os.path.abspath(args.out)
    tree = os.path.join(out, f'webdaq-{args.version}')
    if os.path.realpath(tree) != os.path.realpath(source):
        shutil.rmtree(tree, ignore_errors=True)
        shutil.copytree(source, tree, symlinks=True)
    stamp(tree, args.version, manifest['platform'], manifest['python'] or PYTHON_VERSION)
    if not args.no_archive:
        print(sha256_line(pack(tree, out, args.version, manifest['platform'])))
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split('\n\n')[0])
    parser.add_argument('command', nargs='?', default='build', choices=('build', 'restamp'))
    parser.add_argument('--version', required=True, help='the version this release is (the tag)')
    parser.add_argument('--out', default='dist', help='where the tree and the archive are written')
    parser.add_argument('--pages', default=os.path.join(REPO, 'frontend', 'out'), help='the built pages')
    parser.add_argument('--platform', help='default: this system')
    parser.add_argument('--cache', help='where the Python build is kept between runs')
    parser.add_argument('--caendaq-wheel', metavar='WHEEL',
                        help='a CAEN module built elsewhere (a manylinux container) instead of here')
    parser.add_argument('--skip-native', action='store_true', help='no acquisition modules at all')
    parser.add_argument('--no-compile', action='store_true')
    parser.add_argument('--no-archive', action='store_true', help='the tree only')
    parser.add_argument('--tree', help='restamp: the tree to copy')
    args = parser.parse_args(argv)
    if args.command == 'restamp':
        if not args.tree:
            parser.error('restamp needs --tree')
        return restamp(args)
    return build(args)


if __name__ == '__main__':
    sys.exit(main())
