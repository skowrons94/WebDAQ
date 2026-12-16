"""Current readers read whole answers. RBD 9103: a line cut by a read timeout must not become a sample
in amperes. On pc-luna-daq (run 1458) three such lines read 38.6 uA as
38.6 A, and each added ~38.6 C to the run charge."""
import logging
import types
import unittest

import tests  # noqa: F401  (scratch installation directory and run database)
from app.readers.current import rbd9103, tetramm

C = rbd9103.RBD9103Controller


def reader():
    return types.SimpleNamespace(logger=logging.getLogger('test'), _partial=b'')


class StandardSampleTests(unittest.TestCase):
    def parse(self, line):
        return C._parse_standard_speed_sample(reader(), line)

    def test_units(self):
        self.assertAlmostEqual(self.parse('S=,Range=200uA,+038.71,uA')[2], 38.71e-6)
        self.assertAlmostEqual(self.parse('S=S,Range=002nA,+0.0072,nA')[2], 0.0072e-9)
        self.assertAlmostEqual(self.parse('S=,Range=002mA,+1.5,mA')[2], 1.5e-3)

    def test_a_cut_or_unknown_unit_is_no_sample(self):
        for line in ('S=,Range=200uA,+038.71,u', 'S=,Range=200uA,+038.71,A ',
                     'S=,Range=200uA,+038.71,xA', 'S=,Range=200uA,+038.71'):
            self.assertIsNone(self.parse(line), line)


class HighSpeedSampleTests(unittest.TestCase):
    def test_a_cut_unit_gives_no_samples(self):
        r = reader()
        self.assertEqual(len(C._parse_high_speed_sample(r, '&s=,Range=200uA,1,2,3,uA')), 3)
        self.assertEqual(C._parse_high_speed_sample(r, '&s=,Range=200uA,1,2,3,u'), [])


class LineTests(unittest.TestCase):
    def test_a_line_cut_by_the_timeout_is_joined_with_its_rest(self):
        r = reader()
        self.assertEqual(C._complete_lines(r, b'S=,Range=200uA,+038.71,u'), [])
        self.assertEqual(C._complete_lines(r, b'A\r\nS=,Range=200uA,+038.70,uA\r\n'),
                         ['S=,Range=200uA,+038.71,uA', 'S=,Range=200uA,+038.70,uA'])
        self.assertEqual(r._partial, b'')

    def test_garbage_without_end_of_line_does_not_grow_forever(self):
        r = reader()
        for _ in range(10):
            C._complete_lines(r, b'\x00' * 512)
        self.assertLessEqual(len(r._partial), 1024)


class TetrammReplyTests(unittest.TestCase):
    def test_a_reply_split_by_tcp_is_read_whole(self):
        class Sock:
            parts = [b'3.871', b'E-05 1.0E-09\r\n']

            def send(self, data):
                pass

            def recv(self, n):
                return self.parts.pop(0)

        t = types.SimpleNamespace(socket=Sock(), logger=logging.getLogger('test'), _silent=False)
        self.assertEqual(tetramm.TetrAMMController._send_command(t, 'GET:DATA'), b'3.871E-05 1.0E-09\r\n')


if __name__ == '__main__':
    unittest.main()
