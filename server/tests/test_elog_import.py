"""
An ELOG logbook brought into this one: its .log files (alone or zipped with
their attachments), with dates, authors, types, answers, runs and HTML or
ELCode texts; a second import skips what is already here.
"""

import io
import os
import time
import zipfile

import tests  # noqa: F401  (scratch installation directory and run database)
from tests.test_experiment_access import InItsOwnExperiment

LOG = """$@MID@$: 1
Date: Mon, 07 Dec 2026 02:10:00 +0100
Reply to: 2
Author: Anna
Type: Problem
Subject: Chiller alarm
Run: 3
Attachment: 261207_021000_spectrum.png
Encoding: plain
========================================
Chiller tripped at 02:05.
Restarted.

$@MID@$: 2
Date: Mon, 07 Dec 2026 02:30:00 +0100
In reply to: 1
Author: Luca
Type: Routine
Subject: Re: Chiller alarm
Shift: Night
Encoding: HTML
========================================
<p>Fixed the <b>pump</b>.</p><ul><li>flow 3 l/min</li></ul><script>x()</script>

$@MID@$: 3
Date: Mon, 07 Dec 2026 03:00:00 +0100
Author: Anna
Subject: ELCode
Encoding: ELCode
========================================
[b]Beam[/b] back, see [url=http://lab/x]the plot[/url].
"""


class ElogImport(InItsOwnExperiment):
    def setUp(self):
        super().setUp()
        self.make('ana', 'admin')
        self.make('olek', 'operator')
        self.ana, self.olek = self.login('ana'), self.login('olek')
        from app import db
        from app.models.run_metadata import RunMetadata
        from datetime import datetime
        with self.app.app_context():
            db.session.add(RunMetadata(run_number=3, start_time=datetime(2026, 12, 7, 1, 0)))
            db.session.commit()

    def send(self, files, who=None):
        data = {'files': [(io.BytesIO(content), name) for name, content in files]}
        return self.client.post('/elog/import', data=data, headers=who or self.ana,
                                content_type='multipart/form-data')

    def wait(self):
        for _ in range(200):
            state = self.client.get('/elog/import', headers=self.ana).get_json()
            if state['state'] in ('done', 'failed'):
                return state
            time.sleep(0.05)
        self.fail('the import did not finish')

    def zipped(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('Physics/2026/261207a.log', LOG)
            archive.writestr('Physics/2026/261207_021000_spectrum.png', b'\x89PNG fake')
        return buffer.getvalue()

    def entries(self):
        from app.models.log_entry import LogEntry
        with self.app.app_context():
            return {e.elog_id: (e.subject, e.author, e.entry_type, e.type_label, e.text, e.run_number,
                                e.reply_to, e.identifier, e.get_attachments(), e.created_at)
                    for e in LogEntry.query.all()}

    def test_a_zipped_logbook_with_its_attachments(self):
        self.assertEqual(self.send([('Physics.zip', self.zipped())]).status_code, 202)
        state = self.wait()
        self.assertEqual(state['state'], 'done', state)
        self.assertEqual((state['imported'], state['attachments']), (3, 1), state)
        got = self.entries()
        subject, author, kind, label, text, run, reply, ident, files, at = got[1]
        self.assertEqual((subject, author, kind, run), ('Chiller alarm', 'Anna', 'problem', 3))
        self.assertEqual(at.isoformat(), '2026-12-07T01:10:00')          # UTC
        self.assertEqual([f['name'] for f in files], ['spectrum.png'])
        with open(os.path.join('logbook', 'attachments', ident, 'spectrum.png'), 'rb') as f:
            self.assertEqual(f.read(), b'\x89PNG fake')
        answer = got[2]
        self.assertEqual(answer[6], ident)                               # the same thread
        self.assertEqual(answer[3], 'Routine')                           # ELOG's own type kept
        self.assertIn('Shift: Night', answer[4])
        self.assertIn('**pump**', answer[4])
        self.assertIn('- flow 3 l/min', answer[4])
        self.assertNotIn('x()', answer[4])
        self.assertIn('**Beam** back, see [the plot](http://lab/x).', got[3][4])

        # Again: nothing doubled.
        self.send([('Physics.zip', self.zipped())])
        state = self.wait()
        self.assertEqual((state['imported'], state['skipped']), (0, 3), state)
        self.assertEqual(len(self.entries()), 3)

    def zipped_as(self, folder):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr(f'{folder}/2026/261207a.log', LOG)
        return buffer.getvalue()

    def test_a_subject_edited_here_is_not_imported_again(self):
        from app import db
        from app.models.log_entry import LogEntry
        self.send([('Physics.zip', self.zipped())])
        self.assertEqual(self.wait()['imported'], 3)
        with self.app.app_context():
            entry = LogEntry.query.filter_by(elog_id=1).first()
            self.assertEqual(entry.elog_source, 'folder:Physics')
            entry.subject = 'Chiller alarm (pump replaced)'
            db.session.commit()
        self.send([('Physics.zip', self.zipped())])
        state = self.wait()
        self.assertEqual((state['imported'], state['skipped']), (0, 3), state)

    def test_another_logbook_with_the_same_numbers_is_its_own(self):
        self.send([('Physics.zip', self.zipped_as('Physics'))])
        self.assertEqual(self.wait()['imported'], 3)
        self.send([('Target.zip', self.zipped_as('Target'))])
        state = self.wait()
        self.assertEqual((state['imported'], state['skipped']), (3, 0), state)
        got = self.entries()       # keyed by number: the second logbook's
        from app.models.log_entry import LogEntry
        with self.app.app_context():
            sources = sorted({e.elog_source for e in LogEntry.query.all()})
            answer = LogEntry.query.filter_by(elog_id=2, elog_source='folder:Target').first()
            first = LogEntry.query.filter_by(elog_id=1, elog_source='folder:Target').first()
            self.assertEqual(answer.reply_to, first.identifier, 'threads stay within their logbook')
        self.assertEqual(sources, ['folder:Physics', 'folder:Target'])
        self.assertTrue(got)

    def test_a_zip_with_two_logbooks_keeps_both(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('logbooks/Target_lab/2026/261207a.log', LOG)
            archive.writestr('logbooks/Accel/261207a.log', LOG)
        self.send([('all.zip', buffer.getvalue())])
        state = self.wait()
        self.assertEqual(state['imported'], 6, state)
        from app.models.log_entry import LogEntry
        with self.app.app_context():
            for folder in ('Target_lab', 'Accel'):
                first = LogEntry.query.filter_by(elog_id=1, elog_source=f'folder:{folder}').first()
                answer = LogEntry.query.filter_by(elog_id=2, elog_source=f'folder:{folder}').first()
                self.assertEqual(answer.reply_to, first.identifier, folder)
        self.send([('all.zip', buffer.getvalue())])
        self.assertEqual(self.wait()['skipped'], 6)

    def test_an_entry_without_a_subject_is_not_doubled(self):
        log = LOG.replace('Subject: ELCode\n', '')
        self.send([('Physics.zip', self.zipped_with(log))])
        self.assertEqual(self.wait()['imported'], 3)
        self.send([('Physics.zip', self.zipped_with(log))])
        state = self.wait()
        self.assertEqual((state['imported'], state['skipped']), (0, 3), state)

    def zipped_with(self, log):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, 'w') as archive:
            archive.writestr('Physics/261207a.log', log)
        return buffer.getvalue()

    def test_category_unknown_and_old_runs_stay_as_lines(self):
        log = LOG.replace('Type: Routine\n', 'Type: Routine\nCategory: Cooling\nRun: 999\n')
        log = log.replace('Date: Mon, 07 Dec 2026 03:00:00 +0100\nAuthor: Anna\n',
                          'Date: Mon, 07 Dec 2020 03:00:00 +0100\nAuthor: Anna\nType: Problem\nRun: 3\n')
        self.send([('Physics.zip', self.zipped_with(log))])
        self.assertEqual(self.wait()['imported'], 3)
        from app.models.log_entry import LogEntry
        with self.app.app_context():
            answer = LogEntry.query.filter_by(elog_id=2).first()
            self.assertIn('Category: Cooling', answer.text)
            self.assertIn('Run: 999', answer.text)
            self.assertIsNone(answer.run_number)
            old = LogEntry.query.filter_by(elog_id=3).first()
            self.assertIsNone(old.run_number, 'run 3 of 2020 is not the run 3 recorded here')
            self.assertIn('Run: 3', old.text)
            # A problem of 2020 is history: in as done, on its own date.
            self.assertEqual(old.entry_type, 'problem')
            self.assertEqual(old.resolved_by, 'ELOG import')
            self.assertEqual(old.resolved_at, old.created_at)
            # Today's run 3, written during it, is linked.
            self.assertEqual(LogEntry.query.filter_by(elog_id=1).first().run_number, 3)

    def test_html_tables_and_elcode_lists(self):
        from app.services.elog_import import elcode_to_text, html_to_text
        table = html_to_text('<table><tr><th>Ch</th><th>Rate</th></tr><tr><td>0</td><td>1|2</td></tr></table>x')
        self.assertIn('| Ch | Rate |\n| --- | --- |\n| 0 | 1\\|2 |', table)
        text = elcode_to_text('[list][*]one[*]two[/list]After. [img]261207_021000_spec.png[/img]')
        self.assertIn('- two\n\nAfter. [spec.png]', text)

    def test_the_logbook_name_of_files(self):
        from app.services.elog_import import logbook_name
        self.assertEqual(logbook_name(['Physics/2026/261207a.log']), 'Physics')
        self.assertEqual(logbook_name(['logbooks/Target/261207a.log']), 'Target')
        self.assertEqual(logbook_name(['261207a.log'], 'Physics.zip'), 'Physics')

    def test_log_files_alone_and_who_may(self):
        self.assertEqual(self.send([('261207a.log', LOG.encode('latin-1'))], self.olek).status_code, 403)
        self.assertEqual(self.send([('notes.txt', b'x')]).status_code, 400)
        self.assertEqual(self.send([('261207a.log', LOG.encode())]).status_code, 202)
        state = self.wait()
        self.assertEqual(state['imported'], 3, state)
        self.assertTrue(any('spectrum.png not found' in w for w in state['warnings']), state)

    def test_no_entries_says_so(self):
        self.send([('empty.log', b'nothing here')])
        state = self.wait()
        self.assertEqual(state['state'], 'failed')
        self.assertIn('No ELOG entries found', state['message'])

    def test_the_server_must_be_set(self):
        response = self.client.post('/elog/import', json={'source': 'server'}, headers=self.ana)
        self.assertEqual(response.status_code, 400)
