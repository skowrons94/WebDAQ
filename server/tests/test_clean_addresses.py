"""
No GET acts: every address that changes something takes POST, PUT or DELETE.

A link followed, a page prefetched, a script or an assistant that only means
to read cannot change a register, the beam-current module or a run with a GET.
The old acting GETs now answer 405 and change nothing.
"""

import os
import re
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)

from app.utils.jwt_utils import ACTING_GETS, VIEWER_MAY_POST  # noqa: E402
from tests.test_api_tokens import WithTokens                 # noqa: E402

OLD_ACTING_GETS = (
    '/current/set_ip_port/10.0.0.1/10001',
    '/current/connect',
    '/current/start/12',
    '/current/set/RNG/AUTO',
    '/digitizer/update',
    '/digitizer/polarity/0/0/1',
    '/digitizer/channel/0/0/1',
    '/digitizer/0/reg_1080/5',
)


class NoGetActs(WithTokens):
    def test_there_is_no_acting_get_left(self):
        self.assertEqual(ACTING_GETS, frozenset())

    def test_the_old_acting_gets_change_nothing(self):
        for url in OLD_ACTING_GETS:
            # 405 where the address now takes POST, 404 where it is gone.
            self.assertIn(self.client.get(url, headers=self.olga).status_code, (404, 405), url)

    def test_the_new_ones_take_their_values_in_the_body(self):
        r = self.client.post('/current/set/RNG', headers=self.olga, json={})
        self.assertEqual(r.status_code, 400)
        r = self.client.post('/digitizer/channel/0/0', headers=self.olga, json={'value': 'yes'})
        self.assertEqual(r.status_code, 400)


class TheTuningTable(WithTokens):
    """doc/api.md section 4, checked against the server: every address exists
    with its method, and needs the role the table says."""

    def test_every_row_exists_and_needs_what_it_says(self):
        doc = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
                           'doc', 'api.md')
        with open(doc, encoding='utf-8') as f:
            section = f.read().split('## 4. Tuning a board', 1)[1]
        rows = re.findall(r'^\| (GET|POST|PUT|DELETE) \| `(/[^`]+)` \| (\w+) \|', section, re.M)
        self.assertGreaterEqual(len(rows), 8)
        adapter = self.app.url_map.bind('localhost')
        for method, address, who in rows:
            endpoint, _ = adapter.match(re.sub(r'<[^>]+>', '0', address), method=method)
            acts = method != 'GET' and endpoint not in VIEWER_MAY_POST
            self.assertEqual(who, 'operator' if acts else 'viewer', address)


if __name__ == '__main__':
    unittest.main()
