"""
A setting described well enough for a page to draw it and for the server to
check what comes back: what a current module, a digitizer driver and a board
offer to change (app/readers/current, app/boards/drivers).
"""

import logging
import math
from dataclasses import dataclass
from typing import Any, Dict, Optional, Sequence, Tuple

logger = logging.getLogger(__name__)

MAX_TEXT = 200
FIELD_TYPES = ('number', 'text', 'choice', 'boolean')


class SettingError(ValueError):
    """A setting was refused; the message is for the person at the screen."""


@dataclass(frozen=True)
class SettingField:
    """
    One setting of a module, described well enough for the Settings page to
    draw it and for the server to check what comes back.

        key      what the module calls it (self.settings[key])
        label    what people call it
        type     number | text | choice | boolean
        default  the value before anyone sets one
        unit     for a number (V, s, ...), shown next to the label
        help     one sentence under the field
        choices  for a choice
        minimum, maximum   for a number
        group    a heading the field is drawn under, for a long list (the
                 settings of a digitizer); fields without one come first
    """
    key: str
    label: str
    type: str = 'text'
    default: Any = None
    unit: str = ''
    help: str = ''
    choices: Tuple[str, ...] = ()
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    group: str = ''

    def __post_init__(self):
        # A wrong definition is the author's mistake: said at once, when the
        # plug-in is loaded, rather than when somebody opens the page.
        if not isinstance(self.key, str) or not self.key.isidentifier():
            raise ValueError(f'a setting key must be a plain name, not {self.key!r}')
        if not isinstance(self.label, str) or not self.label.strip():
            raise ValueError(f'setting {self.key!r} needs a label')
        if self.type not in FIELD_TYPES:
            raise ValueError(f'setting {self.key!r}: type must be one of {", ".join(FIELD_TYPES)}')
        object.__setattr__(self, 'choices', tuple(str(c) for c in (self.choices or ())))
        if self.type == 'choice' and not self.choices:
            raise ValueError(f'setting {self.key!r} is a choice with nothing to choose from')
        if self.default is None:
            object.__setattr__(self, 'default', {
                'number': 0.0, 'text': '', 'boolean': False,
                'choice': self.choices[0] if self.choices else '',
            }[self.type])
        try:
            object.__setattr__(self, 'default', self.clean(self.default))
        except SettingError as e:
            raise ValueError(f'the default of setting {self.key!r} is not a value it accepts: {e}')

    def clean(self, value: Any) -> Any:
        """The value as the module will see it, or SettingError saying why not."""
        if self.type == 'boolean':
            if isinstance(value, bool):
                return value
            raise SettingError(f'{self.label} is either on or off.')
        if self.type == 'number':
            if isinstance(value, bool):
                raise SettingError(f'{self.label} must be a number.')
            if isinstance(value, str):
                try:
                    value = float(value.strip().replace(',', '.'))
                except ValueError:
                    raise SettingError(f'{self.label} must be a number.')
            if not isinstance(value, (int, float)) or not math.isfinite(value):
                raise SettingError(f'{self.label} must be a number.')
            unit = f' {self.unit}' if self.unit else ''
            if self.minimum is not None and value < self.minimum:
                raise SettingError(f'{self.label} cannot be below {self.minimum:g}{unit}.')
            if self.maximum is not None and value > self.maximum:
                raise SettingError(f'{self.label} cannot be above {self.maximum:g}{unit}.')
            return value
        if self.type == 'choice':
            # Compared as text: a page sends "2" for the channel a file holds as 2.
            if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value) in self.choices:
                return str(value)
            raise SettingError(f'{self.label} must be one of: {", ".join(self.choices)}.')
        if not isinstance(value, str):
            raise SettingError(f'{self.label} must be text.')
        value = value.strip()
        if len(value) > MAX_TEXT:
            raise SettingError(f'{self.label} is longer than {MAX_TEXT} characters.')
        return value

    def to_dict(self) -> Dict[str, Any]:
        described = {'key': self.key, 'label': self.label, 'type': self.type,
                     'default': self.default, 'unit': self.unit, 'help': self.help}
        if self.type == 'choice':
            described['choices'] = list(self.choices)
        if self.minimum is not None:
            described['minimum'] = self.minimum
        if self.maximum is not None:
            described['maximum'] = self.maximum
        if self.group:
            described['group'] = self.group
        return described


def default_settings(schema: Sequence[SettingField]) -> Dict[str, Any]:
    return {field.key: field.default for field in schema}


def stored_settings(schema: Sequence[SettingField], stored: Any) -> Dict[str, Any]:
    """
    A module's settings as read back from a file: the defaults, with every
    stored value that is still acceptable on top.

    A file is edited by hand, or was written for an older version of the
    plug-in. A value that no longer fits is dropped for its default rather than
    stopping the module from loading; a key the module no longer has is ignored.
    """
    values = default_settings(schema)
    if isinstance(stored, dict):
        for field in schema:
            if field.key in stored:
                try:
                    values[field.key] = field.clean(stored[field.key])
                except SettingError as e:
                    logger.warning(f'Stored setting {field.key!r} ignored: {e}')
    return values


def changed_settings(schema: Sequence[SettingField], current: Dict[str, Any], changes: Any) -> Dict[str, Any]:
    """
    The settings after `changes` (what a page sent) are applied to `current`.

    All or nothing: one refused value refuses the request, so a module is never
    left half reconfigured. A key the module does not have is refused too — it
    is a typing mistake or a page written for another module, and accepting it
    silently would look like a setting that does nothing.
    """
    if not isinstance(changes, dict):
        raise SettingError('The settings must be given as names and values.')
    fields = {field.key: field for field in schema}
    unknown = sorted(str(key) for key in changes if key not in fields)
    if unknown:
        raise SettingError(f'This module has no setting called {", ".join(unknown[:5])}.')
    values = dict(current)
    for key, value in changes.items():
        values[key] = fields[key].clean(value)
    return values
