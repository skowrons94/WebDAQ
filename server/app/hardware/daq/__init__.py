"""
Where a digitizer plug-in written before the drivers moved to app/boards/drivers
imports them from (doc/hardware-plugins.md): the same classes.
"""
from ...boards.drivers import *  # noqa: F401,F403
from ...boards.drivers import __all__, listmode  # noqa: F401
