"""
Reading the charge never touches the current module.

GET /current/accumulated used to reset the module (stop, disconnect,
initialise) whenever its sampling thread had stopped: every page and app
that polled the charge did it, during runs too. A stopped thread is now
started again by service.supervise() alone, with a growing wait.
"""

import os
import unittest
from unittest import mock

os.environ.setdefault('TEST_FLAG', 'True')

import tests  # noqa: F401,E402  (scratch installation directory and run database)
from tests import test_account                # noqa: E402

from app import create_app                    # noqa: E402
from app.readers.current import service       # noqa: E402
from app.utils.jwt_utils import generate_token  # noqa: E402


class Stopped:
    """Connected, its sampling thread gone."""
    label = 'Meter'

    def __init__(self):
        self.resets = 0
        self.alive = False

    def is_connected(self):
        return True

    def check_thread(self):
        return self.alive

    def reset(self):
        self.resets += 1

    def get_accumulated_charge(self):
        return 4.2


class SuperviseTests(unittest.TestCase):
    def setUp(self):
        self.ctrl = Stopped()
        # The module's own supervisor thread (every 15 s) must not act on this
        # controller meanwhile: it calls supervise by name, so it gets a no-op.
        self.supervise = service.supervise
        for p in (mock.patch.object(service, 'controller', self.ctrl),
                  mock.patch.object(service, 'supervise', lambda now=None: False),
                  mock.patch.dict(service._restart, {'at': 0.0, 'wait': 0.0})):
            p.start()
            self.addCleanup(p.stop)

    def test_reading_the_charge_never_resets(self):
        app = create_app()
        with app.app_context():
            token = generate_token(test_account())
        client = app.test_client()
        for _ in range(3):
            r = client.get('/current/accumulated', headers={'Authorization': f'Bearer {token}'})
            self.assertEqual(r.get_json(), 4.2)
        self.assertEqual(self.ctrl.resets, 0)

    def test_restarted_by_the_supervisor_with_a_growing_wait(self):
        self.assertTrue(self.supervise(now=100.0))
        self.assertEqual(self.ctrl.resets, 1)
        self.assertFalse(self.supervise(now=110.0))        # within 15 s
        self.assertTrue(self.supervise(now=116.0))
        self.assertFalse(self.supervise(now=140.0))        # now 30 s
        self.assertTrue(self.supervise(now=147.0))
        self.assertEqual(self.ctrl.resets, 3)
        self.ctrl.alive = True                                 # sampling again
        self.assertFalse(self.supervise(now=1000.0))
        self.assertEqual(service._restart, {'at': 0.0, 'wait': 0.0})


if __name__ == '__main__':
    unittest.main()
