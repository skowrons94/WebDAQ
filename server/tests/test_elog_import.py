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
