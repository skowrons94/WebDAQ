"""
What a request sent, checked before anything is changed.

A route reads its body through these helpers. Each names the field it
refuses and why, raising `InputError`; the app answers that with 400 and
{"message", "error", "field"} (app/__init__.py). A route checks its whole
body first and only then changes anything, so a refusal never leaves half
a change behind.

    data = inputs.body()
    url = inputs.text(data, 'url', max_len=500)
    port = inputs.integer(data, 'port', lo=1, hi=65535)

A field that is absent gives `default` (None unless said otherwise); one
that is present must be right. `required=True` refuses an absent field.
"""

import math
import re
from typing import Any, Dict, Iterable, Optional

from flask import request

# The largest run, board or entry number a path or a query may carry: what
# the run database (SQLite INTEGER) and the numbers in file names can hold.
MAX_INDEX = 2 ** 31 - 1

_MISSING = object()


class InputError(ValueError):
    """A request field that cannot be taken, with the field's name."""

    def __init__(self, message: str, field: Optional[str] = None, status: int = 400):
        super().__init__(message)
        self.message = message
        self.field = field
        self.status = status

    def response(self):
        from flask import jsonify
        body = {'message': self.message, 'error': self.message}
        if self.field:
            body['field'] = self.field
        return jsonify(body), self.status


def body(required: bool = True) -> Dict[str, Any]:
    """The request's JSON object. Not an object (null, a list, a number) is refused."""
    data = request.get_json(silent=True)
    if data is None and not required and not request.get_data():
        return {}
    if not isinstance(data, dict):
        raise InputError('The request body is a JSON object.')
    return data


def _get(data: Dict[str, Any], key: str, required: bool):
    if not isinstance(data, dict):
        raise InputError('The request body is a JSON object.')
    value = data.get(key, _MISSING)
    if value is _MISSING or value is None:
        if required:
            raise InputError(f'{key} is required.', key)
        return _MISSING
    return value


def text(data: Dict[str, Any], key: str, *, required: bool = False, default: Any = None,
         max_len: int = 200, allow_empty: bool = True, pattern: Optional[str] = None,
         strip: bool = True, what: Optional[str] = None) -> Any:
    """A string of at most `max_len` characters (no NUL)."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    name = what or key
    if not isinstance(value, str):
        raise InputError(f'{name} is text.', key)
    if '\x00' in value:
        raise InputError(f'{name} cannot hold a NUL character.', key)
    if strip:
        value = value.strip()
    if len(value) > max_len:
        raise InputError(f'{name} is at most {max_len} characters.', key)
    if not value and not allow_empty:
        raise InputError(f'{name} cannot be empty.', key)
    if pattern and value and not re.fullmatch(pattern, value):
        raise InputError(f'{name} has characters that cannot be used here.', key)
    return value


def integer(data: Dict[str, Any], key: str, *, lo: int, hi: int, required: bool = False,
            default: Any = None, what: Optional[str] = None, allow_text: bool = False) -> Any:
    """A whole number in [lo, hi]. Not a bool, not 1.5. `allow_text` takes "7" too."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    name = what or key
    if isinstance(value, bool):
        raise InputError(f'{name} is a whole number from {lo} to {hi}.', key)
    if isinstance(value, str) and allow_text and re.fullmatch(r'\s*-?\d{1,19}\s*', value):
        value = int(value)
    if isinstance(value, float) and value.is_integer() and math.isfinite(value):
        value = int(value)
    if not isinstance(value, int) or not lo <= value <= hi:
        raise InputError(f'{name} is a whole number from {lo} to {hi}.', key)
    return value


def number(data: Dict[str, Any], key: str, *, lo: Optional[float] = None, hi: Optional[float] = None,
           required: bool = False, default: Any = None, what: Optional[str] = None) -> Any:
    """A finite number, within [lo, hi] when given. Not a bool, not a string."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    name = what or key
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise InputError(f'{name} is a number.', key)
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        span = f'from {lo:g} to {hi:g}' if lo is not None and hi is not None else (
            f'at least {lo:g}' if lo is not None else f'at most {hi:g}')
        raise InputError(f'{name} is {span}.', key)
    return value


def boolean(data: Dict[str, Any], key: str, *, required: bool = False, default: Any = None,
            what: Optional[str] = None) -> Any:
    """true or false, nothing else ("false" is not false)."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    if not isinstance(value, bool):
        raise InputError(f'{what or key} is true or false.', key)
    return value


def choice(data: Dict[str, Any], key: str, options: Iterable[Any], *, required: bool = False,
           default: Any = None, what: Optional[str] = None) -> Any:
    """One of `options`."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    options = list(options)
    if isinstance(value, bool) or value not in options:
        shown = ', '.join(str(o) for o in options)
        raise InputError(f'{what or key} is one of: {shown}.', key)
    return value


def mapping(data: Dict[str, Any], key: str, *, required: bool = False, default: Any = None,
            max_items: int = 100, value_max_len: int = 500, what: Optional[str] = None) -> Any:
    """An object of text keys to text values (attributes, headers)."""
    value = _get(data, key, required)
    if value is _MISSING:
        return default
    name = what or key
    if not isinstance(value, dict):
        raise InputError(f'{name} is an object of names to texts.', key)
    if len(value) > max_items:
        raise InputError(f'{name} holds at most {max_items} entries.', key)
    for k, v in value.items():
        if not isinstance(k, str) or len(k) > 100 or '\x00' in k:
            raise InputError(f'{name} has a name that cannot be used.', key)
        if v is None:
            continue
        if not isinstance(v, (str, int, float)) or isinstance(v, bool) or len(str(v)) > value_max_len:
            raise InputError(f'{name}: "{k[:40]}" is a text of at most {value_max_len} characters.', key)
    return value


def index(text_value, what: str = 'The number', lo: int = 0, hi: int = MAX_INDEX) -> int:
    """A whole number from a query argument or path part, in [lo, hi]."""
    s = str(text_value if text_value is not None else '').strip()
    if not re.fullmatch(r'-?\d{1,19}', s) or not lo <= int(s) <= hi:
        raise InputError(f'{what} is a whole number from {lo} to {hi}.')
    return int(s)


def no_unknown(data: Dict[str, Any], allowed: Iterable[str]) -> None:
    """Refuse fields the route does not know (a typo would otherwise be ignored)."""
    unknown = sorted(set(data) - set(allowed))
    if unknown:
        raise InputError(f'Unknown field: {unknown[0][:60]}.', unknown[0][:60])
