"""
A slow-control scheme: a drawing of the setup (pipes, valves, pumps, gauges,
values, text, an optional background picture) whose items show the live
readings of the devices, named as in the setup:

    {"size": [1200, 700], "background": "data:image/png;base64,…",
     "items": [{"type": "pipe", "points": [[100, 400], [600, 400]]},
               {"type": "valve", "at": [300, 400], "device": "cDAQ", "reading": "bypass_valve",
                "label": "Bypass", "rotate": 90},
               {"type": "gauge", "at": [600, 340], "device": "Maxi Gauge", "reading": "p1"},
               {"type": "text", "at": [80, 60], "text": "Target"}]}

Kept in the experiment's slow-control file with the devices, loaded and
saved with them (setups.py). It only shows: a click opens the commands the
device card has, with their confirmations and interlocks; nothing is sent
from here. An item naming a device or reading that is not there shows as
missing.
"""

import re
from typing import Any, Dict, List

MAX_ITEMS = 400
MAX_POINTS = 64
MAX_SIDE = 5000
MAX_BACKGROUND = 3 * 1024 * 1024          # characters of the data URI
LIVE = ('valve', 'pump', 'relay', 'gauge', 'value')
TYPES = LIVE + ('pipe', 'text', 'box')
_BACKGROUND = re.compile(r'^data:image/(png|jpeg|webp);base64,[A-Za-z0-9+/=\s]+$')


def _num(raw: Any, what: str, low: float, high: float) -> float:
    if isinstance(raw, bool) or not isinstance(raw, (int, float)) or raw != raw or not low <= raw <= high:
        raise ValueError(f'{what} is a number from {low:g} to {high:g}.')
    return float(raw)


def _point(raw: Any, what: str, size: List[float]) -> List[float]:
    if not isinstance(raw, list) or len(raw) != 2:
        raise ValueError(f'{what} is [x, y].')
    return [_num(raw[0], f'{what} x', 0, size[0]), _num(raw[1], f'{what} y', 0, size[1])]


def _text(raw: Any, what: str, limit: int, required: bool = False) -> str:
    if raw is None and not required:
        return ''
    if not isinstance(raw, str):
        raise ValueError(f'{what} is text.')
    text = ' '.join(raw.split())[:limit]
    if required and not text:
        raise ValueError(f'{what} is empty.')
    return text


def check(raw: Any) -> Dict[str, Any]:
    """The scheme, checked and cleaned; ValueError says what is wrong."""
    if not isinstance(raw, dict):
        raise ValueError('The scheme is an object: size, items, background.')
    unknown = set(raw) - {'size', 'items', 'background'}
    if unknown:
        raise ValueError(f'The scheme has no "{sorted(unknown)[0]}".')
    size = raw.get('size')
    if not isinstance(size, list) or len(size) != 2:
        raise ValueError('The scheme\'s size is [width, height].')
    size = [_num(size[0], 'width', 100, MAX_SIDE), _num(size[1], 'height', 100, MAX_SIDE)]
    out: Dict[str, Any] = {'size': size, 'items': []}
    background = raw.get('background')
    if background is not None:
        if not isinstance(background, str) or len(background) > MAX_BACKGROUND or not _BACKGROUND.match(background):
            raise ValueError('The background is a PNG, JPEG or WebP image as a data URI '
                             f'(data:image/png;base64,…), at most {MAX_BACKGROUND // (1024 * 1024)} MB.')
        out['background'] = background
    items = raw.get('items')
    if not isinstance(items, list) or len(items) > MAX_ITEMS:
        raise ValueError(f'The scheme\'s items are a list of at most {MAX_ITEMS}.')
    for n, item in enumerate(items, 1):
        what = f'Item {n}'
        if not isinstance(item, dict) or item.get('type') not in TYPES:
            raise ValueError(f'{what}: type is one of {", ".join(TYPES)}.')
        kind = item['type']
        allowed = {'type', 'label'} | (
            {'points', 'width'} if kind == 'pipe' else
            {'at', 'text', 'size'} if kind == 'text' else
            {'at', 'size'} if kind == 'box' else
            {'at', 'device', 'reading', 'rotate'})
        extra = set(item) - allowed
        if extra:
            raise ValueError(f'{what} ({kind}) has no "{sorted(extra)[0]}".')
        clean: Dict[str, Any] = {'type': kind}
        if item.get('label') is not None:
            clean['label'] = _text(item.get('label'), f'{what} label', 60)
        if kind == 'pipe':
            points = item.get('points')
            if not isinstance(points, list) or not 2 <= len(points) <= MAX_POINTS:
                raise ValueError(f'{what}: a pipe has 2 to {MAX_POINTS} points.')
            clean['points'] = [_point(p, f'{what} point', size) for p in points]
            if item.get('width') is not None:
                clean['width'] = _num(item['width'], f'{what} width', 1, 40)
        else:
            clean['at'] = _point(item.get('at'), f'{what} at', size)
        if kind == 'text':
            clean['text'] = _text(item.get('text'), f'{what} text', 120, required=True)
            if item.get('size') is not None:
                clean['size'] = _num(item['size'], f'{what} size', 6, 72)
        if kind == 'box':
            box = item.get('size')
            if not isinstance(box, list) or len(box) != 2:
                raise ValueError(f'{what}: a box\'s size is [width, height].')
            clean['size'] = [_num(box[0], f'{what} width', 4, size[0]), _num(box[1], f'{what} height', 4, size[1])]
        if kind in LIVE:
            clean['device'] = _text(item.get('device'), f'{what} device', 60, required=True)
            clean['reading'] = _text(item.get('reading'), f'{what} reading', 40, required=True)
            if item.get('rotate') is not None:
                if item['rotate'] not in (0, 90, 180, 270) or isinstance(item['rotate'], bool):
                    raise ValueError(f'{what}: rotate is 0, 90, 180 or 270.')
                clean['rotate'] = int(item['rotate'])
        out['items'].append(clean)
    return out
