"""
The logbook's own entries, next to the runs.

* The entry types are the experiment's (conf/logbook.json), part of the
  template; an entry keeps what it was written as.
* Viewers read, operators write and edit their own, administrators edit and
  remove any; a removal is said in the audit trail.
* An edit keeps the text before it.
* Attachments: whatever the browser calls the file, it is stored under the
  entry and nowhere else; too large is refused and leaves nothing.
* One timeline of entries, run starts and run stops, filtered, searched and
  paged on the server.
* The export (text, JSON, zip), the run directory's metadata and RO-Crate, the
  backups, and the migration from the head before.
"""

import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta

import tests  # noqa: F401  (scratch installation directory and run database)
from tests import test_experiment_access as base

from app import db                                           # noqa: E402
from app.models.log_entry import LogEntry                    # noqa: E402
from app.models.run_metadata import RunMetadata              # noqa: E402
from app.services import audit, backup, logbook, logbook_types, ro_crate, site   # noqa: E402
from app.services.run_metadata_snapshot import build_run_metadata_snapshot       # noqa: E402

SERVER_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
UUID = r'^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'
PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00'
       b'\x1f\x15\xc4\x89\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa75\x81\x84'
       b'\x00\x00\x00\x00IEND\xaeB`\x82')


class LogbookCase(base.InItsOwnExperiment):
    """An experiment directory of its own, three accounts, and two runs."""

    def setUp(self):
        super().setUp()
        patch = unittest.mock.patch.object(audit, 'EXPERIMENT_FILE',
                                           os.path.join(os.getcwd(), 'conf', 'audit.jsonl'))
        patch.start()
        self.addCleanup(patch.stop)
        audit.refused_limit.clear()
        self.make('ana', 'admin')
        self.make('oleg', 'operator')
        self.make('olga', 'operator')
        self.make('vera', 'viewer')
        self.ana, self.oleg, self.olga, self.vera = (self.login(n) for n in ('ana', 'oleg', 'olga', 'vera'))
        self.t0 = datetime.now().replace(microsecond=0) - timedelta(hours=6)
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=41, start_time=self.t0, end_time=self.t0 + timedelta(hours=1),
                                       target_name='LiF target', run_type='longrun', username='oleg',
                                       accumulated_charge=12.5, flag='good',
                                       notes='[14 Mar 08:10 Oleg] Beam retuned, steerer at 3 A\n'))
            db.session.add(RunMetadata(run_number=42, start_time=self.t0 + timedelta(hours=2),
                                       target_name='Background', run_type='background', username='olga'))
            db.session.commit()

    def log(self, auth=None, expect=201, **fields):
        fields.setdefault('text', 'Something happened.')
        response = self.client.post('/logbook/entries', headers=auth or self.oleg, json=fields)
        self.assertEqual(response.status_code, expect, response.get_json())
        return response.get_json()

    def timeline(self, auth=None, **query):
        response = self.client.get('/logbook/timeline', headers=auth or self.vera, query_string=query)
        self.assertEqual(response.status_code, 200, response.get_json())
        return response.get_json()

    def attach(self, entry, name, content=PNG, auth=None, expect=201):
        response = self.client.post(f"/logbook/entries/{entry['id']}/attachments", headers=auth or self.oleg,
                                    data={'file': (io.BytesIO(content), name)},
                                    content_type='multipart/form-data')
        self.assertEqual(response.status_code, expect, response.get_json())
        return response.get_json()

    def trail(self):
        """The experiment's audit entries, oldest first."""
        return sorted(audit.experiment_log.entries(), key=lambda e: e['ts'])

    def shift(self, entry, **delta):
        """Move an entry in time (the server stamps its own)."""
        with self.app.app_context():
            row = LogEntry.query.filter_by(identifier=entry['id']).first()
            row.created_at = row.created_at + timedelta(**delta)
            db.session.commit()


import unittest.mock  # noqa: E402  (used by LogbookCase.setUp)


class TypeTests(LogbookCase):
    def test_an_experiment_that_chose_nothing_has_the_usual_types(self):
        answer = self.client.get('/logbook/types', headers=self.vera).get_json()
        self.assertEqual([t['label'] for t in answer['types']],
                         ['Note', 'Shift summary', 'Problem', 'Hardware change', 'Calibration',
                          'Beam tuning', 'To do'])
        self.assertEqual([t['value'] for t in answer['types'] if t['trackable']], ['problem', 'todo'])
        self.assertEqual(answer['max_attachment_mb'], 20)
        self.assertFalse(answer['can_manage'])
        self.assertFalse(os.path.exists('conf/logbook.json'))

    def test_an_administrator_adds_renames_recolours_and_removes(self):
        types = [{'value': 'note', 'label': 'Remark', 'color': 'teal'},
                 {'label': 'Vacuum incident', 'color': 'red', 'trackable': True}]
        saved = self.client.put('/logbook/types', headers=self.ana, json={'types': types, 'max_attachment_mb': 5})
        self.assertEqual(saved.status_code, 200, saved.get_json())
        self.assertEqual(saved.get_json()['types'],
                         [{'value': 'note', 'label': 'Remark', 'color': 'teal', 'trackable': False},
                          {'value': 'vacuum_incident', 'label': 'Vacuum incident', 'color': 'red', 'trackable': True}])
        with open('conf/logbook.json', encoding='utf-8') as f:
            stored = json.load(f)
        self.assertEqual(stored['max_attachment_mb'], 5)
        self.assertEqual(len(stored['types']), 2)
        # One part alone leaves the other.
        self.client.put('/logbook/types', headers=self.ana, json={'max_attachment_mb': 7})
        self.assertEqual(len(logbook_types.load()['types']), 2)
        self.assertEqual(logbook_types.load()['max_attachment_mb'], 7)

    def test_only_an_administrator_of_the_experiment_changes_them(self):
        for auth in (self.oleg, self.vera):
            refused = self.client.put('/logbook/types', headers=auth, json={'types': [{'label': 'X'}]})
            self.assertEqual(refused.status_code, 403)
        self.assertFalse(os.path.exists('conf/logbook.json'))

    def test_what_could_not_be_relied_on_is_refused(self):
        for body in ({'types': []}, {'types': 'note'}, {'types': [{'value': 'Has Space', 'label': 'x'}]},
                     {'types': [{'label': 'A'}, {'label': 'a'}]}, {'types': [{'label': 'A', 'color': '#ff0000'}]},
                     {'types': [{'label': 'A', 'trackable': 'yes'}]}, {'types': [{'label': 'x' * 41}]},
                     {'types': [None]}, {'types': [{'label': 5}]}, {'max_attachment_mb': 0},
                     {'max_attachment_mb': 'big'}, {'max_attachment_mb': True}, {'max_attachment_mb': 1e9}, {}):
            refused = self.client.put('/logbook/types', headers=self.ana, json=body)
            self.assertEqual(refused.status_code, 400, body)
            self.assertTrue(refused.get_json()['message'])

    def test_a_damaged_file_falls_back_to_the_default(self):
        os.makedirs('conf', exist_ok=True)
        with open('conf/logbook.json', 'w', encoding='utf-8') as f:
            f.write('{"types": [{"value": "BAD VALUE"}], "max_attachment_mb": 3}')
        loaded = logbook_types.load()
        self.assertEqual(len(loaded['types']), 7)
        self.assertEqual(loaded['max_attachment_mb'], 3)

    def test_an_entry_still_says_what_it_is_after_its_type_is_renamed_or_removed(self):
        entry = self.log(type='hardware', subject='Changed the preamp')
        self.assertEqual(entry['type_label'], 'Hardware change')
        self.client.put('/logbook/types', headers=self.ana,
                        json={'types': [{'value': 'note', 'label': 'Note'},
                                        {'value': 'hardware', 'label': 'Set-up change', 'color': 'pink'}]})
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual((shown['type_label'], shown['color'], shown['type_exists']), ('Set-up change', 'pink', True))
        self.client.put('/logbook/types', headers=self.ana, json={'types': [{'value': 'note', 'label': 'Note'}]})
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual((shown['type_label'], shown['type_exists']), ('Hardware change', False))

    def test_the_types_are_part_of_the_experiment_template(self):
        self.assertIn('logbook.json', site.TEMPLATE_FILES)


class EntryTests(LogbookCase):
    def test_an_entry_has_an_identifier_a_utc_time_and_its_author(self):
        before = logbook.utcnow().replace(microsecond=0)
        entry = self.log(type='problem', subject='  Vacuum   rising ', text='  1e-5 mbar\r\nand rising \n',
                           run_number=42, tags=['Vacuum', ' pump ', 'vacuum'], signed='Oleg K.')
        self.assertRegex(entry['id'], UUID)
        written = datetime.strptime(entry['created'], '%Y-%m-%dT%H:%M:%SZ')
        self.assertLess(abs((written - before).total_seconds()), 30)
        self.assertEqual((entry['author'], entry['signed']), ('oleg', 'Oleg K.'))
        self.assertEqual((entry['type'], entry['type_label'], entry['color']), ('problem', 'Problem', 'red'))
        self.assertEqual(entry['subject'], 'Vacuum rising')
        self.assertEqual(entry['text'], '1e-5 mbar\nand rising')
        self.assertEqual(entry['run_number'], 42)
        self.assertEqual(entry['tags'], ['vacuum', 'pump'])
        self.assertIsNone(entry['edited'])
        self.assertEqual((entry['can_edit'], entry['can_delete'], entry['can_resolve']), (True, False, True))

    def test_the_type_defaults_to_the_first_and_a_subject_alone_is_enough(self):
        entry = self.log(subject='Shift started', text='')
        self.assertEqual(entry['type'], 'note')
        self.assertIsNone(entry['run_number'])

    def test_malformed_entries_are_refused_not_server_errors(self):
        for body in ({}, {'text': ''}, {'text': '   ', 'subject': ' '}, {'text': 5}, {'subject': ['a']},
                     {'text': 'x', 'type': 'no-such-type'}, {'text': 'x', 'type': 7},
                     {'text': 'x', 'run_number': 999}, {'text': 'x', 'run_number': 'forty'},
                     {'text': 'x', 'run_number': -1}, {'text': 'x', 'run_number': 1.5},
                     {'text': 'x', 'run_number': True}, {'text': 'x', 'run_number': 10 ** 30},
                     {'text': 'x', 'tags': 5}, {'text': 'x', 'tags': [5]}, {'text': 'x', 'tags': ['a"b']},
                     {'text': 'x', 'tags': ['t%d' % i for i in range(11)]}, {'text': 'x', 'tags': ['y' * 31]},
                     {'text': 'x' * 50001}, {'subject': 's' * 201}, {'text': 'x', 'signed': 'n' * 41},
                     {'text': 'x', 'signed': 5}):
            refused = self.client.post('/logbook/entries', headers=self.oleg, json=body)
            self.assertEqual(refused.status_code, 400, body)
            self.assertTrue(refused.get_json()['message'], body)
        for raw in ('[1, 2]', '"text"', 'not json', ''):
            refused = self.client.post('/logbook/entries', headers=self.oleg, data=raw,
                                       content_type='application/json')
            self.assertEqual(refused.status_code, 400, raw)
        missing = self.client.post('/logbook/entries', headers=self.oleg,
                                   json={'text': 'x', 'reply_to': '00000000-0000-0000-0000-000000000000'})
        self.assertEqual(missing.status_code, 404)
        with self.app.app_context():
            self.assertEqual(LogEntry.query.count(), 0)

    def test_an_address_that_names_no_entry_is_not_found(self):
        for ident in ('nothing', '00000000-0000-0000-0000-000000000000', '1', 'x' * 500):
            self.assertEqual(self.client.get(f'/logbook/entries/{ident}', headers=self.vera).status_code, 404)
            self.assertEqual(self.client.put(f'/logbook/entries/{ident}', headers=self.ana,
                                             json={'text': 'x'}).status_code, 404)
            self.assertEqual(self.client.delete(f'/logbook/entries/{ident}', headers=self.ana).status_code, 404)
            self.assertEqual(self.client.post(f'/logbook/entries/{ident}/resolve', headers=self.ana,
                                              json={}).status_code, 404)

    def test_answers_form_one_thread(self):
        first = self.log(subject='Rate dropped', run_number=41)
        second = self.log(auth=self.olga, text='Seen here too.', reply_to=first['id'])
        third = self.log(text='Fixed: loose cable.', reply_to=second['id'])
        self.assertEqual(second['reply_to'], first['id'])
        # An answer to an answer joins the thread of the first entry, and is
        # about the same run unless it says otherwise.
        self.assertEqual(third['reply_to'], first['id'])
        self.assertEqual(third['run_number'], 41)
        shown = self.client.get(f"/logbook/entries/{second['id']}", headers=self.vera).get_json()
        self.assertEqual([e['id'] for e in shown['thread']], [first['id'], second['id'], third['id']])
        items = {i['entry']['id']: i['entry'] for i in self.timeline(show='entries')['items']}
        self.assertEqual(items[first['id']]['replies'], 2)
        self.assertEqual(items[third['id']]['reply_to_subject'], 'Rate dropped')


class RoleTests(LogbookCase):
    def test_a_viewer_reads_and_writes_nothing(self):
        entry = self.log(subject='For everyone')
        self.assertEqual(self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).status_code, 200)
        for method, url, body in (('post', '/logbook/entries', {'text': 'x'}),
                                  ('put', f"/logbook/entries/{entry['id']}", {'text': 'x'}),
                                  ('delete', f"/logbook/entries/{entry['id']}", None),
                                  ('post', f"/logbook/entries/{entry['id']}/resolve", {}),
                                  ('post', f"/logbook/entries/{entry['id']}/attachments", {}),
                                  ('post', f"/logbook/entries/{entry['id']}/elog", {})):
            refused = getattr(self.client, method)(url, headers=self.vera, json=body)
            self.assertEqual(refused.status_code, 403, url)
            self.assertEqual(refused.get_json()['code'], 'read_only')
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual((shown['can_edit'], shown['can_delete'], shown['can_resolve']), (False, False, False))

    def test_nothing_is_open_without_a_session(self):
        entry = self.log(subject='Private')
        self.attach(entry, 'plot.png')
        for url in ('/logbook/timeline', '/logbook/open', '/logbook/types', '/logbook/facets', '/logbook/export',
                    f"/logbook/entries/{entry['id']}", f"/logbook/entries/{entry['id']}/attachments/plot.png"):
            self.assertEqual(self.client.get(url).status_code, 401, url)

    def test_someone_who_is_not_a_member_of_the_experiment_gets_nothing(self):
        entry = self.log(subject='Ours')
        self.attach(entry, 'plot.png')
        self.restrict(oleg='operator')
        for url in ('/logbook/timeline', f"/logbook/entries/{entry['id']}", '/logbook/export',
                    f"/logbook/entries/{entry['id']}/attachments/plot.png"):
            refused = self.client.get(url, headers=self.olga)
            self.assertEqual(refused.status_code, 403, url)
            self.assertEqual(refused.get_json()['code'], 'not_member')
        self.assertEqual(self.client.get('/logbook/timeline', headers=self.oleg).status_code, 200)

    def test_an_operator_edits_their_own_entries_only(self):
        entry = self.log(auth=self.oleg, subject='Mine')
        refused = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.olga, json={'text': 'hers'})
        self.assertEqual(refused.status_code, 403)
        self.assertEqual(refused.get_json()['code'], 'not_yours')
        self.attach(entry, 'x.png', auth=self.olga, expect=403)
        own = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg, json={'text': 'his'})
        self.assertEqual(own.status_code, 200)
        as_olga = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.olga).get_json()
        self.assertFalse(as_olga['can_edit'])
        self.assertEqual(as_olga['text'], 'his')

    def test_an_administrator_edits_any_entry(self):
        entry = self.log(auth=self.oleg, subject='Typo')
        edited = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.ana, json={'subject': 'Fixed'})
        self.assertEqual(edited.status_code, 200)
        self.assertEqual((edited.get_json()['author'], edited.get_json()['edited_by']), ('oleg', 'ana'))

    def test_the_role_in_a_restricted_experiment_is_the_one_that_counts(self):
        # Olga is an operator of the installation and administers this experiment.
        self.restrict(olga='admin', oleg='viewer')
        entry = self.log(auth=self.olga, subject='As admin here')
        self.assertEqual(self.client.post('/logbook/entries', headers=self.oleg, json={'text': 'x'}).status_code, 403)
        self.assertEqual(self.client.delete(f"/logbook/entries/{entry['id']}", headers=self.olga).status_code, 200)

    def test_only_an_administrator_deletes_and_the_audit_trail_says_what_was_removed(self):
        entry = self.log(auth=self.oleg, subject='Wrong logbook', text='Meant for another experiment.',
                           run_number=41)
        self.attach(entry, 'plot.png')
        folder = os.path.join('logbook', 'attachments', entry['id'])
        self.assertTrue(os.path.isdir(folder))
        answer = self.log(auth=self.olga, text='Agreed.', reply_to=entry['id'])
        self.assertEqual(self.client.delete(f"/logbook/entries/{entry['id']}", headers=self.oleg).status_code, 403)
        self.assertEqual(self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).status_code, 200)

        done = self.client.delete(f"/logbook/entries/{entry['id']}", headers=self.ana)
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertEqual(self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).status_code, 404)
        self.assertFalse(os.path.exists(folder))
        # The answer stays, as an entry of its own.
        left = self.client.get(f"/logbook/entries/{answer['id']}", headers=self.vera).get_json()
        self.assertIsNone(left['reply_to'])

        record = [e for e in self.trail() if e['action'] == 'logbook.delete_entry' and e['status'] == 200][-1]
        self.assertEqual(record['user'], 'ana')
        self.assertEqual(record['summary'], 'Deleted the logbook entry "Wrong logbook" by oleg (run 41)')
        self.assertEqual(record['run'], 41)
        self.assertEqual(record['kind'], 'logbook')
        self.assertEqual(record['details']['about']['text'], 'Meant for another experiment.')
        self.assertEqual(record['details']['about']['attachments'], 'plot.png')
        refused = [e for e in self.trail() if e['action'] == 'logbook.delete_entry' and e['status'] == 403]
        self.assertEqual([e['user'] for e in refused], ['oleg'])

    def test_every_change_has_its_sentence(self):
        entry = self.log(subject='Pump serviced', type='problem', run_number=42)
        self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg, json={'text': 'Oil changed.'})
        self.client.post(f"/logbook/entries/{entry['id']}/resolve", headers=self.olga, json={'resolved': True})
        self.client.post(f"/logbook/entries/{entry['id']}/resolve", headers=self.olga, json={'resolved': False})
        self.attach(entry, 'pump.png')
        self.client.delete(f"/logbook/entries/{entry['id']}/attachments/pump.png", headers=self.oleg)
        self.client.put('/logbook/types', headers=self.ana, json={'max_attachment_mb': 30})
        said = [(e['action'].split('.')[1], e['summary']) for e in self.trail() if e['action'].startswith('logbook.')]
        self.assertEqual(said, [
            ('create_entry', 'Wrote the logbook entry "Pump serviced" by oleg (run 42)'),
            ('update_entry', 'Edited the logbook entry "Pump serviced" by oleg (run 42)'),
            ('resolve_entry', 'Marked the logbook entry "Pump serviced" as done'),
            ('resolve_entry', 'Reopened the logbook entry "Pump serviced"'),
            ('add_attachment', 'Attached a file to the logbook entry "Pump serviced" by oleg (run 42)'),
            ('delete_attachment', 'Removed the attachment pump.png from the logbook entry "Pump serviced" '
                                  'by oleg (run 42)'),
            ('set_types', 'Changed the types of logbook entry'),
        ])
        for endpoint in ('logbook.create_entry', 'logbook.update_entry', 'logbook.delete_entry',
                         'logbook.resolve_entry', 'logbook.add_attachment', 'logbook.delete_attachment',
                         'logbook.post_entry_to_elog', 'logbook.set_types'):
            self.assertIn(endpoint, audit.SENTENCES)
            self.assertNotIn('{', audit.sentence(endpoint, 400, {}, None))


class RevisionTests(LogbookCase):
    def test_an_edit_keeps_what_the_entry_said_before(self):
        entry = self.log(subject='Threshold', text='Set to 50.', tags=['dpp'])
        first = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg,
                                json={'text': 'Set to 60.', 'tags': ['dpp', 'threshold']}).get_json()
        second = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.ana,
                                 json={'subject': 'Threshold of ch 3', 'type': 'hardware', 'run_number': 41}).get_json()
        self.assertEqual(first['revision_count'], 1)
        self.assertEqual(second['revision_count'], 2)
        self.assertEqual((second['subject'], second['text'], second['type'], second['run_number']),
                         ('Threshold of ch 3', 'Set to 60.', 'hardware', 41))
        self.assertEqual(second['edited_by'], 'ana')
        self.assertIsNotNone(second['edited'])
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        revisions = shown['revisions']
        self.assertEqual([(r['by'], r['subject'], r['text'], r['tags'], r['entry_type'], r['run_number'])
                          for r in revisions],
                         [('oleg', 'Threshold', 'Set to 50.', ['dpp'], 'note', None),
                          ('oleg', 'Threshold', 'Set to 60.', ['dpp', 'threshold'], 'note', None)])
        self.assertEqual(revisions[0]['at'], entry['created'])
        # The timeline says it was edited, without the old texts.
        item = self.timeline(show='entries')['items'][0]['entry']
        self.assertEqual(item['revision_count'], 2)
        self.assertNotIn('revisions', item)

    def test_saving_the_same_text_is_not_an_edit(self):
        entry = self.log(subject='Same', text='As before.')
        again = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg,
                                json={'subject': 'Same', 'text': 'As before.', 'tags': [], 'run_number': None})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()['revision_count'], 0)
        self.assertIsNone(again.get_json()['edited'])

    def test_a_refused_edit_changes_nothing(self):
        entry = self.log(subject='Kept', text='As written.')
        for body in ({'subject': 'New', 'run_number': 999}, {'subject': '', 'text': ''}, {'text': 5},
                     {'subject': 'New', 'type': 'nope'}, {'subject': 'New', 'tags': 'a"b'}, {}, {'other': 1}, None):
            refused = self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg, json=body)
            self.assertEqual(refused.status_code, 400, body)
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual((shown['subject'], shown['text'], shown['revision_count']), ('Kept', 'As written.', 0))


class OpenTests(LogbookCase):
    def test_problems_and_to_dos_are_listed_until_they_are_marked_done(self):
        problem = self.log(type='problem', subject='HV trips')
        todo = self.log(auth=self.olga, type='todo', subject='Refill LN2')
        self.log(type='note', subject='Just a note')
        listed = self.client.get('/logbook/open', headers=self.vera).get_json()['entries']
        self.assertEqual([e['subject'] for e in listed], ['Refill LN2', 'HV trips'])

        # Anyone on shift may close what a colleague opened.
        done = self.client.post(f"/logbook/entries/{problem['id']}/resolve", headers=self.olga, json={'resolved': True})
        self.assertEqual(done.status_code, 200, done.get_json())
        self.assertEqual(done.get_json()['resolved_by'], 'olga')
        self.assertIsNotNone(done.get_json()['resolved'])
        listed = self.client.get('/logbook/open', headers=self.vera).get_json()['entries']
        self.assertEqual([e['id'] for e in listed], [todo['id']])
        self.assertEqual([i['entry']['id'] for i in self.timeline(open='1')['items']], [todo['id']])

        again = self.client.post(f"/logbook/entries/{problem['id']}/resolve", headers=self.oleg, json={'resolved': False})
        self.assertIsNone(again.get_json()['resolved'])
        self.assertEqual(len(self.client.get('/logbook/open', headers=self.vera).get_json()['entries']), 2)

    def test_a_note_cannot_be_marked_done(self):
        note = self.log(type='note', subject='Nothing to do')
        refused = self.client.post(f"/logbook/entries/{note['id']}/resolve", headers=self.oleg, json={'resolved': True})
        self.assertEqual(refused.status_code, 400)
        bad = self.client.post(f"/logbook/entries/{self.log(type='todo')['id']}/resolve", headers=self.oleg,
                               json={'resolved': 'yes'})
        self.assertEqual(bad.status_code, 400)


class AttachmentTests(LogbookCase):
    def folder(self, entry):
        return os.path.join('logbook', 'attachments', entry['id'])

    def test_a_picture_is_stored_with_the_entry_and_served_to_those_signed_in(self):
        entry = self.log(subject='Spectrum')
        after = self.attach(entry, 'spectrum run 41.png')
        self.assertEqual(after['stored'], ['spectrum run 41.png'])
        self.assertEqual([(a['name'], a['size'], a['type'], a['image'], a['added_by']) for a in after['attachments']],
                         [('spectrum run 41.png', len(PNG), 'image/png', True, 'oleg')])
        self.assertEqual(os.listdir(self.folder(entry)), ['spectrum run 41.png'])
        served = self.client.get(f"/logbook/entries/{entry['id']}/attachments/spectrum run 41.png", headers=self.vera)
        self.assertEqual(served.status_code, 200)
        self.assertEqual(served.data, PNG)
        self.assertEqual(served.mimetype, 'image/png')
        self.assertEqual(served.headers['X-Content-Type-Options'], 'nosniff')
        served.close()

    def test_several_files_in_one_request_and_the_same_name_twice(self):
        entry = self.log(subject='Two plots')
        response = self.client.post(f"/logbook/entries/{entry['id']}/attachments", headers=self.oleg,
                                    data={'file': [(io.BytesIO(PNG), 'plot.png'), (io.BytesIO(b'a,b\n1,2\n'), 'plot.png')]},
                                    content_type='multipart/form-data')
        self.assertEqual(response.status_code, 201, response.get_json())
        self.assertEqual(response.get_json()['stored'], ['plot.png', 'plot (2).png'])
        self.assertEqual(sorted(os.listdir(self.folder(entry))), ['plot (2).png', 'plot.png'])

    def test_hostile_file_names_stay_inside_the_entry(self):
        entry = self.log(subject='Names')
        hostile = ['../../../conf/access.json', '..\\..\\app.db', '/etc/passwd', 'C:\\Windows\\win.ini',
                   '....//....//x.txt', '.htaccess', '..', 'CON.txt', 'nul', 'a\x00b.txt', 'line\nbreak.txt',
                   '<script>alert(1)</script>.html', 'semi;colon|pipe?.txt', '   ', 'x' * 300 + '.pdf',
                   'tr\u00e4ger \u03b3-ray.png', 'trailing dot. ']
        before = set(os.listdir('.')) | {'logbook'}
        with open('conf/access.json', 'w', encoding='utf-8') as f:
            f.write('{"restricted": false, "members": {}}')
        for name in hostile:
            self.client.post(f"/logbook/entries/{entry['id']}/attachments", headers=self.ana,
                             data={'file': (io.BytesIO(b'data'), name)}, content_type='multipart/form-data')
        stored = os.listdir(self.folder(entry))
        self.assertGreaterEqual(len(stored), len(hostile) - 3)
        self.assertEqual(set(os.listdir('.')), before)
        self.assertEqual(os.listdir('logbook'), ['attachments'])
        self.assertEqual(os.listdir(os.path.join('logbook', 'attachments')), [entry['id']])
        with open('conf/access.json', encoding='utf-8') as f:
            self.assertEqual(json.load(f), {'restricted': False, 'members': {}})
        for name in stored:
            self.assertEqual(os.path.basename(name), name)
            self.assertNotRegex(name, r'[\\/:<>|?*\x00-\x1f]')
            self.assertFalse(name.startswith('.') or name.endswith(('.', ' ')), name)
            self.assertLessEqual(len(name), 100)
            self.assertNotRegex(name.lower(), r'^(con|nul)(\.|$)')
        self.assertIn('tr\u00e4ger \u03b3-ray.png', stored)
        self.assertTrue(any(n.endswith('.pdf') for n in stored))
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual(sorted(a['name'] for a in shown['attachments']), sorted(stored))

    def test_the_names_given_to_safe_name(self):
        for given, kept in (('../../etc/passwd', 'passwd'), ('..\\..\\boot.ini', 'boot.ini'), ('', 'attachment'),
                            ('...', 'attachment'), ('.hidden', 'hidden'), ('COM1', '_COM1'), ('aux.log', '_aux.log'),
                            ('a<b>c.txt', 'a_b_c.txt'), ('plot (final) v2.png', 'plot (final) v2.png'),
                            (None, 'attachment')):
            self.assertEqual(logbook.safe_name(given), kept, given)

    def test_only_a_stored_name_is_served(self):
        entry = self.log(subject='One file')
        self.attach(entry, 'a.png')
        other = self.log(subject='Another')
        self.attach(other, 'b.png')
        for name in ('../' + other['id'] + '/b.png', '..%2F' + other['id'] + '%2Fb.png', 'b.png',
                     '../../../conf/settings.json', '..%2F..%2F..%2Fconf%2Fsettings.json', '%2e%2e/a.png',
                     'a.png/..', 'A.PNG.bak'):
            response = self.client.get(f"/logbook/entries/{entry['id']}/attachments/{name}", headers=self.ana)
            self.assertIn(response.status_code, (404, 308), name)

    def test_a_page_is_never_served_as_a_page(self):
        entry = self.log(subject='A page')
        for name, content in (('page.html', b'<script>alert(1)</script>'),
                              ('drawing.svg', b'<svg xmlns="http://www.w3.org/2000/svg" onload="alert(1)"/>')):
            self.attach(entry, name, content)
            served = self.client.get(f"/logbook/entries/{entry['id']}/attachments/{name}", headers=self.vera)
            self.assertEqual(served.mimetype, 'application/octet-stream')
            self.assertTrue(served.headers['Content-Disposition'].startswith('attachment'))
            self.assertIn('sandbox', served.headers['Content-Security-Policy'])
            served.close()
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual([a['image'] for a in shown['attachments']], [False, False])

    def test_a_file_over_the_limit_is_refused_and_nothing_of_it_is_kept(self):
        self.client.put('/logbook/types', headers=self.ana, json={'max_attachment_mb': 1})
        entry = self.log(subject='Too big')
        refused = self.attach(entry, 'big.bin', b'\x00' * (1024 * 1024 + 1), expect=413)
        self.assertIn('1 MB', refused['message'])
        self.assertFalse(os.path.exists(self.folder(entry)))
        shown = self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()
        self.assertEqual(shown['attachments'], [])
        # Exactly the limit is fine, and an empty file is not a file.
        self.attach(entry, 'fits.bin', b'\x00' * (1024 * 1024))
        self.attach(entry, 'empty.txt', b'', expect=400)
        self.assertEqual(os.listdir(self.folder(entry)), ['fits.bin'])

    def test_a_request_without_a_file_and_too_many_files(self):
        entry = self.log(subject='Many')
        for kwargs in ({'json': {'file': 'x'}}, {'data': {'other': 'x'}, 'content_type': 'multipart/form-data'},
                       {'data': b'raw', 'content_type': 'application/octet-stream'}):
            refused = self.client.post(f"/logbook/entries/{entry['id']}/attachments", headers=self.oleg, **kwargs)
            self.assertEqual(refused.status_code, 400)
        for n in range(logbook.MAX_ATTACHMENTS):
            self.attach(entry, f'f{n}.txt', b'x')
        self.attach(entry, 'one-too-many.txt', b'x', expect=400)

    def test_an_attachment_can_be_removed_by_the_author(self):
        entry = self.log(subject='Wrong plot')
        self.attach(entry, 'wrong.png')
        self.assertEqual(self.client.delete(f"/logbook/entries/{entry['id']}/attachments/wrong.png",
                                            headers=self.olga).status_code, 403)
        removed = self.client.delete(f"/logbook/entries/{entry['id']}/attachments/wrong.png", headers=self.oleg)
        self.assertEqual(removed.status_code, 200)
        self.assertEqual(removed.get_json()['attachments'], [])
        self.assertFalse(os.path.exists(self.folder(entry)))
        self.assertEqual(self.client.delete(f"/logbook/entries/{entry['id']}/attachments/wrong.png",
                                            headers=self.oleg).status_code, 404)


class TimelineTests(LogbookCase):
    def setUp(self):
        super().setUp()
        # In the order of the day: run 41 starts (-6 h), a note during it,
        # run 41 stops (-5 h), a problem between the runs, run 42 starts
        # (-4 h) and is still going, a to-do now.
        self.note = self.log(auth=self.oleg, type='note', subject='Steerer adjusted', text='Now at 3.2 A',
                               run_number=41, tags=['beam'], signed='Oleg K.')
        self.shift(self.note, hours=-5, minutes=-30)
        self.problem = self.log(auth=self.olga, type='problem', subject='Chiller alarm',
                                  text='Water flow low; restarted the CHILLER.', tags=['cooling', 'beam'])
        self.shift(self.problem, hours=-4, minutes=-30)
        self.todo = self.log(auth=self.oleg, type='todo', subject='Order new foils', run_number=42)

    def kinds(self, page):
        return [(i['kind'], i['entry']['subject'] if i['kind'] == 'entry' else i['run']['run_number'])
                for i in page['items']]

    def test_entries_and_runs_are_one_story_newest_first(self):
        page = self.timeline()
        self.assertEqual(self.kinds(page), [
            ('entry', 'Order new foils'), ('run_start', 42), ('entry', 'Chiller alarm'),
            ('run_stop', 41), ('entry', 'Steerer adjusted'), ('run_start', 41)])
        self.assertIsNone(page['next'])
        times = [i['at'] for i in page['items']]
        self.assertEqual(times, sorted(times, reverse=True))
        self.assertTrue(all(t.endswith('Z') for t in times))

    def test_a_run_says_what_it_was_and_shows_its_notes_as_text(self):
        stop = [i for i in self.timeline()['items'] if i['kind'] == 'run_stop'][0]['run']
        self.assertEqual((stop['name'], stop['run_type'], stop['run_type_label'], stop['username']),
                         ('LiF target', 'longrun', 'Long run', 'oleg'))
        self.assertEqual((stop['duration_s'], stop['charge'], stop['flag']), (3600, 12.5, 'good'))
        self.assertEqual(stop['notes'], '[14 Mar 08:10 Oleg] Beam retuned, steerer at 3 A\n')
        going = [i for i in self.timeline()['items'] if i['kind'] == 'run_start' and i['run']['run_number'] == 42][0]
        self.assertIsNone(going['run']['end'])
        # The times of a run are stored as local time; the timeline gives UTC.
        expected = logbook.iso_utc(logbook.local_to_utc(self.t0 + timedelta(hours=1)))
        self.assertEqual([i for i in self.timeline()['items'] if i['kind'] == 'run_stop'][0]['at'], expected)

    def test_a_run_note_added_the_old_way_appears_in_the_timeline(self):
        added = self.client.post('/experiment/append_run_note', headers=self.oleg,
                                 json={'run_number': 42, 'text': 'Pulser on channel 3', 'author': 'Oleg'})
        self.assertEqual(added.status_code, 200, added.get_json())
        start = [i for i in self.timeline()['items'] if i['kind'] == 'run_start' and i['run']['run_number'] == 42][0]
        self.assertIn('Pulser on channel 3', start['run']['notes'])
        self.assertEqual(self.kinds(self.timeline(q='pulser')), [('run_start', 42)])
        with self.app.app_context():
            self.assertEqual(LogEntry.query.count(), 3)          # it stays a run note

    def test_filters(self):
        self.assertEqual(self.kinds(self.timeline(type='problem')), [('entry', 'Chiller alarm')])
        self.assertEqual(self.kinds(self.timeline(type='problem,todo')),
                         [('entry', 'Order new foils'), ('entry', 'Chiller alarm')])
        self.assertEqual(self.kinds(self.timeline(tag='beam')), [('entry', 'Chiller alarm'), ('entry', 'Steerer adjusted')])
        self.assertEqual(self.kinds(self.timeline(tag='cool')), [])          # a whole tag, not part of one
        self.assertEqual(self.kinds(self.timeline(author='OLGA')), [('run_start', 42), ('entry', 'Chiller alarm')])
        self.assertEqual(self.kinds(self.timeline(author='Oleg K.')), [('entry', 'Steerer adjusted')])
        self.assertEqual(self.kinds(self.timeline(run='41')),
                         [('run_stop', 41), ('entry', 'Steerer adjusted'), ('run_start', 41)])
        self.assertEqual(self.kinds(self.timeline(show='runs')), [('run_start', 42), ('run_stop', 41), ('run_start', 41)])
        self.assertEqual(len(self.timeline(show='entries')['items']), 3)
        self.assertEqual(self.kinds(self.timeline(open='1')), [('entry', 'Order new foils'), ('entry', 'Chiller alarm')])

    def test_a_date_range(self):
        def utc(delta):
            return logbook.iso_utc(logbook.local_to_utc(self.t0 + delta))
        page = self.timeline(**{'from': utc(timedelta(minutes=45)), 'to': utc(timedelta(hours=1, minutes=45))})
        self.assertEqual(self.kinds(page), [('entry', 'Chiller alarm'), ('run_stop', 41)])
        today = datetime.now().strftime('%Y-%m-%d')
        tomorrow = (datetime.now() + timedelta(days=1)).strftime('%Y-%m-%d')
        self.assertIn(('entry', 'Order new foils'), self.kinds(self.timeline(**{'from': today, 'to': today})))
        self.assertEqual(self.kinds(self.timeline(**{'from': tomorrow})), [])

    def test_full_text_search_over_subjects_texts_and_run_notes(self):
        self.assertEqual(self.kinds(self.timeline(q='chiller')), [('entry', 'Chiller alarm')])
        self.assertEqual(self.kinds(self.timeline(q='water restarted')), [('entry', 'Chiller alarm')])
        self.assertEqual(self.kinds(self.timeline(q='water foils')), [])
        self.assertEqual(self.kinds(self.timeline(q='steerer')),
                         [('run_stop', 41), ('entry', 'Steerer adjusted'), ('run_start', 41)])
        self.assertEqual(self.kinds(self.timeline(q='retuned')), [('run_stop', 41), ('run_start', 41)])
        # What looks like a pattern is searched for as it is written.
        self.assertEqual(self.kinds(self.timeline(q='%')), [])
        self.assertEqual(self.kinds(self.timeline(q='3_2')), [])
        self.assertEqual(self.kinds(self.timeline(q='3.2')), [('entry', 'Steerer adjusted')])

    def test_bad_filters_are_refused(self):
        for query in ({'run': 'x'}, {'from': 'yesterday'}, {'to': '2026-13-45'}, {'show': 'everything'},
                      {'limit': 'many'}, {'before': 'garbage'}, {'before': '2026-01-01T00:00:00~9~1'},
                      {'from': '2026-03-03', 'to': '2026-03-01'}, {'run': '9' * 30}):
            refused = self.client.get('/logbook/timeline', headers=self.vera, query_string=query)
            self.assertEqual(refused.status_code, 400, query)

    def test_older_pages_are_asked_from_the_server_and_nothing_is_lost_or_repeated(self):
        for n in range(23):
            self.log(subject=f'Bulk {n:02d}')
        everything = self.kinds(self.timeline(limit=200))
        self.assertEqual(len(everything), 29)
        for size in (1, 4, 7, 29, 30):
            seen, cursor, pages = [], None, 0
            while True:
                page = self.timeline(limit=size, **({'before': cursor} if cursor else {}))
                self.assertLessEqual(len(page['items']), size)
                seen += self.kinds(page)
                cursor = page['next']
                pages += 1
                if not cursor:
                    break
                self.assertLess(pages, 40)
            self.assertEqual(seen, everything, f'pages of {size}')

    def test_entries_written_in_the_same_instant_are_all_paged(self):
        with self.app.app_context():
            moment = logbook.utcnow() - timedelta(days=2)
            for row in LogEntry.query.all():
                row.created_at = moment
            for run in RunMetadata.query.all():
                run.start_time = logbook.utc_to_local(moment)
                run.end_time = logbook.utc_to_local(moment)
            db.session.commit()
        seen, cursor = [], None
        for _ in range(10):
            page = self.timeline(limit=2, **({'before': cursor} if cursor else {}))
            seen += self.kinds(page)
            cursor = page['next']
            if not cursor:
                break
        self.assertEqual(len(seen), 7)
        self.assertEqual(len(set(seen)), 7)
        self.assertEqual([k for k, _ in seen], ['entry'] * 3 + ['run_stop'] * 2 + ['run_start'] * 2)

    def test_the_filters_offer_who_wrote_and_which_tags_exist(self):
        facets = self.client.get('/logbook/facets', headers=self.vera).get_json()
        self.assertEqual(facets, {'authors': ['oleg', 'Oleg K.', 'olga'], 'tags': ['beam', 'cooling']})


class ExportTests(LogbookCase):
    def setUp(self):
        super().setUp()
        self.entry = self.log(type='problem', subject='Chiller alarm', text='Water flow low.\n\n- restarted\n- ok',
                                run_number=41, tags=['cooling'], signed='Oleg K.')
        self.attach(self.entry, 'chiller.png')
        self.client.put(f"/logbook/entries/{self.entry['id']}", headers=self.oleg, json={'text': 'Water flow low.'})
        self.old = self.log(subject='Long ago')
        self.shift(self.old, days=-30)

    def test_json_has_everything_with_the_earlier_versions(self):
        response = self.client.get('/logbook/export', headers=self.vera, query_string={'format': 'json'})
        self.assertEqual(response.status_code, 200)
        self.assertIn('attachment', response.headers['Content-Disposition'])
        data = json.loads(response.data)
        self.assertEqual((data['format'], data['version']), ('webdaq-logbook', 1))
        self.assertEqual([e['subject'] for e in data['entries']], ['Long ago', 'Chiller alarm'])
        entry = data['entries'][1]
        self.assertEqual(entry['revisions'][0]['text'], 'Water flow low.\n\n- restarted\n- ok')
        self.assertEqual(entry['attachments'][0]['name'], 'chiller.png')
        self.assertEqual([r['run_number'] for r in data['runs']], [41, 42])
        self.assertEqual(data['runs'][0]['notes'], '[14 Mar 08:10 Oleg] Beam retuned, steerer at 3 A\n')
        self.assertEqual(len(data['types']), 7)
        self.assertIn('Identifier', data['experiment'])

    def test_the_text_reads_as_a_logbook(self):
        response = self.client.get('/logbook/export', headers=self.vera)
        self.assertEqual(response.status_code, 200)
        text = response.data.decode('utf-8')
        self.assertTrue(text.startswith('# Logbook'))
        self.assertIn('Problem: Chiller alarm  [open]', text)
        self.assertIn('By Oleg K. (account oleg) · run 41 · tags: cooling', text)
        self.assertIn(f"Identifier: urn:uuid:{self.entry['id']}", text)
        self.assertIn(f"Attachments: attachments/{self.entry['id']}/chiller.png", text)
        self.assertIn('    Water flow low.', text)
        self.assertIn('Run 41 started', text)
        self.assertIn('Run 41 stopped', text)
        self.assertIn('1 h 00 min · 12.5 uC · flag: good', text)
        self.assertIn('    [14 Mar 08:10 Oleg] Beam retuned, steerer at 3 A', text)
        # Oldest first, a heading per day.
        self.assertLess(text.index('Long ago'), text.index('Run 41 started'))
        self.assertLess(text.index('Run 41 started'), text.index('Chiller alarm'))
        self.assertGreaterEqual(text.count('\n## '), 2)

    def test_a_range_leaves_out_the_rest(self):
        since = (datetime.now() - timedelta(days=1)).strftime('%Y-%m-%d')
        data = json.loads(self.client.get('/logbook/export', headers=self.vera,
                                          query_string={'format': 'json', 'from': since}).data)
        self.assertEqual([e['subject'] for e in data['entries']], ['Chiller alarm'])
        self.assertIsNotNone(data['range']['from'])
        until = (datetime.now() - timedelta(days=10)).strftime('%Y-%m-%d')
        data = json.loads(self.client.get('/logbook/export', headers=self.vera,
                                          query_string={'format': 'json', 'to': until}).data)
        self.assertEqual([e['subject'] for e in data['entries']], ['Long ago'])
        self.assertEqual(data['runs'], [])
        for query in ({'format': 'pdf'}, {'from': 'x'}, {'from': '2026-02-03', 'to': '2026-02-01'}):
            self.assertEqual(self.client.get('/logbook/export', headers=self.vera, query_string=query).status_code, 400)

    def test_the_zip_holds_both_files_and_the_attachments(self):
        response = self.client.get('/logbook/export', headers=self.vera, query_string={'format': 'zip'})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.mimetype, 'application/zip')
        with zipfile.ZipFile(io.BytesIO(response.data)) as archive:
            self.assertEqual(sorted(archive.namelist()),
                             [f"attachments/{self.entry['id']}/chiller.png", 'logbook.json', 'logbook.md'])
            self.assertEqual(archive.read(f"attachments/{self.entry['id']}/chiller.png"), PNG)
            self.assertEqual(len(json.loads(archive.read('logbook.json'))['entries']), 2)
            self.assertIn('Chiller alarm', archive.read('logbook.md').decode('utf-8'))
        response.close()


class RunRecordTests(LogbookCase):
    def test_the_run_directory_lists_the_entries_about_the_run(self):
        os.makedirs(os.path.join('data', 'run41'))
        entry = self.log(type='problem', subject='Chiller alarm', text='Water flow low.', run_number=41,
                           tags=['cooling'], signed='Oleg K.')
        self.log(subject='About nothing in particular')
        self.attach(entry, 'chiller.png')
        with open(os.path.join('data', 'run41', 'metadata.json'), encoding='utf-8') as f:
            metadata = json.load(f)
        self.assertEqual(metadata['Schema Version'], 4)
        self.assertEqual(metadata['Notes'], '[14 Mar 08:10 Oleg] Beam retuned, steerer at 3 A\n')
        self.assertEqual(metadata['Logbook Entries'], [{
            'Identifier': f"urn:uuid:{entry['id']}", 'Time': entry['created'], 'Author': 'Oleg K.',
            'Account': 'oleg', 'Type': 'Problem', 'Subject': 'Chiller alarm', 'Text': 'Water flow low.',
            'Tags': ['cooling'], 'Resolved': None, 'Attachments': ['chiller.png']}])

        with open(os.path.join('data', 'run41', 'ro-crate-metadata.json'), encoding='utf-8') as f:
            crate = {e['@id']: e for e in json.load(f)['@graph']}
        comment = crate[f"urn:uuid:{entry['id']}"]
        self.assertEqual((comment['@type'], comment['name'], comment['text'], comment['additionalType']),
                         ('Comment', 'Chiller alarm', 'Water flow low.', 'Problem'))
        self.assertEqual(crate[comment['author']['@id']]['name'], 'Oleg K.')
        self.assertEqual(crate['./']['comment'], [{'@id': f"urn:uuid:{entry['id']}"}])

        # Moved to another run, then removed: the record follows.
        os.makedirs(os.path.join('data', 'run42'))
        self.client.put(f"/logbook/entries/{entry['id']}", headers=self.oleg, json={'run_number': 42})
        for run, expected in ((41, 0), (42, 1)):
            with open(os.path.join('data', f'run{run}', 'metadata.json'), encoding='utf-8') as f:
                self.assertEqual(len(json.load(f)['Logbook Entries']), expected, run)
        self.client.delete(f"/logbook/entries/{entry['id']}", headers=self.ana)
        with open(os.path.join('data', 'run42', 'metadata.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['Logbook Entries'], [])

    def test_a_run_without_entries_and_a_crate_from_an_older_record(self):
        with self.app.app_context():
            run = RunMetadata.query.filter_by(run_number=42).first()
            snapshot = build_run_metadata_snapshot(run, directory=os.getcwd())
        self.assertEqual(snapshot['Logbook Entries'], [])
        self.assertNotIn('comment', {e['@id']: e for e in ro_crate.build(snapshot)['@graph']}['./'])
        del snapshot['Logbook Entries']
        ro_crate.build(snapshot)


class BackupTests(LogbookCase):
    def test_a_backup_holds_the_entries_the_types_and_the_attachments(self):
        self.client.put('/logbook/types', headers=self.ana, json={'max_attachment_mb': 9})
        entry = self.log(subject='Kept safe', text='With a picture.')
        self.attach(entry, 'picture.png')
        database = backup.database_path(self.app.config['SQLALCHEMY_DATABASE_URI'])
        with unittest.mock.patch.dict(os.environ, {'WEBDAQ_HOME': os.path.join(os.getcwd(), 'home')}):
            made = backup.create('.', database=database)
        self.assertEqual(made['included']['logbook'], 1)
        archive = os.path.join('backups', made['name'])
        with zipfile.ZipFile(archive) as z:
            names = set(z.namelist())
        self.assertIn(f"logbook/attachments/{entry['id']}/picture.png", names)
        self.assertIn('conf/logbook.json', names)
        self.assertIn('app.db', names)

        with tempfile.TemporaryDirectory() as target:
            restored = os.path.join(target, 'restored')
            backup.restore(archive, restored)
            with open(os.path.join(restored, 'logbook', 'attachments', entry['id'], 'picture.png'), 'rb') as f:
                self.assertEqual(f.read(), PNG)
            con = sqlite3.connect(os.path.join(restored, 'app.db'))
            try:
                rows = con.execute('SELECT identifier, subject, text, author FROM log_entry').fetchall()
            finally:
                con.close()
            self.assertEqual(rows, [(entry['id'], 'Kept safe', 'With a picture.', 'oleg')])


class ElogTests(LogbookCase):
    def test_an_entry_can_be_copied_to_the_elog_once(self):
        entry = self.log(type='problem', subject='Chiller alarm', text='Water flow low.', run_number=41, signed='Oleg K.')
        self.attach(entry, 'chiller.png')
        posted = {}

        class Client:
            def post_entry(self, text, attributes, attachments=None, **_):
                posted.update(text=text, attributes=attributes)
                with tempfile.TemporaryDirectory() as tmp:
                    for upload in attachments:
                        upload.save(os.path.join(tmp, upload.filename))
                    posted['files'] = sorted(os.listdir(tmp))
                return 77

        with unittest.mock.patch('app.services.elog_client.get_elog_client', return_value=Client()):
            done = self.client.post(f"/logbook/entries/{entry['id']}/elog", headers=self.oleg)
            self.assertEqual(done.status_code, 200, done.get_json())
            self.assertEqual(done.get_json()['elog_id'], 77)
            again = self.client.post(f"/logbook/entries/{entry['id']}/elog", headers=self.oleg)
            self.assertEqual(again.status_code, 409)
        self.assertEqual(posted['text'], 'Run 41\n\nWater flow low.')
        self.assertEqual(posted['attributes'], {'Author': 'Oleg K.', 'Subject': 'Chiller alarm', 'Type': 'Problem'})
        self.assertEqual(posted['files'], ['chiller.png'])

    def test_a_refusal_of_the_elog_server_is_said_and_the_entry_stays(self):
        from app.services.elog_client import ElogError
        entry = self.log(subject='Not posted')

        class Client:
            def post_entry(self, **_):
                raise ElogError('ELOG posting is switched off in Settings → ELOG.')

        with unittest.mock.patch('app.services.elog_client.get_elog_client', return_value=Client()):
            refused = self.client.post(f"/logbook/entries/{entry['id']}/elog", headers=self.oleg)
        self.assertEqual(refused.status_code, 502)
        self.assertIn('switched off', refused.get_json()['message'])
        self.assertIsNone(self.client.get(f"/logbook/entries/{entry['id']}", headers=self.vera).get_json()['elog_id'])


class MigrationTests(unittest.TestCase):
    """scripts/ensure_db.py is what brings a project's database up to date at start."""

    BEFORE = """
        CREATE TABLE user (id INTEGER NOT NULL PRIMARY KEY, username VARCHAR(64),
                           email VARCHAR(120), password_hash VARCHAR(128));
        CREATE TABLE run_metadata (id INTEGER NOT NULL PRIMARY KEY, run_number INTEGER,
            start_time DATETIME, end_time DATETIME, notes TEXT, accumulated_charge FLOAT,
            target_name VARCHAR(64), terminal_voltage FLOAT, probe_voltage FLOAT,
            run_type VARCHAR(64), flag VARCHAR(32), user_id INTEGER, board_info TEXT,
            software_versions TEXT, sync_mode VARCHAR(32), username VARCHAR(64), parameters TEXT,
            identifier VARCHAR(36), doi VARCHAR(255));
        INSERT INTO run_metadata (id, run_number, notes, identifier)
            VALUES (1, 41, 'first', '11111111-1111-4111-8111-111111111111');
        CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY);
        INSERT INTO alembic_version VALUES ('e2f8c5b17a40');
    """

    def _ensure(self, path):
        env = dict(os.environ, DATABASE_URL=f'sqlite:///{path}', TEST_FLAG='True')
        res = subprocess.run([sys.executable, os.path.join(SERVER_DIR, 'scripts', 'ensure_db.py'),
                              os.path.join(SERVER_DIR, 'migrations')],
                             env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
        return res.stdout

    def test_a_database_at_the_head_before_gets_the_table_and_keeps_its_runs(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'app.db')
            con = sqlite3.connect(path)
            con.executescript(self.BEFORE)
            con.commit()
            con.close()
            output = self._ensure(path)
            # The migration did it, not the repair that stands in for one.
            self.assertNotIn('Repaired', output)
            con = sqlite3.connect(path)
            try:
                self.assertEqual(con.execute('SELECT version_num FROM alembic_version').fetchall(),
                                 [('f4a6d9c3b752',)])
                columns = {row[1]: row for row in con.execute('PRAGMA table_info(log_entry)')}
                self.assertEqual(set(columns), {c.name for c in LogEntry.__table__.columns})
                self.assertTrue(columns['identifier'][3] and columns['created_at'][3])      # NOT NULL
                indexes = {row[1]: row[2] for row in con.execute('PRAGMA index_list(log_entry)')}
                self.assertEqual(indexes.get('ix_log_entry_identifier'), 1)                 # unique
                for name in ('ix_log_entry_created_at', 'ix_log_entry_run_number', 'ix_log_entry_reply_to',
                             'ix_log_entry_entry_type'):
                    self.assertIn(name, indexes)
                self.assertEqual(con.execute('SELECT run_number, notes, identifier FROM run_metadata').fetchall(),
                                 [(41, 'first', '11111111-1111-4111-8111-111111111111')])
                con.execute("INSERT INTO log_entry (identifier, created_at, text) VALUES "
                            "('22222222-2222-4222-8222-222222222222', '2026-03-14 08:00:00', 'kept')")
                con.commit()
            finally:
                con.close()
            # Again: nothing to do, nothing lost.
            self.assertNotIn('Repaired', self._ensure(path))
            con = sqlite3.connect(path)
            try:
                self.assertEqual(con.execute('SELECT text FROM log_entry').fetchall(), [('kept',)])
            finally:
                con.close()

    def test_the_model_and_the_migration_agree(self):
        """A fresh database (every migration) and db.create_all() make the same table."""
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, 'app.db')
            self._ensure(path)
            con = sqlite3.connect(path)
            try:
                migrated = {(r[1], r[2].upper(), r[3]) for r in con.execute('PRAGMA table_info(log_entry)')}
            finally:
                con.close()
        from sqlalchemy.dialects import sqlite
        declared = {(c.name, str(c.type.compile(dialect=sqlite.dialect())).upper(), int(not c.nullable))
                    for c in LogEntry.__table__.columns}
        self.assertEqual(migrated, declared)


if __name__ == '__main__':
    unittest.main()
