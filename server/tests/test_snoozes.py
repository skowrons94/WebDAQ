"""
Warnings put away for a while, by each person for themself.

* hidden for the minutes asked, then back; each person's own;
* a viewer may hide warnings from their own pages; nothing is recorded in
  the audit trail; only known kinds of warning, and 1 minute to a week.
"""

import os
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)

from app.services import audit, snoozes                     # noqa: E402
from tests.test_api_tokens import WithTokens                 # noqa: E402


class Service(unittest.TestCase):
    def setUp(self):
        self._cwd = os.getcwd()
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        os.chdir(self._tmp.name)

    def tearDown(self):
        os.chdir(self._cwd)
        self._tmp.cleanup()

    def test_back_when_the_time_is_up(self):
        snoozes.hide('ana', 'fault:stats', 60, now=1000)
        self.assertEqual(snoozes.active('ana', now=1000 + 59 * 60), {'fault:stats': 1000 + 3600})
        self.assertEqual(snoozes.active('ana', now=1000 + 3601), {})
        self.assertEqual(snoozes.active('olga', now=1000), {})

    def test_shown_again_and_checked(self):
        snoozes.hide('ana', 'channel:0:3:pileup', 30)
        self.assertEqual(list(snoozes.show('ana', 'channel:0:3:pileup')), [])
        for key, minutes in (('stats', 60), ('fault:', 60), ('fault:x/../y', 60), ('fault:stats', 0),
                             ('fault:stats', 10**6), ('fault:stats', True), ('fault:stats', '60')):
            with self.assertRaises(snoozes.SnoozeError, msg=(key, minutes)):
                snoozes.hide('ana', key, minutes)


class Routes(WithTokens):
    def test_each_person_hides_for_themself(self):
        r = self.client.put('/me/snoozes/fault:stats', headers=self.victor, json={'minutes': 480})
        self.assertEqual(r.status_code, 200, r.get_json())
        self.assertIn('fault:stats', r.get_json()['hidden'])
        self.assertEqual(self.client.get('/me/snoozes', headers=self.olga).get_json()['hidden'], {})
        mine = self.client.get('/me/snoozes', headers=self.victor).get_json()
        self.assertIn('fault:stats', mine['hidden'])
        self.assertEqual(mine['choices_min'], [60, 480, 1440, 10080])
        self.assertEqual(self.client.delete('/me/snoozes/fault:stats', headers=self.victor).get_json()['hidden'], {})
        self.assertEqual(self.client.put('/me/snoozes/nope', headers=self.victor, json={'minutes': 5}).status_code, 400)
        self.assertEqual(self.client.get('/me/snoozes').status_code, 401)

    def test_not_in_the_audit_trail(self):
        self.assertFalse(audit.should_record('snoozes.set_snooze', 'PUT'))
        self.assertFalse(audit.should_record('snoozes.clear_snooze', 'DELETE'))


if __name__ == '__main__':
    unittest.main()
