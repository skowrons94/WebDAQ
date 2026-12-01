"""
Digitizer drivers as plug-ins. What a plug-in imports:

    from app.hardware.daq import EventDriver, SettingField, Capabilities

base.py says what a driver is; registry.py lists the ones there are;
listmode.py is the file an EventDriver writes; testing.py is the conformance
kit a driver's author runs against it.
"""

from .base import (Capabilities, DaqDriver, DataFormat, DriverError, EventDriver, RunContext,
                   SettingError, SettingField)
from . import listmode

__all__ = ['Capabilities', 'DaqDriver', 'DataFormat', 'DriverError', 'EventDriver', 'RunContext',
           'SettingError', 'SettingField', 'listmode']
