"""
Installing a release from inside the program (services/update_install.py,
routes/updates.py), against a release server on 127.0.0.1 and fake releases
(tests/fake_release.py). Nothing here contacts GitHub or anybody else.

* A good update: downloaded, checked, unpacked next to the version in use,
  backups made, the switch written down for the supervisor, the server asked
  to restart — in that order, and only then.
* Refused, with nothing changed: a wrong checksum, an unsigned release where
  this installation has a key, a file for another kind of computer, a download
  that stops halfway, a release without a file for this computer, a run that
  is going, an installation that cannot update itself.
* Without a way out: the files are uploaded, checked the same way, installed
  with the same step.
* Channel, pinned version, a planned time.
* Administrators only; malformed requests are 400s.
* With real processes (not on Windows, where the CI's install job does it
  with the real installer): the supervisor switches to a new version, and goes
  back by itself from one that never answers.
"""

import io
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
import urllib.request
from datetime import datetime, timedelta
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import fake_release as fake
from tests import test_account
from tests.test_control_token import deploy_module

import update_engine as engine                                # noqa: E402
from app import create_app                                     # noqa: E402
from app.services import site, update_install, updates         # noqa: E402
from app.utils.jwt_utils import generate_token                 # noqa: E402

deploy = deploy_module()
TAG = engine.platform_tag()


class Installed(unittest.TestCase):
    """An installed package running v6.0.0 under a supervisor, and a release server."""

    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
        cls.client = cls.app.test_client()

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='webdaq-update-test.'))
        self.root = os.path.join(self.tmp, 'root')
        os.makedirs(os.path.join(self.root, engine.VERSIONS))
        engine.write_json(os.path.join(self.root, engine.LAYOUT_FILE), {'layout': 1, 'kind': 'linux-package'})
        fake.make_tree(os.path.join(self.root, engine.VERSIONS, 'v6.0.0'), 'v6.0.0')
        engine.default_links().point(os.path.join(self.root, engine.CURRENT),
                                     os.path.join(self.root, engine.VERSIONS, 'v6.0.0'))
        self.experiment = os.path.join(self.tmp, 'experiment')
        os.makedirs(os.path.join(self.experiment, 'conf'))
        self.server = fake.ReleaseServer()
        self.restart = mock.Mock()
        self.run_going = False
        self.lock = threading.Lock()
        self.patches = [
            mock.patch.dict(os.environ, {'WEBDAQ_HOME': os.path.join(self.tmp, 'home'),
                                         engine.SUPERVISOR_ENV: '1'}),
            mock.patch.object(updates, 'API_BASE', self.server.url),
            mock.patch.object(updates, 'DOWNLOAD_BASE', self.server.url),
            mock.patch.object(updates, '_running_version', 'v6.0.0'),
            mock.patch.dict(updates._state, {'checked_at': None, 'ok': None, 'problem': None, 'repository': None,
                                             'latest': None, 'url': None, 'notes': None, 'files': {},
                                             'asked_for': None}),
            mock.patch.object(update_install, '_root', lambda: self.root),
            mock.patch.object(engine, 'kind', lambda top=None: 'managed'),
            mock.patch.object(update_install, '_restart', self.restart),
            mock.patch.object(update_install, '_run_state', lambda: (self.lock, self.run_going)),
            mock.patch.dict(update_install._job, {'state': 'idle', 'step': None, 'version': None, 'done': 0,
                                                  'total': None, 'message': None, 'by': None, 'at': None}),
        ]
        for patch in self.patches:
            patch.start()

    def tearDown(self):
        # The server first, then the patches, then the folder: on Windows
        # nothing that is still open can be removed.
        self.server.close()
        for patch in reversed(self.patches):
            patch.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    # -- helpers --------------------------------------------------------------

    def release(self, version='v6.1.0', tag=None, behaviour='good', **publish):
        tree = fake.make_tree(os.path.join(self.tmp, 'build', version), version, tag=tag, behaviour=behaviour)
        archive = fake.pack(tree, os.path.join(self.tmp, 'out'), version, TAG)
        self.server.publish(version, archive, **publish)
        return archive

    def install(self, version='v6.1.0', **options):
        """Check, then install and wait for the job to end."""
        updates.check()
        return update_install.start_install(version, by='ana', directory=self.experiment, delay=0, wait=True,
                                            **options)

    def nothing_changed(self):
        self.restart.assert_not_called()
        self.assertIsNone(engine.read_pending(self.root))
        self.assertEqual(engine.current_name(self.root), 'v6.0.0')
        self.assertFalse(os.path.isdir(os.path.join(os.environ['WEBDAQ_HOME'], update_install.DOWNLOADS)))


class GoodUpdateTests(Installed):
    def test_the_page_is_told_what_can_be_installed(self):
        self.release(notes='## What is new\n\n- faster\n')
        status = self.client.post('/site/updates/check', headers=self.admin).get_json()
        self.assertEqual((status['latest'], status['comparison']), ('v6.1.0', 'newer'))
        self.assertEqual(status['notes'], '## What is new\n\n- faster')
        install = status['install']
        self.assertEqual((install['kind'], install['can_install'], install['current']), ('managed', True, 'v6.0.0'))
        self.assertEqual(install['target']['version'], 'v6.1.0')
        self.assertEqual(install['target']['file'], engine.artefact_name('v6.1.0'))
        self.assertTrue(install['target']['downloadable'])
        self.assertGreater(install['target']['size'], 0)
        # Said plainly: this installation can only compare checksums.
        self.assertEqual(install['trust'], 'checksum')
        self.assertFalse(install['target']['signed'])

    def test_a_good_update_is_downloaded_checked_unpacked_backed_up_and_switched_to(self):
        self.release()
        order = []
        real_backups = update_install._backups
        with mock.patch.object(update_install, '_backups',
                               side_effect=lambda *a: (order.append('backup'), real_backups(*a))[1]):
            self.restart.side_effect = lambda: order.append('restart')
            job = self.install()
        self.assertEqual((job['state'], job['step'], job['version']), ('working', 'restarting', 'v6.1.0'))
        self.assertEqual(order, ['backup', 'restart'])
        self.assertTrue(engine.usable(os.path.join(self.root, 'versions', 'v6.1.0')))
        pending = engine.read_pending(self.root)
        self.assertEqual((pending['to'], pending['from'], pending['kind'], pending['requested_by']),
                         ('v6.1.0', 'v6.0.0', 'update', 'ana'))
        self.assertEqual(pending['timeout_s'], 300)
        # The server itself switched nothing: that is the supervisor's.
        self.assertEqual(engine.current_name(self.root), 'v6.0.0')
        # A backup of the experiment was written before the restart was asked for.
        self.assertTrue([n for n in os.listdir(os.path.join(self.experiment, 'backups')) if n.endswith('.zip')])
        # What was downloaded is gone again.
        self.assertFalse(os.path.isdir(os.path.join(os.environ['WEBDAQ_HOME'], update_install.DOWNLOADS)))
        # Only the release's own files were asked for.
        downloads = [p for p in self.server.asked if '/download/' in p]
        self.assertEqual(sorted(p.rsplit('/', 1)[-1] for p in downloads),
                         sorted([engine.SUMS_NAME, engine.artefact_name('v6.1.0')]))

    def test_through_the_page(self):
        self.release()
        self.client.post('/site/updates/check', headers=self.admin)
        with mock.patch.object(update_install, '_backups'):
            answer = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
            self.assertEqual(answer.status_code, 202)
            self.assertEqual(answer.get_json()['install']['job']['state'], 'working')
            deadline = time.time() + 30
            while not self.restart.called and time.time() < deadline:
                time.sleep(0.05)
        self.restart.assert_called_once()
        self.assertEqual(engine.read_pending(self.root)['to'], 'v6.1.0')
        # While it is under way another one is refused.
        again = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertEqual(again.status_code, 409)

    def test_a_restart_that_fails_takes_the_request_back(self):
        self.release()
        self.restart.side_effect = RuntimeError('could not stop')
        with mock.patch.object(update_install, '_backups'):
            job = self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIsNone(engine.read_pending(self.root))
        self.assertFalse(self.lock.locked())

    def test_the_time_a_version_gets_is_the_installations_setting(self):
        update_install.save_settings({'health_minutes': 12})
        self.release()
        with mock.patch.object(update_install, '_backups'):
            self.install()
        self.assertEqual(engine.read_pending(self.root)['timeout_s'], 720)

    def test_a_signed_release_is_accepted_where_the_installation_has_the_key(self):
        archive = self.release('v6.2.0')
        self.server.releases[-1]['files'][engine.SIGNATURE_NAME] = fake.sign(fake.sums_for(archive))
        with mock.patch.object(engine, 'trusted_keys', lambda path=None: fake.TEST_KEYS), \
                mock.patch.object(update_install, '_backups'):
            self.assertEqual(update_install.capability()['trust'], 'signed')
            job = self.install('v6.2.0')
        self.assertEqual(job['step'], 'restarting')


class RefusedTests(Installed):
    def failed(self, job, text):
        self.assertEqual(job['state'], 'failed', job)
        self.assertRegex(job['message'], text)
        self.nothing_changed()
        self.assertEqual([v['version'] for v in engine.installed_versions(self.root)], ['v6.0.0'])
        self.assertEqual([n for n in os.listdir(os.path.join(self.root, 'versions')) if n.startswith('.')], [])

    def test_a_wrong_checksum(self):
        self.release(sums=(b'0' * 64) + b'  ' + engine.artefact_name('v6.1.0').encode() + b'\n')
        self.failed(self.install(), 'checksum of .* does not match')

    def test_an_unsigned_release_where_the_installation_has_a_key(self):
        self.release()
        with mock.patch.object(engine, 'trusted_keys', lambda path=None: fake.TEST_KEYS):
            self.failed(self.install(), 'not signed')

    def test_a_release_signed_by_someone_else(self):
        archive = self.release()
        self.server.releases[-1]['files'][engine.SIGNATURE_NAME] = fake.sign(fake.sums_for(archive) + b'#')
        with mock.patch.object(engine, 'trusted_keys', lambda path=None: fake.TEST_KEYS):
            self.failed(self.install(), 'does not match the key')

    def test_a_file_for_another_kind_of_computer_under_this_ones_name(self):
        other = 'windows-x64' if TAG != 'windows-x64' else 'linux-x86_64'
        self.release(tag=other)
        self.failed(self.install(), 'another kind of computer')

    def test_a_download_that_stops_halfway(self):
        self.release()
        self.server.cut.add(engine.artefact_name('v6.1.0'))
        self.failed(self.install(), 'download of .* was interrupted')

    def test_a_download_that_is_refused(self):
        self.release()
        updates.check()
        del self.server.releases[-1]['files'][engine.artefact_name('v6.1.0')]
        job = update_install.start_install('v6.1.0', by='ana', directory=self.experiment, delay=0, wait=True)
        self.failed(job, 'could not be downloaded')

    def test_a_backup_that_cannot_be_made_stops_the_update(self):
        self.release()
        with mock.patch.object(update_install, '_backups', side_effect=OSError('disk full')):
            job = self.install()
        self.assertEqual(job['state'], 'failed')
        self.assertIn('disk full', job['message'])
        self.restart.assert_not_called()
        self.assertIsNone(engine.read_pending(self.root))

    def test_a_release_without_a_file_for_this_computer(self):
        self.server.publish('v6.1.0', extra={'webdaq-pages-v6.1.0.zip': b'pages', engine.SUMS_NAME: b''})
        status = self.client.post('/site/updates/check', headers=self.admin).get_json()
        self.assertFalse(status['install']['target']['downloadable'])
        answer = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertEqual(answer.status_code, 409)
        self.nothing_changed()

    def test_during_a_run(self):
        self.release()
        self.client.post('/site/updates/check', headers=self.admin)
        self.run_going = True
        answer = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertEqual(answer.status_code, 409)
        self.assertIn('A run is going', answer.get_json()['message'])
        self.assertEqual(self.client.post('/site/updates/go-back', headers=self.admin).status_code, 409)
        self.assertEqual([p for p in self.server.asked if '/download/' in p], [])
        self.nothing_changed()

    def test_a_run_started_while_it_was_downloading(self):
        self.release()
        updates.check()
        with mock.patch.object(update_install, '_backups', side_effect=lambda *a: setattr(self, 'run_going', True)):
            job = update_install.start_install('v6.1.0', by='ana', directory=self.experiment, delay=0, wait=True)
        self.assertEqual(job['state'], 'failed')
        self.assertIn('A run was started meanwhile', job['message'])
        self.restart.assert_not_called()
        self.assertIsNone(engine.read_pending(self.root))
        # The version stays unpacked: it is offered again without a download.
        self.assertIn('v6.1.0', update_install.describe()['staged'])

    def test_a_version_nobody_looked_at_or_the_one_in_use(self):
        self.release()
        self.client.post('/site/updates/check', headers=self.admin)
        for version, status in (('v9.9.9', 409), ('v6.0.0', 409), ('', 400), (None, 400), ('../x', 400), (6, 400)):
            answer = self.client.post('/site/updates/install', json={'version': version}, headers=self.admin)
            self.assertEqual(answer.status_code, status, version)
            self.assertTrue(answer.get_json()['message'])
        self.nothing_changed()

    def test_while_a_change_of_version_is_being_decided(self):
        self.release()
        self.client.post('/site/updates/check', headers=self.admin)
        fake.make_tree(os.path.join(self.root, 'versions', 'v6.0.5'), 'v6.0.5')
        engine.request_switch(self.root, 'v6.0.5')
        answer = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertEqual(answer.status_code, 409)
        self.assertIn('under way', answer.get_json()['message'])


class CannotUpdateItselfTests(Installed):
    def how(self, kind):
        with mock.patch.object(engine, 'kind', lambda top=None: kind):
            self.release()
            status = self.client.post('/site/updates/check', headers=self.admin).get_json()
            refused = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertEqual(refused.status_code, 409)
        self.assertFalse(status['install']['can_install'])
        self.nothing_changed()
        return status['install']

    def test_a_git_checkout_is_shown_the_git_commands(self):
        install = self.how('checkout')
        self.assertIn('git checkout', install['reason'])
        self.assertEqual(install['how']['commands'][:2], ['git fetch --tags', 'git checkout v6.1.0'])

    def test_a_container_is_shown_the_image_to_pull(self):
        install = self.how('container')
        self.assertEqual(install['how']['commands'][0], 'docker pull ghcr.io/skowrons94/webdaq:v6.1.0')

    def test_an_archive_unpacked_by_hand_is_told_which_file_to_get(self):
        install = self.how('unpacked')
        self.assertIn(engine.artefact_name('v6.1.0'), install['how']['commands'][0])

    def test_a_server_started_by_hand_is_told_to_use_the_service(self):
        self.release()
        self.client.post('/site/updates/check', headers=self.admin)
        with mock.patch.dict(os.environ, {engine.SUPERVISOR_ENV: ''}):
            install = self.client.get('/site/updates', headers=self.admin).get_json()['install']
            refused = self.client.post('/site/updates/install', json={'version': 'v6.1.0'}, headers=self.admin)
        self.assertFalse(install['can_install'])
        self.assertIn('service start', install['reason'])
        self.assertIn('update --from', install['reason'])
        self.assertEqual(refused.status_code, 409)

    def test_a_program_folder_the_server_may_not_write_is_said(self):
        with mock.patch.object(engine, 'can_change_versions', lambda root: (False, root)):
            install = update_install.capability()
        self.assertFalse(install['can_install'])
        self.assertIn('may not write', install['reason'])


class OfflineTests(Installed):
    def upload(self, archive, sums=..., signature=None, name=None):
        with open(archive, 'rb') as f:
            content = f.read()
        data = {'file': (io.BytesIO(content), name or os.path.basename(archive))}
        if sums is ...:
            sums = fake.sums_for(archive)
        if sums is not None:
            data['sums'] = (io.BytesIO(sums), 'SHA256SUMS')
        if signature is not None:
            data['signature'] = (io.BytesIO(signature), 'SHA256SUMS.sig')
        return self.client.post('/site/updates/upload', data=data, headers=self.admin,
                                content_type='multipart/form-data')

    def archive(self, version='v6.1.0', tag=None):
        tree = fake.make_tree(os.path.join(self.tmp, 'build', version), version, tag=tag)
        return fake.pack(tree, os.path.join(self.tmp, 'out'), version, TAG)

    def test_a_release_brought_as_files_is_installed_without_asking_anybody(self):
        answer = self.upload(self.archive())
        self.assertEqual(answer.status_code, 200, answer.get_json())
        body = answer.get_json()
        self.assertEqual(body['uploaded'], {'version': 'v6.1.0', 'trust': 'checksum'})
        self.assertEqual(body['install']['staged'], ['v6.1.0'])
        self.assertEqual(engine.current_name(self.root), 'v6.0.0')
        with mock.patch.object(update_install, '_backups'):
            job = update_install.start_install('v6.1.0', by='ana', directory=self.experiment, delay=0, wait=True)
        self.assertEqual(job['step'], 'restarting')
        self.assertEqual(engine.read_pending(self.root)['to'], 'v6.1.0')
        self.assertEqual(self.server.asked, [])                      # nobody was contacted

    def test_without_the_list_of_checksums_nothing_is_unpacked(self):
        answer = self.upload(self.archive(), sums=None)
        self.assertEqual(answer.status_code, 400)
        self.assertIn('SHA256SUMS', answer.get_json()['message'])
        self.assertEqual([v['version'] for v in engine.installed_versions(self.root)], ['v6.0.0'])

    def test_a_file_that_is_not_the_one_listed_is_refused(self):
        archive = self.archive()
        for sums in ((b'0' * 64) + b'  ' + os.path.basename(archive).encode(), b'', b'junk'):
            answer = self.upload(archive, sums=sums)
            self.assertEqual(answer.status_code, 400, sums)
        answer = self.upload(archive, name='renamed.zip')
        self.assertEqual(answer.status_code, 400)
        self.assertIn('keep the name', answer.get_json()['message'])
        self.assertEqual([v['version'] for v in engine.installed_versions(self.root)], ['v6.0.0'])
        self.assertFalse(os.path.isdir(os.path.join(os.environ['WEBDAQ_HOME'], update_install.DOWNLOADS)))

    def test_a_file_for_another_kind_of_computer_is_refused(self):
        other = 'windows-x64' if TAG != 'windows-x64' else 'linux-x86_64'
        answer = self.upload(self.archive(tag=other))
        self.assertEqual(answer.status_code, 400)
        self.assertIn('another kind of computer', answer.get_json()['message'])

    def test_with_a_key_the_signature_comes_with_it(self):
        archive = self.archive()
        with mock.patch.object(engine, 'trusted_keys', lambda path=None: fake.TEST_KEYS):
            self.assertEqual(self.upload(archive).status_code, 400)
            answer = self.upload(archive, signature=fake.sign(fake.sums_for(archive)))
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.get_json()['uploaded']['trust'], 'signed')

    def test_a_request_without_a_file_is_a_400(self):
        for data in ({}, {'sums': (io.BytesIO(b'x'), 'SHA256SUMS')}):
            answer = self.client.post('/site/updates/upload', data=data, headers=self.admin,
                                      content_type='multipart/form-data')
            self.assertEqual(answer.status_code, 400)
        self.assertEqual(self.client.post('/site/updates/upload', json={'file': 'x'}, headers=self.admin).status_code, 400)


class GoBackTests(Installed):
    def test_going_back_asks_the_supervisor_for_the_version_before(self):
        fake.make_tree(os.path.join(self.root, 'versions', 'v5.9.0'), 'v5.9.0')
        state = engine.read_state(self.root)
        state['previous'] = 'v5.9.0'
        engine.write_state(self.root, state)
        self.assertEqual(self.client.get('/site/updates', headers=self.admin).get_json()['install']['previous'], 'v5.9.0')
        answer = self.client.post('/site/updates/go-back', headers=self.admin)
        self.assertEqual(answer.status_code, 202)
        self.assertEqual(answer.get_json()['going_back'], {'version': 'v5.9.0'})
        deadline = time.time() + 30
        while not self.restart.called and time.time() < deadline:
            time.sleep(0.05)
        self.restart.assert_called_once()
        pending = engine.read_pending(self.root)
        self.assertEqual((pending['to'], pending['kind']), ('v5.9.0', 'go_back'))

    def test_with_nothing_to_go_back_to_it_says_so(self):
        answer = self.client.post('/site/updates/go-back', headers=self.admin)
        self.assertEqual(answer.status_code, 409)
        self.assertIn('no earlier version', answer.get_json()['message'])

    def test_the_page_is_told_how_the_last_change_ended(self):
        state = engine.read_state(self.root)
        state['last'] = {'result': 'rolled_back', 'kind': 'update', 'from': 'v6.0.0', 'to': 'v6.1.0',
                         'at': '2026-12-01T03:00:10Z', 'reason': 'it did not answer as version v6.1.0 within 300 s'}
        engine.write_state(self.root, state)
        last = self.client.get('/site/updates', headers=self.admin).get_json()['install']['last']
        self.assertEqual((last['result'], last['to']), ('rolled_back', 'v6.1.0'))
        self.assertIn('did not answer', last['reason'])


class ChannelTests(Installed):
    def test_the_stable_channel_ignores_pre_releases(self):
        self.release('v6.1.0')
        self.release('v6.2.0-rc1', prerelease=True)
        self.assertEqual(updates.check()['latest'], 'v6.1.0')
        self.assertTrue(self.server.asked[-1].endswith('/releases/latest'))

    def test_the_pre_release_channel_takes_the_newest_of_all(self):
        self.release('v6.2.0-rc1', prerelease=True)
        self.release('v6.1.0')
        self.release('v6.2.0-rc2', prerelease=True)
        answer = self.client.put('/site/updates/settings', json={'channel': 'prerelease'}, headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        status = updates.check()
        self.assertEqual((status['latest'], status['channel'], status['comparison']), ('v6.2.0-rc2', 'prerelease', 'newer'))
        self.assertEqual(update_install.describe(status)['target']['file'], engine.artefact_name('v6.2.0-rc2'))

    def test_a_pinned_version_is_the_only_one_offered(self):
        self.release('v6.1.0')
        self.release('v6.2.0')
        update_install.save_settings({'pinned': 'v6.1.0'})
        status = updates.check()
        self.assertEqual((status['latest'], status['pinned']), ('v6.1.0', 'v6.1.0'))
        self.assertTrue(self.server.asked[-1].endswith('/releases/tags/v6.1.0'))
        update_install.save_settings({'pinned': None})
        self.assertIsNone(updates.status()['latest'])                # an answer about another question
        self.assertEqual(updates.check()['latest'], 'v6.2.0')

    def test_a_pinned_version_that_was_never_released_is_could_not_check(self):
        update_install.save_settings({'pinned': 'v8.0.0'})
        status = updates.check()
        self.assertIs(status['ok'], False)
        self.assertIsNone(status['latest'])

    def test_settings_are_checked_and_a_damaged_file_is_the_defaults(self):
        for bad in ({'channel': 'nightly'}, {'pinned': 'latest'}, {'pinned': 6}, {'health_minutes': 0},
                    {'health_minutes': 61}, {'health_minutes': True}, {'health_minutes': '5'}, {'other': 1}):
            answer = self.client.put('/site/updates/settings', json=bad, headers=self.admin)
            self.assertEqual(answer.status_code, 400, bad)
            self.assertTrue(answer.get_json()['message'])
        for body in ('[]', '"x"', 'not json'):
            answer = self.client.put('/site/updates/settings', data=body, headers=self.admin,
                                     content_type='application/json')
            self.assertEqual(answer.status_code, 400, body)
        os.makedirs(os.environ['WEBDAQ_HOME'], exist_ok=True)
        with open(os.path.join(os.environ['WEBDAQ_HOME'], update_install.SETTINGS_FILE), 'wb') as f:
            f.write(b'{"channel": 5, "pinned": "../x", "health_minutes": "long", "schedule": {"at": "soon"}}')
        self.assertEqual(update_install.settings(), {'channel': 'stable', 'pinned': None, 'health_minutes': 5,
                                                     'schedule': None, 'schedule_result': None})


class ScheduleTests(Installed):
    def plan(self, minutes=60):
        at = (datetime.now() + timedelta(minutes=minutes)).strftime('%Y-%m-%dT%H:%M')
        answer = self.client.put('/site/updates/schedule', json={'version': 'v6.1.0', 'at': at}, headers=self.admin)
        return at, answer

    def test_nothing_is_installed_before_its_time(self):
        self.release()
        at, answer = self.plan()
        self.assertEqual(answer.status_code, 200)
        self.assertEqual(answer.get_json()['install']['settings']['schedule'],
                         {'version': 'v6.1.0', 'at': at, 'by': 'test-admin'})
        self.assertIsNone(update_install.run_schedule())
        self.nothing_changed()

    def test_at_its_time_it_is_installed_like_any_other(self):
        self.release()
        at, _ = self.plan()
        due = datetime.strptime(at, '%Y-%m-%dT%H:%M') + timedelta(seconds=20)
        with mock.patch.object(update_install, '_backups'), \
                mock.patch.object(update_install.os, 'getcwd', return_value=self.experiment):
            self.assertEqual(update_install.run_schedule(now=due, wait=True), 'started')
        self.restart.assert_called_once()
        self.assertEqual(engine.read_pending(self.root)['to'], 'v6.1.0')
        settings = update_install.settings()
        self.assertIsNone(settings['schedule'])
        self.assertEqual(settings['schedule_result']['result'], 'started')
        self.assertIsNone(update_install.run_schedule(now=due + timedelta(minutes=5)))     # once

    def test_with_a_run_going_at_that_time_it_is_not_installed(self):
        self.release()
        at, _ = self.plan()
        self.run_going = True
        due = datetime.strptime(at, '%Y-%m-%dT%H:%M')
        self.assertEqual(update_install.run_schedule(now=due), 'not_installed')
        result = update_install.settings()['schedule_result']
        self.assertEqual(result['result'], 'not_installed')
        self.assertIn('a run was going', result['message'])
        self.assertIsNone(update_install.settings()['schedule'])
        self.nothing_changed()

    def test_a_time_that_passed_while_the_server_was_off_is_not_caught_up_on(self):
        self.release()
        at, _ = self.plan()
        late = datetime.strptime(at, '%Y-%m-%dT%H:%M') + timedelta(hours=3)
        self.assertEqual(update_install.run_schedule(now=late), 'not_installed')
        self.assertIn('was not running', update_install.settings()['schedule_result']['message'])
        self.nothing_changed()

    def test_a_plan_can_be_cancelled_and_bad_ones_are_refused(self):
        self.release()
        self.plan()
        answer = self.client.delete('/site/updates/schedule', headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        self.assertIsNone(answer.get_json()['install']['settings']['schedule'])
        for body in ({'version': 'v6.1.0', 'at': '2020-01-01T03:00'}, {'version': 'v6.1.0', 'at': 'tonight'},
                     {'version': 'v6.1.0'}, {'at': '2030-01-01T03:00'}, {'version': '<v>', 'at': '2030-01-01T03:00'}):
            answer = self.client.put('/site/updates/schedule', json=body, headers=self.admin)
            self.assertEqual(answer.status_code, 400, body)
        with mock.patch.object(engine, 'kind', lambda top=None: 'checkout'):
            _, answer = self.plan()
        self.assertEqual(answer.status_code, 409)

    def test_the_watcher_is_started_by_the_server_only(self):
        with mock.patch.object(update_install, 'start') as started:
            create_app()
        started.assert_not_called()


class WhoMayTests(Installed):
    def test_only_an_administrator_of_the_installation_and_never_a_token(self):
        routes = (('put', '/site/updates/settings'), ('post', '/site/updates/install'),
                  ('post', '/site/updates/upload'), ('post', '/site/updates/go-back'),
                  ('put', '/site/updates/schedule'), ('delete', '/site/updates/schedule'))
        for method, path in routes:
            call = getattr(self.client, method)
            self.assertEqual(call(path, json={}).status_code, 401, path)
            self.assertEqual(call(path, json={}, headers=self.operator).status_code, 403, path)
        from app.utils.jwt_utils import closed_to_tokens
        for rule in self.app.url_map.iter_rules():
            if rule.endpoint.startswith('updates.'):
                self.assertTrue(closed_to_tokens(rule.endpoint), rule.endpoint)
        self.nothing_changed()

    def test_every_action_has_its_sentence_in_the_audit_trail(self):
        from app.services import audit
        for endpoint in ('updates.set_update_settings', 'updates.install_update', 'updates.upload_update',
                         'updates.go_back', 'updates.set_schedule', 'updates.delete_schedule'):
            self.assertIn(endpoint, audit.SENTENCES)
        said = audit.sentence('updates.install_update', 202, {}, {'version': 'v6.1.0'})
        self.assertEqual(said, 'Installed version v6.1.0 of WebDAQ: the DAQ server restarts')
        self.assertEqual(audit.sentence('updates.install_update', 409, {}, {'version': 'v6.1.0'}),
                         'Asked to install version v6.1.0 of WebDAQ')
        self.assertIn('2026-12-02T03:00', audit.sentence('updates.set_schedule', 200, {},
                                                         {'version': 'v6.1.0', 'at': '2026-12-02T03:00'}))

    def test_the_settings_file_is_backed_up_and_has_a_redaction_policy(self):
        from app.services import backup, redaction
        update_install.save_settings({'channel': 'prerelease'})
        made = backup.backup_installation_settings()
        self.assertTrue([p for p in made if os.path.basename(p).startswith('updates-')])
        self.assertTrue(redaction.included(redaction.policy_for('installation', update_install.SETTINGS_FILE)))


@unittest.skipIf(os.name == 'nt', 'the fake interpreter is a shell script; on Windows the CI installs the real thing')
class WithRealProcessesTests(unittest.TestCase):
    """scripts/webdaq_deploy.py `supervise`, unchanged, running fake servers
    as real processes: it switches, watches and goes back."""

    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix='webdaq-supervise-test.'))
        self.root = os.path.join(self.tmp, 'root')
        os.makedirs(os.path.join(self.root, engine.VERSIONS))
        engine.write_json(os.path.join(self.root, engine.LAYOUT_FILE), {'layout': 1, 'kind': 'linux-package'})
        self.add('v6.0.0')
        engine.default_links().point(os.path.join(self.root, engine.CURRENT),
                                     os.path.join(self.root, engine.VERSIONS, 'v6.0.0'))
        self.port = fake.free_port()
        self.env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': os.path.join(self.tmp, 'home')})
        self.env.start()
        real = deploy.versions_step
        self.step = mock.patch.object(deploy, 'versions_step', lambda arguments: real(
            arguments, root=self.root, settle_s=0.6, poll_s=0.1, log=self.log.append))
        self.step.start()
        self.log = []
        self.result = []
        current = os.path.join(self.root, engine.CURRENT)
        self.thread = threading.Thread(daemon=True, target=lambda: self.result.append(deploy.supervise(
            engine.python_of(current), [os.path.join(current, 'server', 'main.py'), '--port', str(self.port)],
            first_wait=0.2, longest_wait=0.5)))

    def tearDown(self):
        self.get('/stop')
        self.thread.join(20)
        self.step.stop()
        self.env.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def add(self, version, behaviour='good'):
        return fake.make_tree(os.path.join(self.root, engine.VERSIONS, version), version, behaviour=behaviour,
                              runnable=True)

    def get(self, path='/api/server-control'):
        try:
            with urllib.request.urlopen(f'http://127.0.0.1:{self.port}{path}', timeout=2) as r:
                return json.loads(r.read().decode())
        except (OSError, ValueError):
            return None

    def wait_for(self, condition, seconds=30):
        deadline = time.time() + seconds
        while time.time() < deadline:
            if condition():
                return True
            time.sleep(0.1)
        return False

    def serving(self, version):
        return lambda: (self.get() or {}).get('version') == version

    def test_an_update_and_then_one_that_never_comes_up(self):
        self.thread.start()
        self.assertTrue(self.wait_for(self.serving('v6.0.0')), self.log)
        # Started by a supervisor that can switch versions: the server is told.
        self.assertEqual(self.get()['supervised'], '1')

        # A good one.
        self.add('v6.1.0')
        engine.request_switch(self.root, 'v6.1.0', requested_by='ana', timeout_s=60)
        self.get('/restart')                                         # the server exits asking to be started again
        self.assertTrue(self.wait_for(self.serving('v6.1.0')), self.log)
        self.assertTrue(self.wait_for(lambda: (engine.read_state(self.root)['last'] or {}).get('result') == 'done'),
                        self.log)
        self.assertEqual(engine.describe(self.root)['previous'], 'v6.0.0')

        # One that is there and never answers: the supervisor ends it and the
        # version that worked is serving again, without anybody doing anything.
        self.add('v6.2.0', behaviour='never')
        with mock.patch.object(engine, 'MIN_HEALTH_TIMEOUT_S', 3):
            engine.request_switch(self.root, 'v6.2.0', requested_by='ana', timeout_s=3)
            self.get('/restart')
            self.assertTrue(self.wait_for(
                lambda: (engine.read_state(self.root)['last'] or {}).get('result') == 'rolled_back'), self.log)
        self.assertTrue(self.wait_for(self.serving('v6.1.0')), self.log)
        self.assertEqual(engine.current_name(self.root), 'v6.1.0')
        self.assertEqual(engine.describe(self.root)['previous'], 'v6.0.0')

        # One that crashes at every start.
        self.add('v6.3.0', behaviour='crash')
        with mock.patch.object(engine, 'MIN_HEALTH_TIMEOUT_S', 2):
            engine.request_switch(self.root, 'v6.3.0', requested_by='ana', timeout_s=2)
            self.get('/restart')
            self.assertTrue(self.wait_for(
                lambda: (engine.read_state(self.root)['last'] or {}).get('to') == 'v6.3.0'
                and engine.read_state(self.root)['last']['result'] == 'rolled_back'), self.log)
        self.assertTrue(self.wait_for(self.serving('v6.1.0')), self.log)

        # Stopped on purpose, the supervisor ends too.
        self.get('/stop')
        self.thread.join(20)
        self.assertEqual(self.result, [0])


if __name__ == '__main__':
    unittest.main()
