"""
A CAEN board's settings file written by an older WebDAQ lacks registers the
current list keeps (6.1 kept 108 of a V1724's DPP-PHA registers: no Pre
Trigger, no LVDS new features). caendaq resets the board at each start and
writes back only what the file has, so a missing register went back to its
default at every run. Now the missing ones are read from the board and added;
what the file has is never changed; nothing missing, nothing is asked.
"""

import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import tests  # noqa: F401  (scratch installation directory and run database)

from app.boards.drivers import caen, caen_registers
from app.boards.drivers.base import settings_path
from app.utils import register_maps

BOARD = {'id': 0, 'name': 'V1724G', 'dpp': 'DPP-PHA', 'chan': 8, 'amc_firmware': '128.81'}


class Board:
    """Answers register reads like a board (value = address + 1), records them."""

    def __init__(self, unreadable=(), absent=()):
        self.reads, self.unreadable, self.absent = [], set(unreadable), set(absent)

    def read_register(self, board_id, address):
        self.reads.append(address)
        if address in self.unreadable:
            return None
        if address in self.absent:
            return 0xFFFFFFFF
        return address + 1


def full_file():
    wanted = register_maps.register_map(BOARD['name'], BOARD['dpp'], BOARD['amc_firmware'])
    regs = {}
    for address, name, channel in register_maps.addresses(wanted, 8, 'x724'):
        regs[register_maps.key(address)] = {'name': name, 'channel': channel,
                                            'address': f'0x{address:04X}', 'value': '0x7'}
    return {'dgtzs': {'BoardName': 'V1724G'}, 'registers': regs}


class Completion(unittest.TestCase):
    def setUp(self):
        self.old = os.getcwd()
        self.dir = tempfile.mkdtemp()
        os.chdir(self.dir)
        os.makedirs('conf')
        self.addCleanup(lambda: (os.chdir(self.old), shutil.rmtree(self.dir, ignore_errors=True)))
        self.driver = caen.CaenDriver.__new__(caen.CaenDriver)
        self.board = Board()
        self.driver._probes = self.board
        for target in (mock.patch.object(caen, '_test_flag', return_value=False),
                       mock.patch('app.services.demo.is_simulated', return_value=False)):
            target.start()
            self.addCleanup(target.stop)

    def write(self, data):
        with open(settings_path(BOARD), 'w') as f:
            json.dump(data, f)

    def read(self):
        with open(settings_path(BOARD)) as f:
            return json.load(f)['registers']

    def file_like_61(self):
        """No Pre Trigger, no 0x81A0; a stray per-channel Record Length; own values."""
        data = full_file()
        for c in range(8):
            del data['registers'][register_maps.key(0x1038 + c * 0x100)]
            data['registers'][f'reg_{0x1020 + c * 0x100:04X}'] = {
                'name': 'Record Length', 'channel': c, 'address': f'0x{0x1020 + c * 0x100:04X}', 'value': '0x9'}
        del data['registers']['reg_81A0']
        data['registers']['reg_1054']['value'] = '0x20'           # a value someone set
        return data

    def test_0x81a0_is_kept_for_every_family(self):
        for model, dpp in (('V1724G', 'DPP-PHA'), ('V1725', 'DPP-PHA'), ('V1730', 'DPP-PSD'),
                           ('V1720', 'DPP-PSD'), ('V1724', 'DPP-PHA')):
            self.assertIn(0x81A0, register_maps.register_map(model, dpp, '128.10'), model)

    def test_a_61_file_gets_only_what_it_lacks(self):
        self.write(self.file_like_61())
        before = self.read()
        self.driver._complete_settings(BOARD)
        after = self.read()
        added = set(after) - set(before)
        self.assertEqual(added, {register_maps.key(0x1038 + c * 0x100) for c in range(8)} | {'reg_81A0'})
        self.assertEqual(sorted(self.board.reads), sorted(int(after[k]['address'], 16) for k in added))
        self.assertEqual(after['reg_81A0'], {'name': 'Front Panel LVDS I/O New Features', 'channel': 0,
                                             'address': '0x81A0', 'value': '0x81A1'})
        for k, v in before.items():
            self.assertEqual(after[k], v, k)                      # nothing it had is changed
        self.assertEqual(after['reg_1054']['value'], '0x20')

    def test_a_complete_file_does_not_ask_the_board(self):
        self.write(full_file())
        self.driver._complete_settings(BOARD)
        self.assertEqual(self.board.reads, [])

    def test_unreadable_registers_are_left_out_and_tried_again(self):
        self.write(self.file_like_61())
        self.board.unreadable, self.board.absent = {0x81A0}, {0x1138}
        self.driver._complete_settings(BOARD)
        after = self.read()
        self.assertNotIn('reg_81A0', after)
        self.assertNotIn('reg_1138', after)
        self.assertIn('reg_1038', after)
        self.board.unreadable, self.board.absent, self.board.reads = set(), set(), []
        self.driver._complete_settings(BOARD)
        self.assertEqual(sorted(self.board.reads), [0x1138, 0x81A0])
        self.assertIn('reg_81A0', self.read())

    def test_write_only_registers_are_never_made_up(self):
        board = dict(BOARD, name='V1781')
        data = full_file()
        with open(settings_path(board), 'w') as f:
            json.dump(data, f)
        missing = {a for a, _, _ in caen_registers.missing_registers(board)}
        self.assertFalse({a for a in missing if (a & 0xF0FF) == register_maps.COARSE_GAIN})

    def test_a_simulated_board_is_left_alone(self):
        self.write(self.file_like_61())
        with mock.patch('app.services.demo.is_simulated', return_value=True):
            self.driver._complete_settings(BOARD)
        self.assertEqual(self.board.reads, [])

    def test_ensure_settings_completes_an_existing_file(self):
        self.write(self.file_like_61())
        with mock.patch.object(caen_registers, 'ensure_recording_bits'):
            self.driver.ensure_settings(BOARD)
        self.assertIn('reg_1038', self.read())


if __name__ == '__main__':
    unittest.main()
