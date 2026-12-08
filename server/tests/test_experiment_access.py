"""
Every account opens every experiment, with its own role; what matters is the
record of who did what.

* a conf/access.json left from earlier versions (a members-only list) decides
  nothing: every account gets in with its own role;
* /me says the account's role, and no "member" question is asked;
* a run records who started it and who stopped it, by name.
"""

import json
import os
import shutil
import tempfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_accounts as base

from app import db                                          # noqa: E402
from app.models.run_metadata import RunMetadata             # noqa: E402

PASSWORD = base.PASSWORD


class InItsOwnExperiment(base.FreshInstallation):
    """A working directory per test: the access list is a file in it."""

    def setUp(self):
        self._cwd = os.getcwd()
        self._work = tempfile.TemporaryDirectory()
        os.makedirs(os.path.join(self._work.name, 'conf'))
        # The board list the suite runs with, where there is one.
        settings = os.path.join(self._cwd, 'conf', 'settings.json')
        if os.path.isfile(settings):
            shutil.copy(settings, os.path.join(self._work.name, 'conf', 'settings.json'))
        os.chdir(self._work.name)
        try:
            super().setUp()
        except Exception:
            os.chdir(self._cwd)
            raise

    def tearDown(self):
        # What a test registered to close (a store, an archive, a stand-in
        # server) is closed BEFORE the directories go: clean-ups otherwise run
        # after tearDown, and Windows does not remove a file that is open.
        self.doCleanups()
        from app.services import metric_store
        metric_store.close_store()
        try:
            super().tearDown()
        finally:
            os.chdir(self._cwd)
            self._work.cleanup()

    def me(self, auth):
        response = self.client.get('/me', headers=auth)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()


class EveryoneInEverything(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olga', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.olga, self.vera = (self.login(n) for n in ('ana', 'olga', 'vera'))

    def test_an_old_members_list_decides_nothing(self):
        with open(os.path.join('conf', 'access.json'), 'w', encoding='utf-8') as f:
            json.dump({'restricted': True, 'members': {'ana': 'viewer'}}, f)
        for auth, role in ((self.ana, 'admin'), (self.olga, 'operator'), (self.vera, 'viewer')):
            self.assertEqual(self.client.get('/data/runs', headers=auth).status_code, 200)
            me = self.client.get('/me', headers=auth).get_json()
            self.assertEqual(me['role'], role)
            self.assertNotIn('member', me)
        self.assertEqual(self.client.get('/experiment/access', headers=self.ana).status_code, 404)

    def test_a_run_records_who_started_and_who_stopped_it(self):
        from app.routes import experiment
        from app.runs import controller
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=5, username='olga'))
            db.session.commit()
        with mock.patch.object(controller.daq_mgr, 'is_running', return_value=True), \
             mock.patch.object(controller.daq_mgr, 'get_save_data', return_value=True), \
             mock.patch.object(controller.daq_mgr, 'get_run_number', return_value=5), \
             mock.patch.object(controller.daq_mgr, 'stop_board_monitoring'), \
             mock.patch.object(controller.daq_mgr, 'reacquire_digitizers'), \
             mock.patch.object(controller.daq_mgr, 'set_running_state'), \
             mock.patch.object(controller.spy_mgr, 'stop_spy'), \
             mock.patch.object(controller.caen_acq, 'stop'), \
             mock.patch('app.services.run_metadata_snapshot.sync_run_metadata_file'):
            r = self.client.post('/experiment/stop_run', headers=self.ana)
        self.assertEqual(r.status_code, 200, r.get_json())
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=5).first()
            self.assertEqual((run.username, run.stopped_by), ('olga', 'ana'))
            self.assertIsNotNone(run.end_time)
        detail = self.client.get('/data/runs/5', headers=self.vera).get_json()
        self.assertEqual(detail['stopped_by'], 'ana')
