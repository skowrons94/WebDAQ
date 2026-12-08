"""
Versions next to each other, and moving between them (server/update_engine.py,
server/webdaq_version.py, the "Versions" section of scripts/webdaq_deploy.py).

* One place says which version runs: the environment, the VERSION file of a
  packaged version, git in a checkout — in that order, and a checkout is never
  believed to be the release it once unpacked.
* A release file is installed only when its checksum is the one its release
  lists, and — where this installation has a key — the list is signed by it.
* A release is unpacked next to the version in use, never over it, and never
  outside the installation; a file for another kind of computer is refused.
* The supervisor switches to the version asked for, decides by itself whether
  it came up, and goes back when it did not. Tested with fake processes and a
  fake clock, for the Linux link (a real one) and the Windows junction (the
  two system calls replaced).
* Outside an installed package none of this is active.

Nothing here starts a server or contacts anybody; test_update_install.py runs
real processes.
"""

import io
import json
import os
import subprocess
import sys
import tarfile
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import fake_release as fake
from tests.test_control_token import deploy_module

import experiment_choice                 # noqa: E402
import update_engine as engine           # noqa: E402
import webdaq_version                    # noqa: E402

deploy = deploy_module()
POSIX = os.name != 'nt'


class InATemporaryFolder(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.tmp = os.path.realpath(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def path(self, *parts):
        return os.path.join(self.tmp, *parts)

    def installation(self, *versions, current=None, links=None, windows=None):
        """An installed package with these (fake) versions, the first in use."""
        root = self.path('root')
        os.makedirs(os.path.join(root, engine.VERSIONS), exist_ok=True)
        engine.write_json(os.path.join(root, engine.LAYOUT_FILE), {'layout': 1, 'kind': 'linux-package'})
        for version in versions:
            fake.make_tree(os.path.join(root, engine.VERSIONS, version), version, windows=windows)
        if versions:
            (links or engine.default_links()).point(os.path.join(root, engine.CURRENT),
                                                    os.path.join(root, engine.VERSIONS, current or versions[0]))
        return root


class VersionTests(InATemporaryFolder):
    def setUp(self):
        super().setUp()
        self._env = mock.patch.dict(os.environ, {})
        self._env.start()
        os.environ.pop('WEBDAQ_VERSION', None)
        self.addCleanup(self._env.stop)

    def test_a_packaged_version_reads_its_version_file_and_runs_no_git(self):
        with open(self.path('VERSION'), 'w') as f:
            f.write('v6.1.0\n')
        with mock.patch('subprocess.run', side_effect=AssertionError('git was run')):
            self.assertEqual(webdaq_version.version_and_source(self.tmp), ('v6.1.0', 'file'))

    def test_the_environment_wins_as_in_a_container(self):
        with open(self.path('VERSION'), 'w') as f:
            f.write('v6.1.0\n')
        os.environ['WEBDAQ_VERSION'] = 'v7.0'
        self.assertEqual(webdaq_version.version_and_source(self.tmp), ('v7.0', 'environment'))
        os.environ['WEBDAQ_VERSION'] = 'unknown'
        self.assertEqual(webdaq_version.version_and_source(self.tmp), ('v6.1.0', 'file'))

    def test_a_checkout_asks_git_and_does_not_believe_a_version_file_left_in_it(self):
        os.mkdir(self.path('.git'))
        with open(self.path('VERSION'), 'w') as f:
            f.write('v6.1.0\n')
        described = mock.Mock(returncode=0, stdout='v6.1.0-4-gabc1234\n')
        with mock.patch('subprocess.run', return_value=described):
            self.assertEqual(webdaq_version.version_and_source(self.tmp), ('v6.1.0-4-gabc1234', 'git'))
        # ... unless git cannot say (run as another account): then the file is all there is.
        with mock.patch('subprocess.run', return_value=mock.Mock(returncode=128, stdout='')):
            self.assertEqual(webdaq_version.version_and_source(self.tmp), ('v6.1.0', 'file'))

    def test_nothing_to_go_by_is_unknown(self):
        self.assertEqual(webdaq_version.version_and_source(self.tmp), ('unknown', 'unknown'))
        with open(self.path('VERSION'), 'w') as f:
            f.write('<script>alert(1)</script>\n')
        self.assertEqual(webdaq_version.version_and_source(self.tmp), ('unknown', 'unknown'))

    def test_every_part_of_the_server_reports_the_same_version(self):
        from app import boards
        from app.services import backup, dataset, diagnostics, updates
        os.environ['WEBDAQ_VERSION'] = 'v9.9.9'
        with mock.patch.object(updates, '_running_version', None):
            answers = {updates.running_version(), boards.webdaq_version(), backup._webdaq_version(),
                       dataset._webdaq_version(), diagnostics.webdaq_version(live=False),
                       diagnostics.webdaq_version(live=True)}
        self.assertEqual(answers, {'v9.9.9'})

    def test_the_restart_code_is_written_the_same_everywhere(self):
        self.assertEqual(engine.RESTART_EXIT_CODE, experiment_choice.RESTART_EXIT_CODE)
        self.assertEqual(engine.RESTART_EXIT_CODE, deploy.RESTART_EXIT_CODE)


class NamesTests(unittest.TestCase):
    def test_the_file_of_a_release_is_named_after_the_computer_it_is_for(self):
        self.assertEqual(engine.platform_tag('win32', 'AMD64'), 'windows-x64')
        self.assertEqual(engine.platform_tag('linux', 'x86_64'), 'linux-x86_64')
        self.assertEqual(engine.platform_tag('linux', 'aarch64'), 'linux-aarch64')
        self.assertEqual(engine.platform_tag('darwin', 'arm64'), 'macos-arm64')
        self.assertEqual(engine.artefact_name('v6.1.0', 'windows-x64'), 'webdaq-v6.1.0-windows-x64.zip')
        self.assertEqual(engine.artefact_name('v6.1.0', 'linux-x86_64'), 'webdaq-v6.1.0-linux-x86_64.tar.gz')

    def test_the_interpreter_of_a_version_is_where_each_system_has_it(self):
        self.assertTrue(engine.python_of('X', windows=True).endswith(os.path.join('python', 'python.exe')))
        self.assertTrue(engine.python_of('X', windows=False).endswith(os.path.join('python', 'bin', 'python3')))


class ChecksumTests(InATemporaryFolder):
    def setUp(self):
        super().setUp()
        self.archive = self.path('webdaq-v6.1.0-linux-x86_64.tar.gz')
        with open(self.archive, 'wb') as f:
            f.write(b'the release')
        self.sums = fake.sums_for(self.archive)

    def test_the_right_checksum_is_accepted_and_says_how_far_it_can_be_trusted(self):
        checked = engine.check_archive(self.archive, self.sums, None, keys=[])
        self.assertEqual(checked, {'sha256': fake.sha256(self.archive), 'trust': 'checksum'})

    def test_a_wrong_checksum_is_refused(self):
        wrong = (b'0' * 64) + b'  ' + os.path.basename(self.archive).encode() + b'\n'
        with self.assertRaisesRegex(engine.UpdateError, 'does not match'):
            engine.check_archive(self.archive, wrong, None, keys=[])

    def test_a_list_that_does_not_name_the_file_is_refused(self):
        with self.assertRaisesRegex(engine.UpdateError, 'no checksum for'):
            engine.check_archive(self.archive, b'', None, keys=[])
        other = self.sums.replace(b'v6.1.0', b'v6.2.0')
        with self.assertRaisesRegex(engine.UpdateError, 'no checksum for'):
            engine.check_archive(self.archive, other, None, keys=[])

    def test_sums_are_read_as_sha256sum_writes_them(self):
        text = ('a' * 64) + '  one.zip\n' + ('B' * 64) + ' *dist/two.tar.gz\r\nnot a line\n\n'
        self.assertEqual(engine.parse_sums(text), {'one.zip': 'a' * 64, 'two.tar.gz': 'b' * 64})

    def test_with_a_key_a_signed_list_is_accepted(self):
        checked = engine.check_archive(self.archive, self.sums, fake.sign(self.sums), keys=fake.TEST_KEYS)
        self.assertEqual(checked['trust'], 'signed')

    def test_with_a_key_an_unsigned_list_is_refused(self):
        with self.assertRaisesRegex(engine.UpdateError, 'not signed'):
            engine.check_archive(self.archive, self.sums, None, keys=fake.TEST_KEYS)

    def test_with_a_key_a_list_changed_after_signing_is_refused(self):
        signature = fake.sign(self.sums)
        changed = self.sums + b'\n'
        with self.assertRaisesRegex(engine.UpdateError, 'does not match the key'):
            engine.check_archive(self.archive, changed, signature, keys=fake.TEST_KEYS)

    def test_a_signature_by_another_key_or_no_real_signature_is_refused(self):
        other = [{'id': 'test', 'n': fake.TEST_KEY_N + 2, 'e': 65537}]
        for signature, keys in ((fake.sign(self.sums), other), (b'not json', fake.TEST_KEYS),
                                (b'{"signatures": "x"}', fake.TEST_KEYS), (b'[]', fake.TEST_KEYS),
                                (json.dumps({'signatures': [{'algorithm': 'rsa-pkcs1v15-sha256',
                                                             'signature': 'AAAA'}]}).encode(), fake.TEST_KEYS),
                                (json.dumps({'signatures': [{'algorithm': 'something-new',
                                                             'signature': 'AAAA'}]}).encode(), fake.TEST_KEYS)):
            with self.assertRaises(engine.UpdateError):
                engine.check_sums(self.sums, signature, keys)

    def test_weak_keys_verify_nothing(self):
        message = b'm'
        raw = json.loads(fake.sign(message))['signatures'][0]['signature']
        import base64
        signature = base64.b64decode(raw)
        self.assertTrue(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 65537, message, signature))
        self.assertFalse(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 65537, b'other', signature))
        self.assertFalse(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 65536, message, signature))
        self.assertFalse(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 65537, message, signature[:-1]))
        self.assertFalse(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 65537, message, b'\xff' * len(signature)))
        # A 1024-bit key, and the "signature" 1 with e = 1, which a careless check would accept.
        self.assertFalse(engine.rsa_sha256_verifies((1 << 1023) + 1, 65537, message, b'\x00' * 128))
        self.assertFalse(engine.rsa_sha256_verifies(fake.TEST_KEY_N, 1, message, signature))

    def test_the_project_ships_no_key_yet_so_releases_are_checked_by_checksum(self):
        # When this changes, the pages and doc/administration.md change with it.
        self.assertEqual(engine.trusted_keys(), [])
        self.assertEqual(engine.check_sums(self.sums, None), 'checksum')

    def test_keys_are_read_from_the_file_next_to_the_engine(self):
        path = self.path('keys.json')
        with open(path, 'w') as f:
            json.dump({'keys': [{'id': 'a', 'algorithm': 'rsa', 'n': '%x' % fake.TEST_KEY_N, 'e': 65537},
                                {'id': 'b', 'algorithm': 'ed25519', 'key': 'x'}, {'id': 'c'}, 'junk']}, f)
        self.assertEqual(engine.trusted_keys(path), [{'id': 'a', 'n': fake.TEST_KEY_N, 'e': 65537}])
        with open(path, 'w') as f:
            f.write('not json')
        self.assertEqual(engine.trusted_keys(path), [])


class StageTests(InATemporaryFolder):
    def release(self, version='v6.1.0', tag=None, **options):
        tree = fake.make_tree(self.path('build', version), version, tag=tag, **options)
        return fake.pack(tree, self.path('out'), version, tag)

    def test_a_release_is_unpacked_next_to_the_version_in_use(self):
        root = self.installation('v6.0.0')
        manifest = engine.stage(self.release(), root)
        self.assertEqual(manifest['version'], 'v6.1.0')
        self.assertTrue(engine.usable(os.path.join(root, 'versions', 'v6.1.0')))
        self.assertEqual(engine.current_name(root), 'v6.0.0')           # nothing switched
        self.assertEqual([v['version'] for v in engine.installed_versions(root)], ['v6.0.0', 'v6.1.0'])
        self.assertEqual([n for n in os.listdir(os.path.join(root, 'versions')) if n.startswith('.')], [])

    def test_both_kinds_of_archive_are_read(self):
        root = self.installation('v6.0.0')
        tree = fake.make_tree(self.path('build', 'v6.2.0'), 'v6.2.0')
        archive = self.path('as-zip.zip')
        with zipfile.ZipFile(archive, 'w') as z:
            for folder, _, files in os.walk(tree):
                for name in files:
                    full = os.path.join(folder, name)
                    z.write(full, os.path.relpath(full, tree))
        self.assertEqual(engine.stage(archive, root)['version'], 'v6.2.0')
        archive = self.path('as-tar.tar.gz')
        tree = fake.make_tree(self.path('build', 'v6.3.0'), 'v6.3.0')
        with tarfile.open(archive, 'w:gz') as t:
            t.add(tree, arcname='webdaq-v6.3.0')
        self.assertEqual(engine.stage(archive, root)['version'], 'v6.3.0')

    def test_a_file_for_another_kind_of_computer_is_refused(self):
        root = self.installation('v6.0.0')
        other = 'windows-x64' if engine.platform_tag() != 'windows-x64' else 'linux-x86_64'
        with self.assertRaisesRegex(engine.UpdateError, 'another kind of computer'):
            engine.stage(self.release(tag=other), root)
        self.assertEqual([v['version'] for v in engine.installed_versions(root)], ['v6.0.0'])
        self.assertEqual(os.listdir(os.path.join(root, 'versions')).count('v6.1.0'), 0)

    def test_the_version_asked_for_must_be_the_one_in_the_file(self):
        root = self.installation('v6.0.0')
        with self.assertRaisesRegex(engine.UpdateError, 'holds version v6.1.0, not v6.2.0'):
            engine.stage(self.release(), root, expected_version='v6.2.0')

    def test_the_version_in_use_is_never_unpacked_over(self):
        root = self.installation('v6.1.0')
        with self.assertRaisesRegex(engine.UpdateError, 'the one in use'):
            engine.stage(self.release(), root)
        self.assertTrue(engine.usable(os.path.join(root, 'versions', 'v6.1.0')))

    def test_a_version_unpacked_before_and_not_in_use_is_replaced(self):
        root = self.installation('v6.0.0', 'v6.1.0')
        there = os.path.join(root, 'versions', 'v6.1.0')
        marker = os.path.join(there, 'left-over')
        open(marker, 'w').close()
        # Another build under the same name: not the release that is brought.
        manifest = engine.read_json(os.path.join(there, engine.MANIFEST))
        engine.write_json(os.path.join(there, engine.MANIFEST), dict(manifest, built='1999-01-01T00:00:00Z'))
        engine.stage(self.release(), root)
        self.assertFalse(os.path.exists(marker))

    def test_the_same_release_already_unpacked_is_used_as_it_is(self):
        # Brought earlier from a terminal by the computer's administrator: the
        # service may not be allowed to replace those files, and need not.
        root = self.installation('v6.0.0')
        first = engine.stage(self.release(), root)
        there = os.path.join(root, 'versions', 'v6.1.0')
        marker = os.path.join(there, 'kept')
        open(marker, 'w').close()
        with mock.patch.object(engine.shutil, 'rmtree', wraps=engine.shutil.rmtree) as removed:
            self.assertEqual(engine.stage(self.release(), root), first)
        self.assertTrue(os.path.exists(marker))
        self.assertNotIn(there, [call.args[0] for call in removed.call_args_list])
        self.assertEqual([n for n in os.listdir(os.path.join(root, 'versions')) if n.startswith('.staging')], [])

    def test_what_is_not_a_release_is_refused_and_leaves_nothing(self):
        root = self.installation('v6.0.0')
        cases = {}
        cases['half.tar.gz'] = open(self.release(), 'rb').read()[:200]            # an interrupted download
        cases['text.zip'] = b'this is not an archive'
        empty = io.BytesIO()
        with zipfile.ZipFile(empty, 'w') as z:
            z.writestr('readme.txt', 'no manifest here')
        cases['other.zip'] = empty.getvalue()
        for name, content in cases.items():
            path = self.path(name)
            with open(path, 'wb') as f:
                f.write(content)
            with self.assertRaises(engine.UpdateError, msg=name):
                engine.stage(path, root)
        self.assertEqual(sorted(os.listdir(os.path.join(root, 'versions'))), ['state.json', 'v6.0.0']
                         if os.path.exists(os.path.join(root, 'versions', 'state.json')) else ['v6.0.0'])

    def test_an_incomplete_release_is_refused(self):
        root = self.installation('v6.0.0')
        for missing in (('server', 'main.py'), ('scripts', 'webdaq_deploy.py'), ('VERSION',),
                        os.path.relpath(engine.python_of('x'), 'x').split(os.sep)):
            tree = fake.make_tree(self.path('build', 'broken'), 'v6.1.0')
            os.unlink(os.path.join(tree, *missing))
            with self.assertRaisesRegex(engine.UpdateError, 'not complete', msg=missing):
                engine.stage(fake.pack(tree, self.path('out'), 'v6.1.0'), root)
            import shutil
            shutil.rmtree(tree)

    def test_nothing_is_written_outside_the_installation(self):
        root = self.installation('v6.0.0')
        outside = self.path('outside.txt')
        archive = self.path('evil.zip')
        with zipfile.ZipFile(archive, 'w') as z:
            z.writestr('MANIFEST.json', '{}')
            z.writestr('../../outside.txt', 'x')
        with self.assertRaisesRegex(engine.UpdateError, 'outside'):
            engine.stage(archive, root)
        archive = self.path('evil.tar.gz')
        with tarfile.open(archive, 'w:gz') as t:
            info = tarfile.TarInfo('webdaq/../../../outside.txt')
            info.size = 1
            t.addfile(info, io.BytesIO(b'x'))
        with self.assertRaisesRegex(engine.UpdateError, 'outside'):
            engine.stage(archive, root)
        self.assertFalse(os.path.exists(outside))

    @unittest.skipUnless(POSIX, 'links in an archive are a Linux matter; on Windows every one is refused')
    def test_a_link_may_only_lead_inside_the_release(self):
        root = self.installation('v6.0.0')
        for target, kind in (('/etc/passwd', tarfile.SYMTYPE), ('../../../../etc/passwd', tarfile.SYMTYPE),
                             ('../../outside', tarfile.LNKTYPE)):
            archive = self.path('link.tar.gz')
            with tarfile.open(archive, 'w:gz') as t:
                info = tarfile.TarInfo('webdaq/python/bin/python3')
                info.type, info.linkname = kind, target
                t.addfile(info)
            with self.assertRaisesRegex(engine.UpdateError, 'link'):
                engine.stage(archive, root)
        # The interpreter's own links are kept as links.
        tree = fake.make_tree(self.path('build', 'v6.4.0'), 'v6.4.0')
        os.symlink('python3', os.path.join(tree, 'python', 'bin', 'python'))
        engine.stage(fake.pack(tree, self.path('out'), 'v6.4.0'), root)
        self.assertEqual(os.readlink(os.path.join(root, 'versions', 'v6.4.0', 'python', 'bin', 'python')), 'python3')

    def test_an_archive_that_claims_to_be_enormous_is_refused(self):
        root = self.installation('v6.0.0')
        with mock.patch.object(engine, 'MAX_UNPACKED_BYTES', 10):
            with self.assertRaisesRegex(engine.UpdateError, 'larger than any release'):
                engine.stage(self.release(), root)
        with mock.patch.object(engine, 'MAX_FILES', 2):
            with self.assertRaisesRegex(engine.UpdateError, 'larger than any release'):
                engine.stage(self.release(), root)


class FakeJunctions:
    """The two Windows calls a junction is made of, kept in a table: what
    WindowsLinks does with them is what is tested."""

    def __init__(self):
        self.table = {}
        self.calls = []
        self.fail_next_create = False

    def create(self, target, link):
        self.calls.append(('create', target, link))
        if self.fail_next_create:
            self.fail_next_create = False
            raise OSError('simulated failure')
        if link in self.table:
            raise FileExistsError(link)
        self.table[link] = target

    def rmdir(self, link):
        self.calls.append(('rmdir', link))
        del self.table[link]

    def links(self):
        made = engine.WindowsLinks(create=self.create, rmdir=self.rmdir)
        made.target = lambda link: self.table.get(link)
        return made


class LinkTests(InATemporaryFolder):
    @unittest.skipUnless(POSIX, 'symbolic links as Linux has them')
    def test_on_linux_current_is_a_relative_link_replaced_in_one_step(self):
        root = self.installation('v6.0.0', 'v6.1.0')
        link = os.path.join(root, 'current')
        self.assertEqual(os.readlink(link), os.path.join('versions', 'v6.0.0'))
        engine.PosixLinks().point(link, os.path.join(root, 'versions', 'v6.1.0'))
        self.assertEqual(engine.current_name(root), 'v6.1.0')
        self.assertEqual([n for n in os.listdir(root) if 'new' in n], [])
        # The link is all that goes: the version it pointed at stays.
        engine.PosixLinks().remove(link)
        self.assertIsNone(engine.current_name(root))
        self.assertTrue(os.path.isdir(os.path.join(root, 'versions', 'v6.1.0')))

    def test_on_windows_the_junction_is_removed_and_made_again(self):
        junctions = FakeJunctions()
        links = junctions.links()
        links.point(r'C:\WebDAQ\current', r'C:\WebDAQ\versions\v6.0.0')
        links.point(r'C:\WebDAQ\current', r'C:\WebDAQ\versions\v6.1.0')
        self.assertEqual(junctions.table, {r'C:\WebDAQ\current': os.path.abspath(r'C:\WebDAQ\versions\v6.1.0')})
        self.assertEqual([c[0] for c in junctions.calls], ['create', 'rmdir', 'create'])

    def test_on_windows_a_junction_that_cannot_be_made_leaves_the_old_one(self):
        junctions = FakeJunctions()
        links = junctions.links()
        with mock.patch('os.path.lexists', side_effect=lambda p: p in junctions.table):
            links.point('current', 'old')
            before = dict(junctions.table)
            junctions.fail_next_create = True
            with self.assertRaises(OSError):
                links.point('current', 'new')
        self.assertEqual(junctions.table, before)

    def test_current_must_point_at_one_of_the_versions(self):
        root = self.installation('v6.0.0')
        self.assertEqual(engine.current_name(root), 'v6.0.0')
        if POSIX:
            os.unlink(os.path.join(root, 'current'))
            os.symlink(self.tmp, os.path.join(root, 'current'))
            self.assertIsNone(engine.current_name(root))


class Clock:
    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += seconds


class Process:
    """A server that runs until told otherwise. `ends_at`: the clock time at
    which it ends by itself, with `code`."""

    def __init__(self, clock, ends_at=None, code=1):
        self.clock, self.ends_at, self.code = clock, ends_at, code
        self.terminated = self.waited = False

    def poll(self):
        if self.terminated:
            return -15
        if self.ends_at is not None and self.clock() >= self.ends_at:
            return self.code
        return None

    def terminate(self):
        self.terminated = True

    kill = terminate

    def wait(self, timeout=None):
        self.waited = True
        return -15 if self.terminated else self.code if self.ends_at is not None else 0


class SupervisionTests(InATemporaryFolder):
    """`windows` is set by the subclass below: the same story with the
    Windows interpreter path and the junction."""
    windows = False

    def setUp(self):
        super().setUp()
        self.clock = Clock()
        self.junctions = FakeJunctions() if self.windows else None
        self.links = self.junctions.links() if self.windows else engine.default_links()
        if self.windows:
            lexists = os.path.lexists
            patch = mock.patch('os.path.lexists', side_effect=lambda p: p in self.junctions.table or lexists(p))
            patch.start()
            self.addCleanup(patch.stop)
        self.root = self.installation('v6.0.0', 'v6.1.0', links=self.links, windows=self.windows)
        self.well = set()                 # the versions that answer when started
        self.started = []                 # (version in use, command) of every start
        self.processes = []
        self.log = []
        self.calls = []

    def current(self):
        return engine.current_name(self.root, self.links)

    def popen(self, command, env=None):
        self.started.append((self.current(), list(command), dict(env)))
        process = self.next_process() if hasattr(self, 'next_process') else Process(self.clock)
        self.processes.append(process)
        return process

    def call(self, command, env=None):
        self.calls.append((self.current(), list(command), dict(env)))
        return 0

    def health(self, expected):
        running = self.processes and self.processes[-1].poll() is None
        return bool(running and self.current() in self.well and self.current() == expected)

    def supervision(self, **options):
        return engine.Supervision(self.root, health=self.health, links=self.links, clock=self.clock,
                                  sleep=self.clock.sleep, popen=self.popen, call=self.call,
                                  log=self.log.append, windows=self.windows, **options)

    def ask(self, to, kind='update', timeout_s=120):
        return engine.request_switch(self.root, to, kind=kind, requested_by='ana', timeout_s=timeout_s,
                                     windows=self.windows, links=self.links)

    def state(self):
        return engine.read_state(self.root)

    # -- the stories ----------------------------------------------------------

    def test_without_anything_asked_the_server_is_simply_run(self):
        supervision = self.supervision()
        self.assertEqual(supervision.run(['python', 'main.py'], {'A': 'b'}), 0)
        self.assertEqual(self.processes, [])
        (version, command, environment), = self.calls
        self.assertEqual((version, command), ('v6.0.0', ['python', 'main.py']))
        self.assertEqual(environment['A'], 'b')
        self.assertEqual(environment[engine.SUPERVISOR_ENV], '1')
        self.assertIsNone(self.state()['trial'])

    def test_a_good_update_is_switched_to_and_confirmed(self):
        self.well = {'v6.1.0'}
        self.ask('v6.1.0')
        supervision = self.supervision()
        code = supervision.run(['python', 'main.py'], {})
        self.assertEqual(code, 0)
        self.assertEqual(self.current(), 'v6.1.0')
        self.assertEqual(self.started[0][0], 'v6.1.0')               # the new version was what was started
        state = self.state()
        self.assertIsNone(state['trial'])
        self.assertEqual(state['previous'], 'v6.0.0')
        self.assertEqual((state['last']['result'], state['last']['from'], state['last']['to'],
                          state['last']['requested_by']), ('done', 'v6.0.0', 'v6.1.0', 'ana'))
        self.assertIsNone(engine.read_pending(self.root))
        self.assertTrue(self.processes[0].waited and not self.processes[0].terminated)
        # It had to stay up for a while, not just answer once.
        self.assertGreaterEqual(self.clock.now - 1000.0, engine.SETTLE_S)

    def test_a_version_that_never_answers_is_ended_and_the_old_one_started_at_once(self):
        self.ask('v6.1.0', timeout_s=120)
        supervision = self.supervision()
        code = supervision.run(['python', 'main.py'], {})
        self.assertEqual(code, engine.RESTART_EXIT_CODE)             # "start again at once"
        self.assertTrue(self.processes[0].terminated)
        self.assertEqual(self.current(), 'v6.0.0')
        self.assertGreaterEqual(self.clock.now - 1000.0, 120)
        self.assertLess(self.clock.now - 1000.0, 130)
        state = self.state()
        self.assertEqual(state['last']['result'], 'rolled_back')
        self.assertIn('did not answer as version v6.1.0 within 120 s', state['last']['reason'])
        self.assertIsNone(state['trial'])
        # What failed is still there to look at, and is not offered for going back.
        self.assertTrue(os.path.isdir(os.path.join(self.root, 'versions', 'v6.1.0')))
        self.assertIsNone(engine.describe(self.root, self.links, self.windows)['previous'])
        # The next start is an ordinary one, of the old version.
        self.assertEqual(supervision.run(['python', 'main.py'], {}), 0)
        self.assertEqual(self.calls[-1][0], 'v6.0.0')

    def test_a_version_that_crashes_at_every_start_is_given_its_time_and_then_given_up(self):
        self.ask('v6.1.0', timeout_s=60)
        self.next_process = lambda: Process(self.clock, ends_at=self.clock() + 1, code=3)
        supervision = self.supervision()
        codes = []
        for _ in range(40):
            codes.append(supervision.run(['python', 'main.py'], {}))
            if codes[-1] == engine.RESTART_EXIT_CODE:
                break
            self.clock.sleep(10)          # the supervisor's own pause between starts
        self.assertEqual(codes[-1], engine.RESTART_EXIT_CODE)
        self.assertEqual(set(codes[:-1]), {3})
        self.assertGreater(len(codes), 2)
        self.assertEqual(self.current(), 'v6.0.0')
        self.assertRegex(self.state()['last']['reason'], 'ended with code 3|did not answer as version v6.1.0')

    def test_answering_once_and_then_dying_is_not_coming_up(self):
        self.well = {'v6.1.0'}
        self.ask('v6.1.0', timeout_s=60)
        # Up for five seconds, less than it must stay up; then gone for good.
        self.next_process = lambda: Process(self.clock, ends_at=self.clock() + 5, code=1)
        supervision = self.supervision()
        code = None
        for _ in range(40):
            code = supervision.run(['python', 'main.py'], {})
            if code == engine.RESTART_EXIT_CODE:
                break
            self.clock.sleep(5)
        self.assertEqual(code, engine.RESTART_EXIT_CODE)
        self.assertEqual(self.state()['last']['result'], 'rolled_back')

    def test_the_new_code_is_never_asked_whether_it_is_well(self):
        # A new version that answers — as the OLD version: not the one asked for.
        self.ask('v6.1.0', timeout_s=60)
        supervision = self.supervision()
        supervision.health = lambda expected: expected == 'v6.0.0'
        self.assertEqual(supervision.run(['python', 'main.py'], {}), engine.RESTART_EXIT_CODE)
        self.assertEqual(self.current(), 'v6.0.0')
        # And a health check that itself fails is "not up", not a crash of the supervisor.
        self.ask('v6.1.0', timeout_s=60)
        supervision = self.supervision()
        supervision.health = mock.Mock(side_effect=RuntimeError('boom'))
        self.assertEqual(supervision.run(['python', 'main.py'], {}), engine.RESTART_EXIT_CODE)

    def test_going_back_is_the_same_switch_the_other_way(self):
        self.well = {'v6.1.0', 'v6.0.0'}
        self.ask('v6.1.0')
        supervision = self.supervision()
        supervision.run(['python', 'main.py'], {})
        self.assertEqual(engine.describe(self.root, self.links, self.windows)['previous'], 'v6.0.0')
        self.ask('v6.0.0', kind='go_back')
        supervision.run(['python', 'main.py'], {})
        self.assertEqual(self.current(), 'v6.0.0')
        last = self.state()['last']
        self.assertEqual((last['result'], last['kind'], last['from'], last['to']), ('done', 'go_back', 'v6.1.0', 'v6.0.0'))
        self.assertEqual(engine.describe(self.root, self.links, self.windows)['previous'], 'v6.1.0')

    def test_a_failed_update_keeps_what_could_be_gone_back_to_before(self):
        self.well = {'v6.1.0'}
        self.ask('v6.1.0')
        supervision = self.supervision()
        supervision.run(['python', 'main.py'], {})
        fake.make_tree(os.path.join(self.root, 'versions', 'v6.2.0'), 'v6.2.0', windows=self.windows)
        self.ask('v6.2.0', timeout_s=60)
        self.assertEqual(supervision.run(['python', 'main.py'], {}), engine.RESTART_EXIT_CODE)
        self.assertEqual(self.current(), 'v6.1.0')
        self.assertEqual(engine.describe(self.root, self.links, self.windows)['previous'], 'v6.0.0')

    def test_a_confirmed_update_removes_the_versions_before_the_last(self):
        self.well = {'v6.1.0', 'v6.2.0'}
        supervision = self.supervision()
        self.ask('v6.1.0')
        supervision.run(['python', 'main.py'], {})
        fake.make_tree(os.path.join(self.root, 'versions', 'v6.2.0'), 'v6.2.0', windows=self.windows)
        # Merely restarting never removes a version that waits to be installed.
        supervision.run(['python', 'main.py'], {})
        self.assertTrue(os.path.isdir(os.path.join(self.root, 'versions', 'v6.2.0')))
        self.ask('v6.2.0')
        supervision.run(['python', 'main.py'], {})
        self.assertEqual(sorted(n for n in os.listdir(os.path.join(self.root, 'versions')) if n.startswith('v')),
                         ['v6.1.0', 'v6.2.0'])

    def test_a_switch_to_a_version_that_is_not_there_is_not_made(self):
        self.ask('v6.1.0')
        os.unlink(os.path.join(self.root, 'versions', 'v6.1.0', 'server', 'main.py'))
        supervision = self.supervision()
        self.assertEqual(supervision.run(['python', 'main.py'], {}), 0)
        self.assertEqual(self.current(), 'v6.0.0')
        self.assertEqual(self.state()['last']['result'], 'refused')
        self.assertIsNone(engine.read_pending(self.root))
        self.assertEqual(len(self.calls), 1)                         # the old version was simply run

    def test_a_damaged_request_does_not_stop_the_supervisor(self):
        for content in ('not json', '[]', '{"format": 1, "action": "switch", "to": "../../etc"}',
                        '{"format": 99, "action": "switch", "to": "v6.1.0"}'):
            with open(os.path.join(self.root, 'versions', engine.PENDING_FILE), 'w') as f:
                f.write(content)
            self.assertEqual(self.supervision().run(['python', 'main.py'], {}), 0, content)
            self.assertEqual(self.current(), 'v6.0.0')

    def test_a_supervisor_restarted_in_the_middle_gives_the_version_its_time_again(self):
        self.ask('v6.1.0', timeout_s=60)
        first = self.supervision()
        first.before_start()                                         # switched; then the computer restarts
        self.assertEqual(self.current(), 'v6.1.0')
        self.clock.sleep(10000)
        self.well = {'v6.1.0'}
        second = self.supervision()
        self.assertEqual(second.run(['python', 'main.py'], {}), 0)
        self.assertEqual(self.state()['last']['result'], 'done')

    def test_a_server_stopped_on_purpose_during_the_trial_stays_stopped(self):
        self.ask('v6.1.0', timeout_s=60)
        self.next_process = lambda: Process(self.clock, ends_at=self.clock() + 2, code=0)
        self.assertEqual(self.supervision().run(['python', 'main.py'], {}), 0)
        self.assertEqual(self.current(), 'v6.1.0')
        self.assertIsNotNone(self.state()['trial'])                  # decided at the next start

    def test_when_going_back_is_impossible_it_is_said_and_the_server_is_not_abandoned(self):
        self.ask('v6.1.0', timeout_s=60)
        supervision = self.supervision()
        supervision.before_start()
        os.unlink(os.path.join(self.root, 'versions', 'v6.0.0', 'server', 'main.py'))
        code = supervision.run(['python', 'main.py'], {})
        self.assertNotIn(code, (0, engine.RESTART_EXIT_CODE))        # the supervisor's loop tries again
        self.assertEqual(self.state()['last']['result'], 'stuck')
        self.assertEqual(self.current(), 'v6.1.0')

    def test_what_is_started_is_the_version_in_use_not_the_one_the_supervisor_came_from(self):
        self.well = {'v6.1.0'}
        self.ask('v6.1.0')
        old = os.path.join(self.root, 'versions', 'v6.0.0')
        command = [engine.python_of(old, self.windows), '-X', 'utf8', os.path.join(old, 'server', 'main.py'),
                   '--default-dir', self.path('experiment'), '--port', '5001']
        self.supervision().run(command, {})
        started = self.started[0][1]
        through = os.path.join(self.root, 'current')
        self.assertEqual(started[0], engine.python_of(through, self.windows))
        self.assertEqual(started[3], os.path.join(through, 'server', 'main.py'))
        self.assertEqual(started[5], self.path('experiment'))        # not a path of a version: untouched

    def test_what_was_built_on_this_computer_is_put_in_front_of_the_version(self):
        local = engine.local_packages(self.root, create=True, tree=os.path.join(self.root, 'versions', 'v6.0.0'))
        self.assertEqual(os.path.basename(local), 'python3.12')
        with mock.patch.object(engine, 'read_manifest', return_value={'python': '3.12.7'}):
            self.supervision().run(['python', 'main.py'], {'PYTHONPATH': 'elsewhere'})
        self.assertEqual(self.calls[0][2]['PYTHONPATH'].split(os.pathsep), [local, 'elsewhere'])

    def test_requests_that_make_no_sense_are_refused_where_there_is_someone_to_tell(self):
        with self.assertRaisesRegex(engine.UpdateError, 'the one in use'):
            self.ask('v6.0.0')
        with self.assertRaisesRegex(engine.UpdateError, 'not installed here completely'):
            self.ask('v7.0.0')
        with self.assertRaisesRegex(engine.UpdateError, 'not the name of a version'):
            self.ask('../v6.1.0')
        self.assertIsNone(engine.read_pending(self.root))

    def test_the_time_a_version_gets_is_kept_within_reason(self):
        self.assertEqual(engine.health_timeout(5), engine.MIN_HEALTH_TIMEOUT_S)
        self.assertEqual(engine.health_timeout(10 ** 9), engine.MAX_HEALTH_TIMEOUT_S)
        for junk in (None, 'soon', True, [300]):
            self.assertEqual(engine.health_timeout(junk), engine.DEFAULT_HEALTH_TIMEOUT_S)


class SupervisionOnWindowsTests(SupervisionTests):
    """The same stories with python\\python.exe and a junction for `current`."""
    windows = True

    def current(self):
        target = self.junctions.table.get(os.path.join(self.root, 'current'))
        return os.path.basename(target) if target else None

    def setUp(self):
        super().setUp()
        # Where the engine asks which version is in use, it asks this table.
        patch = mock.patch.object(engine, 'current_name', side_effect=lambda root, links=None: self.current())
        patch.start()
        self.addCleanup(patch.stop)

    def test_what_is_started_is_the_version_in_use_not_the_one_the_supervisor_came_from(self):
        # Paths through a junction are resolved by Windows itself; the
        # rewriting of the command is covered by the test above on a real link.
        self.assertTrue(engine.python_of(self.root, True).endswith('python.exe'))


class OutsideAnInstalledPackageTests(InATemporaryFolder):
    def test_a_checkout_is_not_a_managed_installation(self):
        self.assertIsNone(engine.managed_root())
        self.assertIn(engine.kind(), ('checkout', 'unpacked'))
        self.assertEqual(engine.apply_environment(), {})

    def test_the_supervisor_and_the_unit_are_unchanged_in_a_checkout(self):
        self.assertIsNone(deploy.versions_step(['-X', 'utf8', 'main.py', '--port', '5055']))
        arguments = deploy.server_arguments('/data/exp')
        self.assertEqual(deploy.managed_arguments(arguments), arguments)

    def test_in_a_checkout_supervise_runs_the_server_exactly_as_before(self):
        # The supervisor starts the server itself (and watches it); nothing of
        # the version step is in between.
        called = mock.Mock()
        called.return_value.wait.return_value = 0
        called.return_value.poll.return_value = 0
        self.assertEqual(deploy.supervise('python', ['main.py'], popen=called), 0)
        (command,), kwargs = called.call_args
        self.assertEqual(command, ['python', 'main.py'])
        self.assertEqual(kwargs['env'][deploy.SUPERVISED_ENV], '1')
        self.assertNotIn(engine.SUPERVISOR_ENV, kwargs['env'])

    def test_the_kinds_of_installation_are_told_apart(self):
        root = self.installation('v6.0.0')
        tree = os.path.join(root, 'current')
        self.assertEqual(engine.managed_root(tree), root)
        self.assertEqual(engine.kind(tree), 'managed')
        plain = self.path('plain')
        os.makedirs(plain)
        with mock.patch.object(engine, 'in_container', return_value=False):
            self.assertEqual(engine.kind(plain), 'unpacked')
            os.mkdir(os.path.join(plain, '.git'))
            self.assertEqual(engine.kind(plain), 'checkout')
        with mock.patch.object(engine, 'in_container', return_value=True):
            self.assertEqual(engine.kind(plain), 'container')
            self.assertEqual(engine.kind(tree), 'managed')

    def test_an_installed_package_gives_its_data_directories_to_what_it_starts(self):
        root = self.installation('v6.0.0')
        engine.write_json(os.path.join(root, engine.LAYOUT_FILE),
                          {'layout': 1, 'kind': 'windows-installer', 'home': '/data/home',
                           'experiments': '/data/experiments', 'host': '127.0.0.1', 'port': 8080})
        environment = {'WEBDAQ_HOST': '0.0.0.0'}
        settings = engine.apply_environment(root, environment)
        self.assertEqual(settings['port'], 8080)
        self.assertEqual(environment, {'WEBDAQ_HOME': '/data/home', 'WEBDAQ_EXPERIMENTS_DIR': '/data/experiments',
                                       'WEBDAQ_HOST': '0.0.0.0'})       # what was set already wins
        # A file someone damaged is defaults, not an error.
        with open(os.path.join(root, engine.LAYOUT_FILE), 'w') as f:
            f.write('{"port": "eighty", "home": 5}')
        self.assertEqual(engine.layout_settings(root)['port'], 5001)
        self.assertIsNone(engine.layout_settings(root)['home'])

    def test_in_an_installed_package_the_unit_runs_the_supervisor_and_the_step_is_there(self):
        root = self.installation('v6.0.0')
        with mock.patch.object(engine, 'managed_root', return_value=root), \
                mock.patch.object(deploy, 'update_engine', return_value=engine):
            arguments = deploy.managed_arguments(deploy.server_arguments('/data/exp', port=5055))
            self.assertEqual(arguments[:2], [os.path.abspath(deploy.__file__), 'supervise'])
            self.assertEqual(deploy.installed_port(' '.join(arguments)), 5055)
            step = deploy.versions_step(arguments)
            self.assertIsInstance(step, engine.Supervision)
            with mock.patch.object(deploy, 'server_version', return_value='v6.0.0') as asked:
                self.assertTrue(step.health('v6.0.0'))
                self.assertFalse(step.health('v6.1.0'))
            asked.assert_called_with(5055)

    def test_a_server_says_its_version_without_a_session(self):
        from app import create_app
        from app.services import updates
        app = create_app()
        with mock.patch.object(updates, '_running_version', 'v6.1.0'):
            answer = app.test_client().get('/api/server-control').get_json()
        self.assertEqual((answer['running'], answer['version']), (True, 'v6.1.0'))


if __name__ == '__main__':
    unittest.main()
