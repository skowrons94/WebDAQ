"""
Current modules as plug-ins. What a plug-in imports:

    from app.hardware.current import CurrentModule, SettingField

base.py says what a current module is; registry.py lists the ones there are.
"""

from .base import CurrentModule, SettingError, SettingField

__all__ = ['CurrentModule', 'SettingError', 'SettingField']
