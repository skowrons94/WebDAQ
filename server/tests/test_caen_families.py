"""
Each CAEN family keeps the registers its manual lists (doc/caen-manuals/):
x725/x730 PHA UM5678 rev5 and PSD UM4380 rev7, x724/x781/x782 PHA UM6769
rev4 or the legacy UM5407 rev3, x720 PSD UM4855 rev1. A register that does
not exist on a board is neither read, replayed nor written live.
"""

import json
import os
import tempfile
import unittest
from unittest import mock

from app.utils import caen_families, register_maps
from app.utils.board_defaults import default_registers
from app.utils.safe_registers import is_online_safe, safe_register_names
from app.services.board_scanner import dpp_from_firmware, firmware_note


def bases(regs):
    """Channel-0 / board addresses of a dump."""
    out = set()
    for entry in regs.values():
        a = int(entry['address'], 16)
        out.add(a & 0xF0FF if a < 0x2000 else a)
    return out


class Families(unittest.TestCase):
    def test_family_from_the_model_name(self):
        for name, family in (('V1725S', 'x725'), ('DT5730SB', 'x730'), ('VX1724', 'x724'),
                             ('N6725', 'x725'), ('V1782', 'x782'), ('DT5781', 'x781'),
                             ('V1720E', 'x720'), ('DT5790', 'x720'), ('', None), ('SIS3316', None)):
            self.assertEqual(caen_families.family(name), family, name)

    def test_legacy_pha_is_an_x724_or_x781_below_128_64(self):
        self.assertTrue(caen_families.legacy_pha('V1724', '128.53'))
        self.assertFalse(caen_families.legacy_pha('V1724', '128.78'))
        self.assertFalse(caen_families.legacy_pha('V1724', ''))          # unknown: current
        self.assertFalse(caen_families.legacy_pha('V1725', '139.30'))
        self.assertEqual(caen_families.manual('V1724', 'DPP-PHA', '128.53'), 'UM5407')
        self.assertEqual(caen_families.manual('V1782', 'DPP-PHA', '128.78'), 'UM6769')
        self.assertEqual(caen_families.manual('V1720', 'DPP-PSD'), 'UM4855')
        self.assertEqual(caen_families.manual('V1730', 'DPP-PSD'), 'UM4380')


class Maps(unittest.TestCase):
    def regs(self, name, dpp, amc='', channels=4):
        return default_registers(dpp, channels, 1, name, amc)

    def test_x725_pha_has_advanced_coincidence_and_a_validation_mask_per_couple(self):
        regs = self.regs('V1725', 'DPP-PHA', channels=16)
        have = bases(regs)
        self.assertIn(0x10D8, have)
        masks = [r for r in regs.values() if r['name'] == 'Trigger Validation Mask']
        self.assertEqual(len(masks), 8)
        self.assertNotIn(0x107C, have)                  # x724 only
        self.assertNotIn(0x8020, have)

    def test_x724_current_and_legacy(self):
        current = bases(self.regs('V1724', 'DPP-PHA', '128.78'))
        for address in (0x8020, 0x107C, 0x1044, 0x10B8, 0x10C8, 0x10CC, 0x10D0, 0x10A0):
            self.assertIn(address, current, hex(address))
        for address in (0x1020, 0x1028, 0x1070, 0x10B4, 0x10E8):
            self.assertNotIn(address, current, hex(address))
        legacy = bases(self.regs('V1724', 'DPP-PHA', '128.53'))
        self.assertIn(0x1070, legacy)
        for address in (0x10A0, 0x10C4, 0x10D4, 0x1044, 0x10B8, 0x81C4):
            self.assertNotIn(address, legacy, hex(address))
        self.assertIn(0x10B4, bases(self.regs('DT5781', 'DPP-PHA', '128.78')))
        self.assertIn(0x10E8, bases(self.regs('V1782', 'DPP-PHA', '128.78')))
        # x724 energy is bit 17 of 0x8000; bit 19 must be 0.
        config = int(self.regs('V1724', 'DPP-PHA')['reg_8000']['value'], 16)
        self.assertEqual((config >> 17 & 1, config >> 19 & 1), (1, 0))

    def test_x720_board_wide_registers(self):
        have = bases(self.regs('V1720', 'DPP-PSD'))
        for address in (0x8020, 0x8034, 0x8038, 0x8074):
            self.assertIn(address, have, hex(address))
        for address in (0x1020, 0x1028, 0x103C, 0x1044, 0x1074, 0x1084, 0x10D4, 0x10D8):
            self.assertNotIn(address, have, hex(address))

    def test_defaults_follow_the_manuals(self):
        regs = self.regs('V1730', 'DPP-PSD')
        self.assertGreaterEqual(int(regs['reg_800C']['value'], 16), 2)
        self.assertEqual(int(regs['reg_810C']['value'], 16) >> 30, 3)
        self.assertEqual(int(regs['reg_10D8']['value'], 16), 2)

    def test_keys_are_hex_and_old_decimal_keys_are_read(self):
        regs = self.regs('V1730', 'DPP-PHA')
        self.assertIn('reg_1120', regs)                 # channel 1 Record Length
        old = {'reg_4384': {'address': '0x1120', 'value': '0x10'}, 'reg_8000': {'address': '0x8000', 'value': '0x1'}}
        self.assertEqual(sorted(register_maps.normalise_keys(old)), ['reg_1120', 'reg_8000'])

    def test_a_write_only_coarse_gain_keeps_its_value_on_a_reread(self):
        from app.utils import dgtz as dgtz_module
        board = dgtz_module.Digitizer.__new__(dgtz_module.Digitizer)
        board._link_num, board._board_id, board._link_type = 0, 1, 0
        board.logger = mock.Mock()
        info = {'ModelName': 'DT5781', 'Model': 0, 'Channels': 2, 'SerialNumber': 1,
                'ROC_FirmwareRel': '4.25', 'AMC_FirmwareRel': '128.78'}
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, 'b.json')
            with open(path, 'w') as f:
                json.dump({'registers': {'reg_11B4': {'address': '0x11B4', 'value': '0x5'}}}, f)
            with mock.patch.object(board, 'get_info', return_value=info), \
                    mock.patch.object(board, 'read_register', return_value=7):
                board.read_pha(path)
            with open(path) as f:
                saved = json.load(f)
        regs = saved['registers']
        self.assertEqual((regs['reg_10B4']['value'], regs['reg_11B4']['value']), ('0xA', '0x5'))
        self.assertTrue(regs['reg_11B4']['write_only'])
        self.assertIn('reg_8020', regs)
        self.assertNotIn('reg_1020', regs)
        self.assertEqual(saved['dgtzs']['Manual'], 'UM6769')


class LiveWrites(unittest.TestCase):
    def test_x720_hold_off_is_board_wide(self):
        self.assertTrue(is_online_safe(0x8074, 'DPP-PSD', 'V1720')[0])
        self.assertFalse(is_online_safe(0x1074, 'DPP-PSD', 'V1720')[0])
        self.assertIn('0x8074', safe_register_names('DPP-PSD', 'V1720'))

    def test_the_extras_option_waits_for_the_next_run(self):
        allowed, reason = is_online_safe(0x1184, 'DPP-PSD', 'V1730', value=0x200, previous=0x000)
        self.assertFalse(allowed)
        self.assertIn('next run', reason)
        self.assertTrue(is_online_safe(0x1184, 'DPP-PSD', 'V1730', value=0x001, previous=0x000)[0])
        self.assertTrue(is_online_safe(0x1084, 'DPP-PSD', 'V1730')[0])      # between runs

    def test_a_register_the_board_lacks_is_not_written(self):
        allowed, reason = is_online_safe(0x10C4, 'DPP-PHA', 'V1724', '128.53')     # legacy: no fine gain
        self.assertFalse(allowed)
        self.assertIn('does not exist', reason)
        self.assertTrue(is_online_safe(0x10D8, 'DPP-PHA', 'V1725')[0])
        self.assertNotIn('0x10D8', safe_register_names('DPP-PHA', 'V1724', '128.78'))


class Scanner(unittest.TestCase):
    def test_x720_dpp_ci_is_not_offered_as_psd(self):
        self.assertIsNone(dpp_from_firmware('130.5'))
        self.assertIn('DPP-CI', firmware_note('130.5'))
        self.assertEqual(dpp_from_firmware('131.3'), 'DPP-PSD')
        self.assertIsNone(firmware_note('131.3'))


if __name__ == '__main__':
    unittest.main()
