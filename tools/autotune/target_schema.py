"""Translate the engines' logical channel-1 registers to a selected x724 channel."""
import json
import re
from pathlib import Path


def validate_target(board, channel):
    board = str(board)
    if not re.fullmatch(r'[A-Za-z0-9_-]{1,32}', board):
        raise ValueError('Invalid board ID')
    if isinstance(channel, bool) or not isinstance(channel, int) or not 0 <= channel < 8:
        raise ValueError('x724 channel must be between 0 and 7')
    return board, channel


def physical_key(key, channel):
    match = re.fullmatch(r'reg_([0-9a-fA-F]{4})', key)
    if match and 0x1100 <= int(match[1], 16) < 0x1200:
        return f'reg_{0x1000 + channel * 0x100 + (int(match[1], 16) & 255):04X}'
    return key


def canonical_registers(registers, channel):
    result = {}
    for key, value in registers.items():
        match = re.fullmatch(r'reg_([0-9a-fA-F]{4})', key)
        if match:
            address = int(match[1], 16)
            if 0x1000 <= address < 0x1800:
                if (address - 0x1000) // 0x100 != channel:
                    continue
                key = f'reg_{0x1100 + (address & 255):04X}'
        result[key] = dict(value) if isinstance(value, dict) else value
    return result


def target_info(board, channel):
    board, channel = validate_target(board, channel)
    return dict(board=board, channel=channel, register_addressing='logical channel 1 mapped to physical target', register_map={f'reg_{0x1100+offset:04X}':physical_key(f'reg_{0x1100+offset:04X}',channel) for offset in [0x34,0x38,0x54,0x58,0x5C,0x60,0x64,0x68,0x6C,0x74,0x78,0x7C,0x80,0x98,0xA0,0xB8,0xC4]})


def saved_target(root, board, channel):
    root = Path(root)
    try:
        targets = json.loads((root / 'peak-targets.json').read_text())
        if f'{board}/{channel}' in targets:
            return targets[f'{board}/{channel}']
    except (OSError, ValueError):
        pass
    if str(board) == '0' and channel == 1:
        try: return json.loads((root / 'peak-target.json').read_text())
        except (OSError, ValueError): pass
    return None
