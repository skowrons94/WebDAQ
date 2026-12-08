"""
Where a current-module plug-in written before the readers moved to
app/readers/current imports them from (doc/hardware-plugins.md): the same
classes (and app.hardware.current.registry, the same module).
"""
import sys

from ...readers.current import registry  # noqa: F401
from ...readers.current.base import CurrentModule, SettingError, SettingField

sys.modules[f'{__name__}.registry'] = registry

__all__ = ['CurrentModule', 'SettingError', 'SettingField']
