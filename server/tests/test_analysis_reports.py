"""
Saved analyses: a finished result kept in the experiment, with its history.

* a report is made from a finished job of this server, never from a result
  the browser sends; a job that is not finished cannot be saved;
* saving again adds a version and keeps the older ones;
* a version says it is out of date when a file it read changed or went, or the
  charge or parameters of a run it used changed;
* anyone may read; a viewer may not save; only the author or an administrator
  deletes; names, kinds and sizes are checked.
"""

import os
import unittest
from datetime import datetime, timedelta

import tests  # noqa: F401  (scratch installation directory and run database)

from app import db                                           # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.routes import analysis as analysis_routes           # noqa: E402
from app.services import analysis_reports, audit   # noqa: E402
from app.runs import files as run_data   # noqa: E402
from tests.test_api_tokens import WithTokens                 # noqa: E402


def result_for(run, path, charge=12.5):
    stat = os.stat(path)
    return {'nodes': {'yield': {'value': 3.2}}, 'plots': [], 'warnings': [], 'notes': [],
            'workflow': {'version': 1, 'nodes': [], 'edges': []},
            'provenance': {str(run): {'metadata': {'run_number': run, 'charge_uC': charge, 'parameters': {}},
                                      'files': [{'name': os.path.basename(path), 'bytes': stat.st_size,
                                                 'mtime_ns': stat.st_mtime_ns}]}}}


class Reports(WithTokens):
    def setUp(self):
        super().setUp()
        audit.refused_limit.clear()
        t0 = datetime.now() - timedelta(hours=2)
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=7, start_time=t0, end_time=t0 + timedelta(hours=1),
                                       accumulated_charge=12.5))
            db.session.commit()
            folder = run_data.run_dir(7)
        os.makedirs(folder, exist_ok=True)
        self.root = os.path.join(folder, 'run7.root')
        with open(self.root, 'wb') as f:
            f.write(b'root file')
        self.addCleanup(analysis_routes._jobs.clear)

    def job(self, state='done', **result_kw):
        ident = f'job{len(analysis_routes._jobs)}'
        analysis_routes._jobs[ident] = {'id': ident, 'state': state, 'node': None,
                                        **({'result': result_for(7, self.root, **result_kw)} if state == 'done' else {})}
        return ident

    def post(self, url, body, auth=None, expect=201):
        r = self.client.post(url, headers=auth or self.olga, json=body)
        self.assertEqual(r.status_code, expect, r.get_json())
        return r.get_json()

    def test_save_open_and_add_a_version(self):
        report = self.post('/analysis/reports', {'name': '7Be yield', 'kind': 'yield', 'note': 'First scan',
                                                 'job_id': self.job()})
        self.assertEqual((report['name'], report['kind'], report['versions'], report['author']),
                         ('7Be yield', 'yield', 1, 'olga'))
        self.assertEqual(report['version']['runs'], [7])
        self.assertEqual(report['version']['out_of_date'], [])
        self.assertEqual(report['version']['result']['nodes']['yield']['value'], 3.2)

        # The same result again is no new version.
        self.post(f"/analysis/reports/{report['id']}/versions", {'job_id': self.job(), 'note': 'x'}, expect=409)
        again = self.post(f"/analysis/reports/{report['id']}/versions", {'job_id': self.job(charge=13.0), 'note': 'More runs'})
        self.assertEqual((again['versions'], again['latest']), (2, 2))
        self.assertEqual([h['version'] for h in again['history']], [1, 2])
        first = self.client.get(f"/analysis/reports/{report['id']}?version=1", headers=self.victor).get_json()
        self.assertEqual(first['version']['version'], 1)
        listing = self.client.get('/analysis/reports', headers=self.victor).get_json()
        self.assertEqual([r['name'] for r in listing['reports']], ['7Be yield'])
        self.assertIn('target_scan', listing['kinds'])
        self.assertTrue(os.path.isfile(os.path.join('analysis', 'reports', f"{report['id']}.json")))

    def test_out_of_date_when_the_data_changed(self):
        report = self.post('/analysis/reports', {'name': 'Yield', 'job_id': self.job()})
        with open(self.root, 'ab') as f:
            f.write(b' converted again')
        with self.app.app_context():
            RunMetadata.query.filter_by(run_number=7).update({'accumulated_charge': 20.0})
            db.session.commit()
        why = self.client.get(f"/analysis/reports/{report['id']}", headers=self.olga).get_json()['version']['out_of_date']
        self.assertEqual(len(why), 2)
        self.assertIn('run7.root changed', why[0])
        self.assertIn('charge changed', why[1])
        os.remove(self.root)
        why = self.client.get(f"/analysis/reports/{report['id']}", headers=self.olga).get_json()['version']['out_of_date']
        self.assertIn('is gone', why[0])

    def test_only_a_finished_job_and_checked_fields(self):
        self.post('/analysis/reports', {'name': 'x', 'job_id': self.job('running')}, expect=400)
        self.post('/analysis/reports', {'name': 'x', 'job_id': 'nope'}, expect=400)
        self.post('/analysis/reports', {'name': '', 'job_id': self.job()}, expect=400)
        self.post('/analysis/reports', {'name': 'x', 'kind': 'magic', 'job_id': self.job()}, expect=400)
        self.assertEqual(self.client.get('/analysis/reports/../../etc', headers=self.olga).status_code, 404)
        self.assertEqual(self.client.get('/analysis/reports/' + 'a' * 32, headers=self.olga).status_code, 404)

    def test_who_may_do_what(self):
        self.post('/analysis/reports', {'name': 'x', 'job_id': self.job()}, auth=self.victor, expect=403)
        report = self.post('/analysis/reports', {'name': 'Mine', 'job_id': self.job()})
        r = self.client.put(f"/analysis/reports/{report['id']}", headers=self.olga, json={'name': 'Renamed', 'kind': 'efficiency'})
        self.assertEqual((r.status_code, r.get_json()['name'], r.get_json()['kind']), (200, 'Renamed', 'efficiency'))
        self.make('otto', 'operator')
        otto = self.login('otto')
        self.assertEqual(self.client.delete(f"/analysis/reports/{report['id']}", headers=otto).status_code, 403)
        self.assertEqual(self.client.delete(f"/analysis/reports/{report['id']}", headers=self.olga).status_code, 200)
        self.assertEqual(self.client.get('/analysis/reports', headers=self.olga).get_json()['reports'], [])

    def test_a_result_too_large_is_refused(self):
        with unittest.mock.patch.object(analysis_reports, 'MAX_RESULT_BYTES', 100):
            out = self.post('/analysis/reports', {'name': 'x', 'job_id': self.job()}, expect=400)
        self.assertIn('MB', out['message'])

    def test_recorded_in_the_audit_trail(self):
        for endpoint in ('analysis.create_report', 'analysis.add_report_version',
                         'analysis.update_report', 'analysis.delete_report'):
            self.assertTrue(audit.covered(endpoint), endpoint)


if __name__ == '__main__':
    unittest.main()
