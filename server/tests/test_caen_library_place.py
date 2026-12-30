"""
On Windows the CAEN library is taken from beside the caendaq module first: an
update of WebDAQ keeps that folder, and the server and the module then use one
copy (2026-12-20: an update from 7.0 to 7.1 left the 400 kV PC without it).
"""

import importlib.machinery
import os
import tempfile
import unittest
from unittest import mock

from app.utils import dgtz


class CaenLibraryPlaceTests(unittest.TestCase):
    def candidates(self, with_library):
        folder = tempfile.mkdtemp()
        if with_library:
            open(os.path.join(folder, 'CAENDigitizer.dll'), 'w').close()
        spec = importlib.machinery.ModuleSpec('caendaq', None, origin=os.path.join(folder, 'caendaq.pyd'))
        with mock.patch('importlib.util.find_spec', return_value=spec), \
                mock.patch('sys.platform', 'win32'), mock.patch('ctypes.util.find_library', return_value=None), \
                mock.patch.dict(os.environ, {dgtz.LIBRARY_ENV: ''}):
            return folder, dgtz._library_candidates()

    def test_beside_the_module_first(self):
        folder, names = self.candidates(True)
        self.assertEqual(names[0], os.path.join(folder, 'CAENDigitizer.dll'))
        self.assertIn('CAENDigitizer.dll', names)

    def test_not_there(self):
        _, names = self.candidates(False)
        self.assertEqual(names[0], 'CAENDigitizer.dll')

    def test_no_module(self):
        with mock.patch('importlib.util.find_spec', return_value=None):
            self.assertEqual(dgtz._beside_caendaq(), [])


if __name__ == '__main__':
    unittest.main()
