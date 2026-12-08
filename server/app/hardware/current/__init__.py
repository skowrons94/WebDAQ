"""
Where a current-module plug-in written before the readers moved to
app/readers/current imports them from (doc/hardware-plugins.md): the same
classes.
"""
from ...readers.current import registry  # noqa: F401
from ...readers.current.base import CurrentModule, SettingError, SettingField

__all__ = ['CurrentModule', 'SettingError', 'SettingField']
