"""
Where a digitizer plug-in written before the drivers moved to app/boards/drivers
imports them from (doc/hardware-plugins.md): the same classes and modules
(app.hardware.daq.base, .listmode; the conformance kit in testing.py).
"""
import sys

from ...boards.drivers import *  # noqa: F401,F403
from ...boards.drivers import __all__, base, listmode  # noqa: F401

# The same module objects: runs taken before name their reader
# app.hardware.daq.listmode.read_list_mode.
sys.modules[f'{__name__}.base'] = base
sys.modules[f'{__name__}.listmode'] = listmode
