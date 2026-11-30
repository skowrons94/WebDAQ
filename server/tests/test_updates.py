"""
Whether a newer release exists (services/updates.py, routes/updates.py).

* Versions are compared carefully: a checkout ahead of its tag is not behind
  it, a pre-release comes before its release, and what is not a version is
  "cannot compare", never "up to date".
* The request names the repository and nothing of this installation.
* Any failure is "could not check", quietly.
* It is the installation's setting, on by default, changed and seen by
  administrators only; switched off, nobody is contacted — not even on demand.
* Nothing here contacts anybody: the request is replaced in every test.
"""

import io
import json
import os
import tempfile
import unittest
import urllib.error
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_account

from app import create_app                              # noqa: E402
from app.services import site, updates                  # noqa: E402
from app.utils.jwt_utils import generate_token          # noqa: E402


class VersionTests(unittest.TestCase):
    def test_versions_are_ordered_as_people_read_them(self):
        ordered = ['v5.9', 'v5.10', 'v6.0-alpha1', 'v6.0-beta2', 'v6.0-rc1', 'v6.0-rc2', 'v6.0',
                   'v6.0-3-gabc1234', 'v6.0-12-gabc1234', 'v6.0.1', 'v6.1-rc1', 'v6.1', 'v10.0']
        parsed = [updates.parse_version(v) for v in ordered]
        self.assertNotIn(None, parsed)
        self.assertEqual(parsed, sorted(parsed))
        self.assertEqual(len(set(parsed)), len(parsed))

    def test_the_same_version_written_differently_is_the_same(self):
        for a, b in (('v6.0', '6.0'), ('v6.0', 'v6.0.0'), ('v6.0', 'v6.0-dirty'), ('v6.1-rc1', 'v6.1rc1'),
                     ('v6.1-rc1', 'V6.1-RC1'), ('v6.0-12-gabc1234', 'v6.0-12-gabc1234-dirty'), ('v6.0', ' v6.0\n')):
            self.assertEqual(updates.parse_version(a), updates.parse_version(b), (a, b))

    def test_what_is_not_a_version_is_not_guessed_at(self):
        for text in ('unknown', '', 'abc1234', 'abc1234-dirty', '0123456789abcdef', '20261130', 'main',
                     'v6.0 and more', 'v6.0-12-gXYZ', 'six', None, 6.0, ['v6.0'], 'v1.2.3.4.5'):
            self.assertIsNone(updates.parse_version(text), text)

    def test_a_newer_release_is_newer(self):
        for running, latest in (('v6.0', 'v6.1'), ('v6.0', 'v6.0.1'), ('v5.9', 'v5.10'), ('v6.0-12-gabc1234', 'v6.1'),
                                ('v6.1-rc1', 'v6.1'), ('v6.1-rc1-4-gabc1234-dirty', 'v6.1'), ('v5.0', 'v10.0')):
            self.assertEqual(updates.compare(running, latest), 'newer', (running, latest))

    def test_running_the_release_or_something_ahead_of_it_is_current(self):
        for running, latest in (('v6.1', 'v6.1'), ('v6.1-dirty', 'v6.1'), ('v6.1-12-gabc1234', 'v6.1'),
                                ('v6.2-rc1', 'v6.1'), ('v7.0', 'v6.1'), ('6.1.0', 'v6.1')):
            self.assertEqual(updates.compare(running, latest), 'current', (running, latest))

    def test_an_unknown_version_is_never_called_up_to_date(self):
        for running, latest in (('unknown', 'v6.1'), ('abc1234', 'v6.1'), ('v6.1', 'nightly'), ('', ''), (None, None)):
            self.assertEqual(updates.compare(running, latest), 'unknown', (running, latest))

    def test_pre_releases_are_recognised(self):
        self.assertTrue(updates.is_prerelease('v6.1-rc1'))
        self.assertTrue(updates.is_prerelease('v6.1-beta2-3-gabc1234'))
        self.assertFalse(updates.is_prerelease('v6.1'))
        self.assertFalse(updates.is_prerelease('v6.1-3-gabc1234'))
        self.assertFalse(updates.is_prerelease('unknown'))


class Answer(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def release(**fields):
    body = {'tag_name': 'v6.1', 'html_url': 'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1',
            'draft': False, 'prerelease': False, **fields}
    return Answer(json.dumps(body).encode())


class InItsOwnInstallation(unittest.TestCase):
    def setUp(self):
        # ignore_cleanup_errors: on Windows an app created by a test still has
        # its accounts database open when the directory is removed.
        self._tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self._env = mock.patch.dict(os.environ, {'WEBDAQ_HOME': os.path.join(self._tmp.name, 'home')})
        self._env.start()
        self._version = mock.patch.object(updates, '_running_version', 'v6.0-12-gabc1234')
        self._version.start()
        self._state = mock.patch.dict(updates._state, {'checked_at': None, 'ok': None, 'problem': None,
                                                       'repository': None, 'latest': None, 'url': None})
        self._state.start()

    def tearDown(self):
        self._state.stop()
        self._version.stop()
        self._env.stop()
        self._tmp.cleanup()


class CheckTests(InItsOwnInstallation):
    def test_before_any_check_it_says_what_runs_and_that_it_has_not_asked(self):
        status = updates.status()
        self.assertEqual(status['running'], 'v6.0-12-gabc1234')
        self.assertTrue(status['enabled'])
        self.assertEqual(status['repository'], 'skowrons94/WebDAQ')
        self.assertIsNone(status['checked_at'])
        self.assertIsNone(status['latest'])
        self.assertIsNone(status['comparison'])

    def test_a_newer_release_is_reported_with_the_link_to_its_notes(self):
        with mock.patch('urllib.request.urlopen', return_value=release()):
            status = updates.check()
        self.assertTrue(status['ok'])
        self.assertEqual(status['latest'], 'v6.1')
        self.assertEqual(status['comparison'], 'newer')
        self.assertEqual(status['url'], 'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1')
        self.assertIsNotNone(status['checked_at'])
        self.assertEqual(updates.status(), status)

    def test_the_request_says_nothing_about_this_installation(self):
        with mock.patch('urllib.request.urlopen', return_value=release()) as opened:
            updates.check()
        (request,), kwargs = opened.call_args
        self.assertEqual(request.full_url, 'https://api.github.com/repos/skowrons94/WebDAQ/releases/latest')
        self.assertEqual(request.get_method(), 'GET')
        self.assertIsNone(request.data)
        self.assertEqual({k.lower(): v for k, v in request.header_items()},
                         {'user-agent': 'WebDAQ-update-check', 'accept': 'application/vnd.github+json'})
        self.assertLessEqual(kwargs['timeout'], 10)
        sent = request.full_url + ' '.join(v for _, v in request.header_items())
        for private in ('v6.0-12', 'abc1234', os.environ['WEBDAQ_HOME'], os.getcwd(), 'LUNADAQ'):
            self.assertNotIn(private, sent)

    def test_a_fork_asks_its_own_repository(self):
        site.save({'update_repository': 'some-lab/WebDAQ-fork'})
        answer = release(html_url='https://github.com/some-lab/WebDAQ-fork/releases/tag/v6.1')
        with mock.patch('urllib.request.urlopen', return_value=answer) as opened:
            status = updates.check()
        self.assertEqual(opened.call_args[0][0].full_url,
                         'https://api.github.com/repos/some-lab/WebDAQ-fork/releases/latest')
        self.assertEqual(status['url'], 'https://github.com/some-lab/WebDAQ-fork/releases/tag/v6.1')

    def test_an_answer_about_another_repository_is_forgotten_when_it_changes(self):
        with mock.patch('urllib.request.urlopen', return_value=release()):
            updates.check()
        site.save({'update_repository': 'some-lab/WebDAQ-fork'})
        status = updates.status()
        self.assertIsNone(status['latest'])
        self.assertIsNone(status['checked_at'])

    def test_no_way_out_of_the_network_is_could_not_check_and_nothing_louder(self):
        for failure in (urllib.error.URLError('no route to host'), TimeoutError('timed out'), OSError('refused'),
                        urllib.error.HTTPError('u', 403, 'rate limited', {}, None), ValueError('not JSON')):
            with mock.patch('urllib.request.urlopen', side_effect=failure):
                with self.assertNoLogs('app.services.updates', level='INFO'):
                    status = updates.check()
            self.assertIs(status['ok'], False, failure)
            self.assertIn('Could not check', status['message'])
            self.assertIsNone(status['latest'])
            self.assertIsNone(status['comparison'])

    def test_a_repository_without_a_release_is_said(self):
        with mock.patch('urllib.request.urlopen',
                        side_effect=urllib.error.HTTPError('u', 404, 'Not Found', {}, None)):
            status = updates.check()
        self.assertIs(status['ok'], False)
        self.assertIn('no release', status['message'])

    def test_a_failure_after_a_good_answer_does_not_keep_showing_the_old_one_as_fresh(self):
        with mock.patch('urllib.request.urlopen', return_value=release()):
            updates.check()
        with mock.patch('urllib.request.urlopen', side_effect=OSError('offline')):
            status = updates.check()
        self.assertIs(status['ok'], False)
        self.assertIsNone(status['latest'])

    def test_an_answer_that_is_not_a_release_is_could_not_check(self):
        for body in (b'[]', b'"text"', b'{}', b'{"tag_name": 5}', b'not json', b'{"tag_name": "<script>"}',
                     json.dumps({'tag_name': 'v' + '1' * 80}).encode()):
            with mock.patch('urllib.request.urlopen', return_value=Answer(body)):
                status = updates.check()
            self.assertIs(status['ok'], False, body)
        with mock.patch('urllib.request.urlopen', return_value=Answer(b' ' * (updates.MAX_ANSWER_BYTES + 10))):
            self.assertIs(updates.check()['ok'], False)

    def test_a_pre_release_or_a_draft_is_not_offered(self):
        for fields in ({'prerelease': True}, {'draft': True}, {'tag_name': 'v6.1-rc1'}):
            with mock.patch('urllib.request.urlopen', return_value=release(**fields)):
                status = updates.check()
            self.assertIsNone(status['latest'], fields)

    def test_a_link_that_does_not_lead_to_the_repositorys_releases_is_replaced(self):
        for url in ('https://evil.example.org/x', 'javascript:alert(1)', 5, None,
                    'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1"><script>',
                    'https://github.com/someone-else/WebDAQ/releases/tag/v6.1'):
            with mock.patch('urllib.request.urlopen', return_value=release(html_url=url)):
                status = updates.check()
            self.assertEqual(status['url'], 'https://github.com/skowrons94/WebDAQ/releases/tag/v6.1', url)

    def test_an_installation_whose_version_is_unknown_is_told_the_latest_without_a_verdict(self):
        with mock.patch.object(updates, '_running_version', 'unknown'), \
                mock.patch('urllib.request.urlopen', return_value=release()):
            status = updates.check()
        self.assertEqual(status['latest'], 'v6.1')
        self.assertEqual(status['comparison'], 'unknown')


class WatcherTests(InItsOwnInstallation):
    def run_once(self):
        """One turn of the daily loop: the first wait passes, the second ends it."""
        waits = iter([False, True])
        with mock.patch.object(updates._stop, 'wait', side_effect=lambda timeout: next(waits)):
            updates._watch()

    def test_once_a_day_it_asks(self):
        with mock.patch('urllib.request.urlopen', return_value=release()) as opened:
            self.run_once()
        self.assertEqual(opened.call_count, 1)
        self.assertEqual(updates.status()['latest'], 'v6.1')
        self.assertGreaterEqual(updates.CHECK_EVERY_S, 24 * 3600)

    def test_switched_off_nobody_is_contacted(self):
        site.save({'update_check': False})
        with mock.patch('urllib.request.urlopen', return_value=release()) as opened:
            self.run_once()
        opened.assert_not_called()
        self.assertFalse(updates.status()['enabled'])

    def test_a_failure_in_it_is_never_the_servers_problem(self):
        with mock.patch.object(updates, 'check', side_effect=RuntimeError('anything')):
            self.run_once()

    def test_creating_the_application_starts_no_watcher_and_contacts_nobody(self):
        with mock.patch('urllib.request.urlopen', side_effect=AssertionError('contacted')) as opened, \
                mock.patch.object(updates, 'start') as started:
            create_app()
        opened.assert_not_called()
        started.assert_not_called()


class SettingTests(InItsOwnInstallation):
    def test_it_is_on_by_default_for_the_projects_repository(self):
        settings = site.load()
        self.assertIs(settings['update_check'], True)
        self.assertEqual(settings['update_repository'], 'skowrons94/WebDAQ')

    def test_it_is_switched_off_and_the_rest_stays(self):
        site.save({'name': 'Felsenkeller DAQ', 'modules': {'elog': False}})
        site.save({'update_check': False})
        settings = site.load()
        self.assertIs(settings['update_check'], False)
        self.assertEqual(settings['name'], 'Felsenkeller DAQ')
        self.assertFalse(settings['modules']['elog'])
        site.save({'name': 'Other'})
        self.assertIs(site.load()['update_check'], False)

    def test_refusals(self):
        for bad in ({'update_check': 'no'}, {'update_check': 0}, {'update_check': None},
                    {'update_repository': 'no-slash'}, {'update_repository': 'a/b/c'},
                    {'update_repository': 'https://github.com/a/b'}, {'update_repository': '../x/y'},
                    {'update_repository': 'a/b?x=1'}, {'update_repository': 5}, {'update_repository': ''},
                    {'update_repository': 'a b/c'}):
            with self.assertRaises(site.SiteError, msg=bad):
                site.save(bad)

    def test_a_file_edited_into_nonsense_keeps_the_rest_and_the_defaults(self):
        os.makedirs(os.environ['WEBDAQ_HOME'], exist_ok=True)
        with open(os.path.join(os.environ['WEBDAQ_HOME'], 'site.json'), 'w') as f:
            json.dump({'name': 'Kept', 'update_check': 'perhaps', 'update_repository': ['x']}, f)
        settings = site.load()
        self.assertEqual(settings['name'], 'Kept')
        self.assertIs(settings['update_check'], True)
        self.assertEqual(settings['update_repository'], 'skowrons94/WebDAQ')


class RouteTests(InItsOwnInstallation):
    @classmethod
    def setUpClass(cls):
        cls.app = create_app()
        with cls.app.app_context():
            cls.admin = {'Authorization': f'Bearer {generate_token(test_account())}'}
            cls.operator = {'Authorization': f"Bearer {generate_token(test_account('operator'))}"}
        cls.client = cls.app.test_client()

    def test_only_an_administrator_sees_it_or_asks(self):
        with mock.patch('urllib.request.urlopen', return_value=release()) as opened:
            self.assertEqual(self.client.get('/site/updates').status_code, 401)
            self.assertEqual(self.client.get('/site/updates', headers=self.operator).status_code, 403)
            self.assertEqual(self.client.post('/site/updates/check').status_code, 401)
            self.assertEqual(self.client.post('/site/updates/check', headers=self.operator).status_code, 403)
            opened.assert_not_called()
            self.assertEqual(self.client.get('/site/updates', headers=self.admin).status_code, 200)
            opened.assert_not_called()                       # looking asks nobody
        self.assertNotIn('update_check', self.client.get('/site').get_json())

    def test_an_administrator_asks_now(self):
        with mock.patch('urllib.request.urlopen', return_value=release()):
            answer = self.client.post('/site/updates/check', headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        body = answer.get_json()
        self.assertEqual((body['running'], body['latest'], body['comparison']), ('v6.0-12-gabc1234', 'v6.1', 'newer'))
        self.assertEqual(self.client.get('/site/updates', headers=self.admin).get_json()['latest'], 'v6.1')

    def test_an_offline_laboratory_gets_an_answer_not_an_error(self):
        with mock.patch('urllib.request.urlopen', side_effect=OSError('offline')):
            answer = self.client.post('/site/updates/check', headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        self.assertIn('Could not check', answer.get_json()['message'])

    def test_switched_off_it_is_not_asked_even_on_demand(self):
        answer = self.client.put('/site/settings', json={'update_check': False}, headers=self.admin)
        self.assertEqual(answer.status_code, 200)
        self.assertIs(answer.get_json()['update_check'], False)
        with mock.patch('urllib.request.urlopen', return_value=release()) as opened:
            refused = self.client.post('/site/updates/check', headers=self.admin)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('switched off', refused.get_json()['message'])
        opened.assert_not_called()

    def test_a_bad_setting_is_a_400_that_says_why(self):
        answer = self.client.put('/site/settings', json={'update_repository': 'not a repository'}, headers=self.admin)
        self.assertEqual(answer.status_code, 400)
        self.assertIn('owner/name', answer.get_json()['message'])


if __name__ == '__main__':
    unittest.main()
