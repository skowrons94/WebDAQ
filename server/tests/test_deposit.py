"""
Depositing runs in a data repository, against a stand-in for one.

Nothing here reaches the network: tests/fake_invenio.py answers on this
computer in the shape of the InvenioRDM API (Zenodo).

* The repository is the experiment's setting; its token is never sent back,
  never written to the trail, and never sent to another address.
* A deposit makes a draft with a reserved DOI, writes the dataset with that
  DOI in it, and sends the files; nothing is published.
* An upload that breaks off goes on from the file it stopped at.
* Publishing needs an administrator and an explicit confirmation; the DOI is
  then written to each run, its metadata.json and its RO-Crate.
* A record published on the repository itself is noticed; a new version of a
  published deposit is another record of the same family.
* Operators, viewers and API tokens cannot deposit.
"""

import hashlib
import io
import json
import os
import time
import unittest
import zipfile
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_export as base
from tests.fake_invenio import FakeInvenio, TOKEN

from app import db                                           # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.services import audit, backup, deposits, exports, repository   # noqa: E402

FORM = {
    'title': 'Alpha capture on 14N: runs 41 and 42',
    'description': 'Raw data and records.\n\nSecond paragraph with <b>angle brackets</b>.',
    'creators': [{'name': 'Maria Rossi', 'orcid': base.ORCID, 'affiliation': 'INFN LNGS'},
                 {'name': 'Bianchi, Luca'}],
    'keywords': ['nuclear astrophysics'], 'license': 'CC-BY-4.0', 'funding': ['ERC grant 123456'],
    'publication_date': '2026-04-01', 'version': '1.0',
    'related': [{'identifier': 'https://doi.org/10.1103/PhysRevC.1.1', 'relation': 'issupplementto'}],
    'collected_from': '2026-03-14', 'collected_to': '2026-03-15',
}


class DepositCase(base.ExportCase):
    def setUp(self):
        super().setUp()
        self.repo = FakeInvenio()
        self.repo.__enter__()
        self.addCleanup(self.repo.__exit__, None, None, None)
        self.addCleanup(self.settle)

    def settle(self):
        """No thread of a test may outlive it."""
        for thread in list(deposits._threads.values()):
            thread.join(timeout=30)
        with self.app.app_context():
            for job in list(exports._jobs.values()):
                job.done.wait(30)

    def configure(self, **extra):
        response = self.client.put('/repository', headers=self.ana,
                                   json={'base_url': self.repo.url, 'token': TOKEN, **extra})
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def deposit(self, auth=None, expect=202, wait=True, **body):
        body.setdefault('selection', {'runs': [41, 42]})
        body.setdefault('form', FORM)
        response = self.client.post('/deposits', headers=auth or self.ana, json=body)
        self.assertEqual(response.status_code, expect, response.get_json())
        if expect != 202:
            return response.get_json()
        made = response.get_json()['deposit']
        return self.until_settled(made['id']) if wait else made

    def until_settled(self, identifier, timeout=60):
        deadline = time.time() + timeout
        while time.time() < deadline:
            shown = self.client.get(f'/deposits/{identifier}', headers=self.vera).get_json()['deposit']
            if not shown['working']:
                return shown
            time.sleep(0.05)
        self.fail(f'the deposit is still {shown["status"]}')

    def act(self, identifier, action, auth=None, expect=200, **body):
        response = self.client.post(f'/deposits/{identifier}/{action}', headers=auth or self.ana, json=body)
        self.assertEqual(response.status_code, expect, response.get_json())
        return response.get_json().get('deposit', response.get_json())

    def doi_of(self, number):
        with self.app.app_context():
            db.session.expire_all()
            return RunMetadata.query.filter_by(run_number=number).one().doi

    def uploads(self):
        """The names of the files whose content was sent, in order."""
        return [path.split('/')[-2] for method, path in self.repo.requests
                if method == 'PUT' and path.endswith('/content')]


class SettingsTests(DepositCase):
    def test_the_sandbox_until_someone_chooses_otherwise(self):
        settings = self.client.get('/repository', headers=self.ana).get_json()
        self.assertEqual(settings['base_url'], 'https://sandbox.zenodo.org')
        self.assertTrue(settings['test'])
        self.assertFalse(settings['has_token'])
        self.assertEqual((settings['sandbox'], settings['production']),
                         ('https://sandbox.zenodo.org', 'https://zenodo.org'))
        self.assertFalse(os.path.exists(deposits.SETTINGS_FILE))      # asking wrote nothing
        saved = self.client.put('/repository', headers=self.ana,
                                json={'base_url': 'https://zenodo.org/api/', 'token': 'a-real-token-1234'}).get_json()
        self.assertEqual((saved['base_url'], saved['test']), ('https://zenodo.org', False))

    def test_the_token_is_kept_to_itself(self):
        saved = self.configure(community='luna', default_license='cc0-1.0')
        self.assertNotIn('token', saved)
        self.assertEqual((saved['has_token'], saved['token_hint']), (True, f'…{TOKEN[-4:]}'))
        self.assertEqual((saved['community'], saved['default_license']), ('luna', 'CC0-1.0'))
        self.assertNotIn(TOKEN, json.dumps(self.client.get('/repository', headers=self.ana).get_json()))
        with open(deposits.SETTINGS_FILE, encoding='utf-8') as f:
            self.assertEqual(json.load(f)['token'], TOKEN)
        if os.name == 'posix':
            self.assertEqual(os.stat(deposits.SETTINGS_FILE).st_mode & 0o077, 0)
        # Not in the trail either.
        with open(audit.EXPERIMENT_FILE, encoding='utf-8') as f:
            trail = f.read()
        self.assertNotIn(TOKEN, trail)
        self.assertIn('Changed the data repository settings', trail)
        # It is a credential: left out of a backup made without the passwords.
        self.assertIn('repository_settings.json', backup.CREDENTIAL_FILES)
        with self.app.app_context():
            made = backup.create('.', database=os.path.join(self.tmp.name, 'app.db'), with_credentials=False)
            with zipfile.ZipFile(os.path.join('backups', made['name'])) as archive:
                self.assertNotIn('conf/repository_settings.json', archive.namelist())
            made = backup.create('.', database=os.path.join(self.tmp.name, 'app.db'))
            with zipfile.ZipFile(os.path.join('backups', made['name'])) as archive:
                self.assertIn('conf/repository_settings.json', archive.namelist())

    def test_a_token_never_follows_to_another_address(self):
        self.configure()
        # Other fields change: the token stays.
        self.assertTrue(self.client.put('/repository', headers=self.ana, json={'community': ''}).get_json()['has_token'])
        saved = self.client.put('/repository', headers=self.ana, json={'base_url': 'https://zenodo.org'}).get_json()
        self.assertFalse(saved['has_token'])
        self.configure()
        self.assertFalse(self.client.put('/repository', headers=self.ana, json={'token': ''}).get_json()['has_token'])

    def test_what_is_not_an_address_or_a_token_is_refused(self):
        for body in ({'base_url': 'zenodo'}, {'base_url': 'ftp://zenodo.org'}, {'base_url': ''},
                     {'base_url': 'http://zenodo.org'},                 # the token would travel in the clear
                     {'base_url': 'https://user:pw@zenodo.org'}, {'base_url': 'https://zenodo.org/?x=1'},
                     {'token': 'two words'}, {'token': 5}, {'community': 'has spaces'}, {'test': 'yes'},
                     {'default_license': 7}):
            response = self.client.put('/repository', headers=self.ana, json=body)
            self.assertEqual(response.status_code, 400, (body, response.get_json()))

    def test_the_connection_can_be_tried(self):
        self.configure()
        tried = self.client.post('/repository/test', headers=self.ana).get_json()
        self.assertTrue(tried['ok'], tried)
        self.client.put('/repository', headers=self.ana, json={'token': 'wrong-token'})
        tried = self.client.post('/repository/test', headers=self.ana).get_json()
        self.assertFalse(tried['ok'])
        self.assertIn('does not accept the access token', tried['message'])
        # Nothing listens there any more.
        with FakeInvenio() as gone:
            address = gone.url
        self.client.put('/repository', headers=self.ana, json={'base_url': address, 'token': TOKEN})
        tried = self.client.post('/repository/test', headers=self.ana).get_json()
        self.assertFalse(tried['ok'])
        self.assertIn('could not be reached', tried['message'])

    def test_only_an_administrator_of_the_experiment_and_never_a_token(self):
        self.configure()
        for auth in (self.oleg, self.vera):
            self.assertEqual(self.client.get('/repository', headers=auth).status_code, 403)
            self.assertEqual(self.client.put('/repository', headers=auth, json={'community': 'x'}).status_code, 403)
            self.assertEqual(self.client.post('/repository/test', headers=auth).status_code, 403)
            self.assertEqual(self.client.post('/deposits/prefill', headers=auth,
                                              json={'selection': {'runs': [41]}}).status_code, 403)
            self.assertEqual(self.client.post('/deposits', headers=auth,
                                              json={'selection': {'runs': [41]}, 'form': FORM}).status_code, 403)
        # Everybody sees what was deposited.
        self.assertEqual(self.client.get('/deposits', headers=self.vera).get_json(), {'deposits': []})
        made = self.client.post('/me/tokens', headers=self.ana, json={'name': 'script', 'role': 'operator'})
        token = {'Authorization': f"Bearer {made.get_json()['token']}"}
        for method, address in (('GET', '/repository'), ('GET', '/deposits'), ('POST', '/deposits'),
                                ('POST', '/deposits/abcdefabcdef/publish')):
            response = self.client.open(address, method=method, headers=token, json={})
            self.assertEqual((response.status_code, response.get_json()['code']), (403, 'token_not_allowed'), address)
        self.assertEqual(self.repo.records, {})


class DraftTests(DepositCase):
    def test_the_form_is_filled_from_the_experiment_description(self):
        self.configure(default_license='CC0-1.0')
        response = self.client.post('/deposits/prefill', headers=self.ana, json={'selection': {'runs': [41, 42]}})
        self.assertEqual(response.status_code, 200, response.get_json())
        found = response.get_json()
        form = found['form']
        self.assertEqual(form['title'], 'Alpha capture on 14N')
        self.assertEqual(form['creators'][0], {'name': 'Maria Rossi', 'orcid': base.ORCID,
                                               'affiliation': 'INFN LNGS', 'ror': '02s8k0k61'})
        self.assertEqual(form['license'], 'CC-BY-4.0')           # the experiment's, before the default
        self.assertEqual((form['collected_from'], form['collected_to']), ('2026-03-14', '2026-03-15'))
        self.assertEqual(form['keywords'], ['nuclear astrophysics', 'underground'])
        self.assertEqual(found['runs'], [41, 42])
        self.assertEqual(found['warnings'], [])
        self.assertEqual(found['repository'], {'base_url': self.repo.url, 'test': True, 'community': '',
                                               'has_token': True})
        self.assertEqual(self.repo.requests, [])                 # nothing was asked of the repository

    def test_a_draft_is_made_with_a_reserved_doi_and_all_its_files(self):
        self.configure()
        deposit = self.deposit()
        self.assertEqual(deposit['status'], 'draft', deposit)
        self.assertEqual(len(self.repo.records), 1)
        record = next(iter(self.repo.records.values()))
        self.assertFalse(record['published'])                    # never by itself
        self.assertEqual(deposit['record_id'], record['id'])
        self.assertEqual(deposit['doi'], f"10.5072/zenodo.{record['id']}")
        self.assertEqual(deposit['html_url'], f"{self.repo.url}/uploads/{record['id']}")
        self.assertTrue(deposit['test'])

        # What the repository was told.
        metadata = record['metadata']
        self.assertEqual(metadata['resource_type'], {'id': 'dataset'})
        self.assertEqual(metadata['title'], FORM['title'])
        self.assertEqual(metadata['publication_date'], '2026-04-01')
        self.assertEqual(metadata['creators'][0], {
            'person_or_org': {'type': 'personal', 'family_name': 'Rossi', 'given_name': 'Maria',
                              'identifiers': [{'scheme': 'orcid', 'identifier': base.ORCID}]},
            'affiliations': [{'name': 'INFN LNGS'}]})
        self.assertEqual(metadata['creators'][1]['person_or_org'],
                         {'type': 'personal', 'family_name': 'Bianchi', 'given_name': 'Luca'})
        self.assertEqual(metadata['rights'], [{'id': 'cc-by-4.0'}])
        self.assertEqual(metadata['subjects'], [{'subject': 'nuclear astrophysics'}])
        self.assertEqual(metadata['dates'], [{'date': '2026-03-14/2026-03-15', 'type': {'id': 'collected'}}])
        self.assertEqual(metadata['related_identifiers'], [
            {'identifier': '10.1103/PhysRevC.1.1', 'scheme': 'doi', 'relation_type': {'id': 'issupplementto'}}])
        self.assertEqual(metadata['description'],
                         '<p>Raw data and records.</p><p>Second paragraph with &lt;b&gt;angle brackets&lt;/b&gt;.</p>'
                         '<p>Funding: ERC grant 123456</p>')
        self.assertEqual(metadata['version'], '1.0')
        self.assertEqual(record['access'], {'record': 'public', 'files': 'public'})

        # The files: three to read on the record's page, and one zip per run.
        with self.app.app_context():
            export = exports.get(deposit['export_id'])
        name = export['name']
        self.assertEqual(sorted(record['files']), sorted([
            'README.md', 'runs.csv', 'ro-crate-metadata.json', f'{name}-description.zip',
            f'{name}-run41.zip', f'{name}-run42.zip']))
        for key, entry in record['files'].items():
            self.assertEqual(entry['status'], 'completed', key)
        for output in export['outputs']:
            with open(os.path.join(export['directory'], output['name']), 'rb') as f:
                self.assertEqual(record['files'][output['name']]['md5'], hashlib.md5(f.read()).hexdigest())
        self.assertEqual(deposit['done_bytes'], deposit['total_bytes'])
        self.assertEqual({f['status'] for f in deposit['files']}, {'done'})
        # Not among the exports people made, and not removed by age.
        self.assertEqual(self.client.get('/exports', headers=self.vera).get_json()['exports'], [])

        # The dataset carries the DOI it will have; the runs do not have it yet.
        tree = self.tree(export)
        readme = self.read(tree, 'README.md').decode('utf-8')
        self.assertIn(f"Maria Rossi; Bianchi, Luca (2026). {FORM['title']} [Data set]. Version 1.0. "
                      f"127.0.0.1:{self.repo.url.rsplit(':', 1)[1]}. https://doi.org/{deposit['doi']}", readme)
        crate = {e['@id']: e for e in json.loads(self.read(tree, 'ro-crate-metadata.json'))['@graph']}
        self.assertIn(f"https://doi.org/{deposit['doi']}", crate['./']['identifier'])
        self.assertEqual(crate['./']['citation'], {'@id': f"https://doi.org/{deposit['doi']}"})
        self.assertEqual(crate['./']['datePublished'], '2026-04-01')
        record_41 = json.loads(self.read(tree, 'runs/run41/metadata.json'))
        self.assertEqual(record_41['DOI'], deposit['doi'])
        self.assertIn(deposit['doi'], record_41['Citation'])
        self.assertEqual(self.check(export)['problems'], [])
        self.assertIsNone(self.doi_of(41))
        with open(os.path.join('data', 'run41', 'metadata.json'), encoding='utf-8') as f:
            self.assertNotIn('DOI', json.load(f))

        trail = self.trail()
        self.assertIn(f"Made a draft for the deposit \"{FORM['title']}\" (2 run(s)), DOI {deposit['doi']} "
                      f"on {self.repo.url}: nothing is published", trail)
        # The run's page says where it is.
        detail = self.client.get('/data/runs/41', headers=self.vera).get_json()
        self.assertEqual([(d['status'], d['doi']) for d in detail['deposits']], [('draft', deposit['doi'])])
        self.assertIsNone(detail['doi'])
        listed = self.client.get('/deposits?run=42', headers=self.vera).get_json()['deposits']
        self.assertEqual([d['id'] for d in listed], [deposit['id']])
        self.assertEqual(self.client.get('/deposits?run=43', headers=self.vera).get_json()['deposits'], [])

    def test_a_description_that_cannot_be_a_deposit_is_refused_before_anything_is_sent(self):
        self.configure()
        for change in ({'title': ''}, {'creators': []}, {'publication_date': ''}, {'publication_date': '1 April'},
                       {'publication_date': '2026-02-30'}, {'creators': [{'name': 'X', 'orcid': '0000-0000-0000-0000'}]},
                       {'related': [{'identifier': 'see my thesis', 'relation': 'ispartof'}]},
                       {'related': [{'identifier': '10.1/x', 'relation': 'likes'}]},
                       {'collected_from': '2026-03-15', 'collected_to': '2026-03-14'}, {'keywords': 'one'}):
            refused = self.deposit(expect=400, form={**FORM, **change})
            self.assertIn('message', refused, change)
        self.assertEqual(self.deposit(expect=400, form='x')['message'],
                         'The description of the deposit is an object of its fields.')
        self.assertEqual(self.deposit(expect=404, selection={'runs': [999]})['message'], 'There is no run 999.')
        self.assertEqual(self.repo.requests, [])
        self.assertEqual(self.client.get('/deposits', headers=self.vera).get_json()['deposits'], [])

    def test_what_the_repository_refuses_is_said_and_leaves_no_draft_behind(self):
        refused = self.deposit(expect=409)
        self.assertIn('No access token is set', refused['message'])
        self.configure(token='wrong-token')
        refused = self.deposit(expect=502)
        self.assertIn('does not accept the access token', refused['message'])
        self.configure()
        # A licence the repository does not know: it saves the draft and lists what is wrong.
        original = repository.to_invenio

        def with_unknown_licence(form):
            return {**original(form), 'rights': [{'id': 'wtfpl'}]}
        with mock.patch.object(repository, 'to_invenio', with_unknown_licence):
            refused = self.deposit(expect=502)
        self.assertIn('does not accept the description: rights.0: Invalid value wtfpl.', refused['message'])
        self.assertEqual(self.repo.records, {})
        self.repo.fail_next = (503, 'Service unavailable')
        refused = self.deposit(expect=502)
        self.assertIn('has a problem of its own (status 503)', refused['message'])
        self.assertEqual(self.client.get('/deposits', headers=self.vera).get_json()['deposits'], [])
        self.assertFalse(os.path.exists('exports') and os.listdir('exports'))

    def test_simulated_runs_go_to_a_test_repository_only(self):
        self.configure()
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=42).one()
            run.set_software_versions({'webdaq': 'v1', 'acquisition_mode': 'mock'})
            db.session.commit()
        found = self.client.post('/deposits/prefill', headers=self.ana, json={'selection': {'runs': [41, 42]}})
        self.assertIn('Some of these runs are simulated (demo or test mode). Only a test repository takes them.',
                      found.get_json()['warnings'])
        with mock.patch.object(repository, 'is_test_address', return_value=False):
            refused = self.deposit(expect=400)
            self.assertIn('Run 42 is simulated', refused['message'])
            self.assertEqual(self.repo.records, {})
        self.assertEqual(self.deposit()['status'], 'draft')

    def test_a_redirect_is_not_followed_with_the_token(self):
        self.configure()
        import requests

        class Elsewhere:
            status_code, headers, content = 302, {'Location': 'https://elsewhere.example/api/records'}, b''

            def json(self):
                raise ValueError()
        with mock.patch.object(requests.Session, 'request', return_value=Elsewhere()) as sent:
            refused = self.deposit(expect=502)
        self.assertIn('sends the request on to another address (https://elsewhere.example/api/records)', refused['message'])
        self.assertFalse(sent.call_args.kwargs['allow_redirects'])


class InterruptedTests(DepositCase):
    def test_an_upload_that_breaks_off_goes_on_from_the_file_it_stopped_at(self):
        self.configure()
        made = self.deposit(wait=False)
        # The third file breaks in the middle: the first zip.
        original = repository.InvenioRDM.upload
        sent = []

        def breaking(repo, record_id, name, stream, size, **options):
            sent.append(name)
            if len(sent) == 5:
                self.repo.fail_upload_after = 1000
            return original(repo, record_id, name, stream, size, **options)
        with mock.patch.object(repository.InvenioRDM, 'upload', breaking):
            deposit = self.until_settled(made['id'])
        self.assertEqual(deposit['status'], 'interrupted', deposit)
        self.assertIn('could not be reached, or stopped answering', deposit['error'])
        record = self.repo.records[deposit['record_id']]
        done = sorted(k for k, f in record['files'].items() if f['status'] == 'completed')
        self.assertEqual(len(done), 4)
        self.assertEqual(len(record['files']), 4)                 # the half file was taken out again
        self.assertEqual([f['status'] for f in deposit['files']], ['done'] * 4 + ['waiting'] * 2)
        self.assertLess(deposit['done_bytes'], deposit['total_bytes'])
        # Not publishable in this state.
        self.act(deposit['id'], 'publish', expect=409, confirm='publish')

        before = len(self.uploads())
        resumed = self.act(deposit['id'], 'resume', expect=202)
        self.assertTrue(resumed['working'])
        deposit = self.until_settled(deposit['id'])
        self.assertEqual(deposit['status'], 'draft', deposit)
        self.assertIsNone(deposit['error'])
        # Only the two files that had not arrived were sent.
        self.assertEqual(self.uploads()[before:], [f['name'] for f in deposit['files'][4:]])
        self.assertEqual(sorted(k for k, f in record['files'].items() if f['status'] == 'completed'),
                         sorted(f['name'] for f in deposit['files']))
        self.assertIn('Went on sending the deposit', ' | '.join(self.trail()))
        self.act(deposit['id'], 'resume', expect=409)

    def test_a_server_stopped_in_the_middle_leaves_a_deposit_that_can_be_gone_on_with(self):
        self.configure()
        deposit = self.deposit()
        record = self.repo.records[deposit['record_id']]
        # As if the server had been stopped after two files: two are there, one half-sent, the dataset gone.
        with self.app.app_context():
            stored = deposits._all()
            stored[0]['status'] = 'uploading'
            deposits._save_all(stored)
            deposits._threads.clear()
            exports.delete(deposit['export_id'])
        for key in list(record['files'])[2:]:
            del record['files'][key]
        record['files']['left-over.zip'] = {'status': 'pending', 'size': None, 'md5': None}
        shown = self.client.get(f"/deposits/{deposit['id']}", headers=self.vera).get_json()['deposit']
        self.assertEqual(shown['status'], 'interrupted')
        self.assertIn('server was stopped', shown['error'])

        self.act(deposit['id'], 'resume', expect=202)
        deposit = self.until_settled(deposit['id'])
        self.assertEqual(deposit['status'], 'draft', deposit)
        # The dataset was written again (new checksums in it), so everything of it is sent again,
        # and what was left on the repository from before is gone.
        self.assertNotIn('left-over.zip', record['files'])
        self.assertEqual(sorted(record['files']), sorted(f['name'] for f in deposit['files']))
        self.assertEqual({f['status'] for f in record['files'].values()}, {'completed'})

    def test_sending_can_be_stopped_and_the_draft_discarded(self):
        self.configure()
        original = repository._Sending.read

        def slow(sending, amount=-1):
            time.sleep(0.02)
            return original(sending, min(amount, 4096) if amount and amount > 0 else 4096)
        with mock.patch.object(repository._Sending, 'read', slow):
            made = self.deposit(wait=False)
            deadline = time.time() + 30
            while time.time() < deadline:
                shown = self.client.get(f"/deposits/{made['id']}", headers=self.vera).get_json()['deposit']
                if shown['status'] == 'uploading' and shown['done_bytes'] > 0:
                    break
                time.sleep(0.02)
            self.assertEqual(shown['status'], 'uploading')
            stopped = self.act(made['id'], 'stop')
        self.assertEqual(stopped['status'], 'interrupted')
        self.assertIn('Stopped', stopped['error'])
        self.act(made['id'], 'stop', expect=409)
        discarded = self.act(made['id'], 'discard')
        self.assertEqual(discarded['status'], 'discarded')
        self.assertEqual(self.repo.records, {})
        self.assertFalse(os.path.exists(os.path.join('exports', stopped['export_id'])))
        self.assertEqual(self.client.delete(f"/deposits/{made['id']}", headers=self.oleg).status_code, 403)
        self.assertEqual(self.client.delete(f"/deposits/{made['id']}", headers=self.ana).get_json(), {'deposits': []})

    def test_a_file_the_repository_garbles_is_not_taken_for_sent(self):
        self.configure()
        original = FakeInvenio._content
        calls = []

        def garbling(fake, h, record, key):
            answer = original(fake, h, record, key)
            calls.append(key)
            if len(calls) == 1:
                record['files'][key]['received_md5'] = '0' * 32
            return answer
        with mock.patch.object(FakeInvenio, '_content', garbling):
            deposit = self.deposit()
        self.assertEqual(deposit['status'], 'interrupted')
        self.assertIn('README.md did not arrive whole', deposit['error'])
        self.assertEqual(self.repo.records[deposit['record_id']]['files'], {})
        self.act(deposit['id'], 'resume', expect=202)
        self.assertEqual(self.until_settled(deposit['id'])['status'], 'draft')


class PublishTests(DepositCase):
    def setUp(self):
        super().setUp()
        self.configure()

    def test_publishing_needs_an_administrator_and_an_explicit_confirmation(self):
        deposit = self.deposit()
        record = self.repo.records[deposit['record_id']]
        self.act(deposit['id'], 'publish', self.oleg, expect=403, confirm='publish')
        for body in ({}, {'confirm': True}, {'confirm': 'yes'}, {'confirm': 'Publish'}):
            refused = self.act(deposit['id'], 'publish', expect=428, **body)
            self.assertIn('cannot be undone', refused['message'])
        self.assertFalse(record['published'])
        self.assertIsNone(self.doi_of(41))

        published = self.act(deposit['id'], 'publish', confirm='publish')
        self.assertEqual(published['status'], 'published')
        self.assertTrue(record['published'])
        self.assertEqual(published['html_url'], f"{self.repo.url}/records/{record['id']}")
        self.assertIsNotNone(published['published_at'])
        self.assertEqual(published['previous_dois'], {'41': None, '42': None})

        # The DOI is on each run, in its record and in its crate, with the sentence to cite it by.
        doi = published['doi']
        self.assertEqual((self.doi_of(41), self.doi_of(42), self.doi_of(43)), (doi, doi, None))
        with open(os.path.join('data', 'run41', 'metadata.json'), encoding='utf-8') as f:
            record_41 = json.load(f)
        self.assertEqual(record_41['DOI'], doi)
        cited = (f"Maria Rossi; Bianchi, Luca (2026). {FORM['title']} [Data set]. Version 1.0. "
                 f"127.0.0.1:{self.repo.url.rsplit(':', 1)[1]}. https://doi.org/{doi}")
        self.assertEqual(record_41['Citation'], cited)
        with open(os.path.join('data', 'run41', 'ro-crate-metadata.json'), encoding='utf-8') as f:
            crate = {e['@id']: e for e in json.load(f)['@graph']}
        self.assertEqual(crate['./']['identifier'], [record_41['Identifier'], f'https://doi.org/{doi}'])
        self.assertEqual(crate[f'https://doi.org/{doi}'], {'@id': f'https://doi.org/{doi}', '@type': 'CreativeWork',
                                                            'name': cited})
        detail = self.client.get('/data/runs/41', headers=self.vera).get_json()
        self.assertEqual((detail['doi'], detail['citation']), (doi, cited))
        self.assertEqual(detail['deposits'][0]['status'], 'published')
        rows = self.client.get('/exports/run-table?format=json', headers=self.vera).get_json()['runs']
        self.assertEqual([r['doi'] for r in rows], [doi, doi, None])

        self.assertIn(f"PUBLISHED the deposit \"{FORM['title']}\" (2 run(s)), DOI {doi} on {self.repo.url}", self.trail())
        # Once: a second time is refused, and it cannot be discarded.
        self.act(deposit['id'], 'publish', expect=409, confirm='publish')
        refused = self.act(deposit['id'], 'discard', expect=409)
        self.assertIn('cannot be removed', refused['message'])
        # The dataset written for it is no longer kept.
        self.assertFalse(os.path.exists(os.path.join('exports', deposit['export_id'])))

    def test_a_record_published_on_the_repository_itself_is_noticed(self):
        deposit = self.deposit()
        still = self.act(deposit['id'], 'refresh')
        self.assertEqual(still['status'], 'draft')
        self.repo.records[deposit['record_id']]['published'] = True      # someone pressed Publish there
        self.assertIsNone(self.doi_of(41))
        found = self.act(deposit['id'], 'refresh')
        self.assertEqual(found['status'], 'published')
        self.assertEqual(self.doi_of(41), deposit['doi'])
        self.assertIn('it was published there, and its DOI is now on the runs', ' | '.join(self.trail()))

    def test_a_draft_removed_on_the_repository_is_noticed(self):
        deposit = self.deposit()
        del self.repo.records[deposit['record_id']]
        found = self.act(deposit['id'], 'refresh')
        self.assertEqual(found['status'], 'discarded')
        self.assertIsNone(self.doi_of(41))
        self.assertEqual(self.client.get('/data/runs/41', headers=self.vera).get_json()['deposits'], [])

    def test_a_file_missing_on_the_repository_stops_the_publication(self):
        deposit = self.deposit()
        del self.repo.records[deposit['record_id']]['files']['runs.csv']
        refused = self.act(deposit['id'], 'publish', expect=409, confirm='publish')
        self.assertIn('does not have runs.csv', refused['message'])
        self.assertFalse(self.repo.records[deposit['record_id']]['published'])

    def test_a_new_version_is_another_record_of_the_same_family(self):
        with self.app.app_context():
            deposits.write_back([41], '10.1234/by-hand')
        first = self.deposit()
        first = self.act(first['id'], 'publish', confirm='publish')
        self.assertEqual(first['previous_dois'], {'41': '10.1234/by-hand', '42': None})
        prefilled = self.client.post('/deposits/prefill', headers=self.ana,
                                     json={'selection': {'runs': [41, 42, 43]}, 'version_of': first['id']}).get_json()
        self.assertEqual(prefilled['form']['title'], FORM['title'])       # what was said the first time
        self.assertEqual(prefilled['version_of']['doi'], first['doi'])
        self.assertEqual(prefilled['form']['version'], '')

        second = self.deposit(selection={'runs': [41, 42, 43]}, version_of=first['id'],
                              form={**FORM, 'version': '2.0', 'publication_date': '2026-06-01'})
        self.assertEqual(second['status'], 'draft', second)
        self.assertNotEqual(second['record_id'], first['record_id'])
        self.assertNotEqual(second['doi'], first['doi'])
        old, new = self.repo.records[first['record_id']], self.repo.records[second['record_id']]
        self.assertEqual(new['parent'], old['parent'])
        self.assertEqual(new['version_index'], 2)
        self.assertEqual(new['metadata']['version'], '2.0')
        self.assertEqual(new['metadata']['publication_date'], '2026-06-01')
        self.assertEqual(self.doi_of(41), first['doi'])                  # until the new one is published
        second = self.act(second['id'], 'publish', confirm='publish')
        self.assertEqual((self.doi_of(41), self.doi_of(43)), (second['doi'], second['doi']))
        self.assertEqual(second['all_versions_doi'], f"10.5072/zenodo.{old['parent']}")
        # A version is made of something published, on the repository it is on.
        self.deposit(expect=409, version_of=self.deposit()['id'])
        self.deposit(expect=404, version_of='000000000000')

    def test_a_deposit_on_a_test_repository_can_be_taken_back_off_the_runs(self):
        with self.app.app_context():
            deposits.write_back([41], '10.1234/by-hand')
        deposit = self.act(self.deposit()['id'], 'publish', confirm='publish')
        self.assertEqual(self.doi_of(41), deposit['doi'])
        # One with a real DOI stays on the list.
        with self.app.app_context():
            stored = deposits._all()
            stored[0]['test'] = False
            deposits._save_all(stored)
        refused = self.client.delete(f"/deposits/{deposit['id']}", headers=self.ana)
        self.assertEqual(refused.status_code, 409)
        self.assertIn('real DOI', refused.get_json()['message'])
        with self.app.app_context():
            stored[0]['test'] = True
            deposits._save_all(stored)
        self.assertEqual(self.client.delete(f"/deposits/{deposit['id']}", headers=self.ana).status_code, 200)
        self.assertEqual((self.doi_of(41), self.doi_of(42)), ('10.1234/by-hand', None))
        with open(os.path.join('data', 'run42', 'metadata.json'), encoding='utf-8') as f:
            self.assertNotIn('DOI', json.load(f))

    def test_through_a_community_publishing_is_asking_its_curators(self):
        self.configure(community='luna')
        deposit = self.deposit()
        record = self.repo.records[deposit['record_id']]
        self.assertEqual(record['review'], self.repo.communities['luna']['id'])
        submitted = self.act(deposit['id'], 'publish', confirm='publish')
        self.assertEqual(submitted['status'], 'submitted')
        self.assertTrue(record['submitted'])
        self.assertFalse(record['published'])
        self.assertIsNone(self.doi_of(41))
        record['published'] = True                                        # the curators accepted
        self.assertEqual(self.act(deposit['id'], 'refresh')['status'], 'published')
        self.assertEqual(self.doi_of(41), deposit['doi'])
        self.configure(community='nobody')
        refused = self.deposit(expect=502, selection={'runs': [43]})
        self.assertIn('no community called "nobody"', refused['message'])
        self.assertEqual(len(self.repo.records), 1)                       # the draft made for it was removed again

    def test_the_deposits_are_part_of_a_backup(self):
        deposit = self.deposit()
        with self.app.app_context():
            made = backup.create('.', database=os.path.join(self.tmp.name, 'app.db'))
        with zipfile.ZipFile(os.path.join('backups', made['name'])) as archive:
            stored = json.loads(archive.read('conf/deposits.json'))
            self.assertFalse([n for n in archive.namelist() if n.startswith('exports')])
        self.assertEqual(stored['deposits'][0]['doi'], deposit['doi'])
        self.assertNotIn(TOKEN, json.dumps(stored))


class ClientTests(unittest.TestCase):
    """The parts that need no application."""

    def test_names_are_split_the_way_a_repository_asks(self):
        self.assertEqual(repository.split_name('Maria Rossi'), {'family_name': 'Rossi', 'given_name': 'Maria'})
        self.assertEqual(repository.split_name('Rossi, Maria Grazia'),
                         {'family_name': 'Rossi', 'given_name': 'Maria Grazia'})
        self.assertEqual(repository.split_name('Jean-Luc van der Berg'),
                         {'family_name': 'Berg', 'given_name': 'Jean-Luc van der'})
        self.assertEqual(repository.split_name('Collaboration'), {'family_name': 'Collaboration', 'given_name': ''})

    def test_which_addresses_are_for_trying_out(self):
        for address, test in (('https://sandbox.zenodo.org', True), ('https://zenodo.org', False),
                              ('http://127.0.0.1:5000', True), ('https://data.example.org', False),
                              ('https://test.researchdata.example', True)):
            self.assertEqual(repository.is_test_address(address), test, address)

    def test_a_licence_that_is_an_address_or_a_sentence_is_sent_as_text(self):
        form = {**FORM, 'license': 'https://example.org/terms'}
        self.assertEqual(repository.to_invenio(form)['rights'],
                         [{'title': {'en': 'https://example.org/terms'}, 'link': 'https://example.org/terms'}])
        self.assertEqual(repository.to_invenio({**FORM, 'license': 'Ask the authors'})['rights'],
                         [{'title': {'en': 'Ask the authors'}}])
        self.assertNotIn('rights', repository.to_invenio({**FORM, 'license': ''}))

    def test_a_file_is_sent_in_pieces_with_its_length(self):
        with FakeInvenio() as repo:
            client = repository.InvenioRDM(repo.url, TOKEN)
            record = client.create_draft(FORM)
            content = os.urandom(3 * 1024 * 1024 + 17)
            pieces = []
            sent = client.upload(record['id'], 'a file with spaces.bin', io.BytesIO(content), len(content),
                                 progress=pieces.append)
            self.assertEqual(sent['md5'], hashlib.md5(content).hexdigest())
            self.assertEqual(sum(pieces), len(content))
            self.assertGreater(len(pieces), 3)
            self.assertEqual(client.files(record['id']), [{'name': 'a file with spaces.bin', 'bytes': len(content),
                                                            'md5': sent['md5'], 'complete': True}])
            repo.max_file_bytes = 10
            with self.assertRaises(repository.RepositoryError) as refused:
                client.upload(record['id'], 'too large.bin', io.BytesIO(content), len(content))
            self.assertEqual(refused.exception.status, 413)
            self.assertEqual([f['name'] for f in client.files(record['id'])], ['a file with spaces.bin'])
            with self.assertRaises(repository.Cancelled):
                client.upload(record['id'], 'stopped.bin', io.BytesIO(content), len(content), cancelled=lambda: True)
            self.assertEqual(len(client.files(record['id'])), 1)


if __name__ == '__main__':
    unittest.main()
