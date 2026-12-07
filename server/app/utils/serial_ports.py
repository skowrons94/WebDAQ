"""
One name per serial port, whatever it was given as.

The same adapter is /dev/ttyUSB0, /dev/serial/by-id/usb-FTDI_…-port0 and
/dev/serial/by-path/…; on Windows COM3, com3 and \\\\.\\COM3. Slow control and the
current monitors compare ports through `identity`, so one line is never
driven by both, nor by two devices of one of them.
"""

import os
import re

_COM = re.compile(r'^(?:\\\\\.\\)?(com\d+)$', re.IGNORECASE)


def identity(name) -> str:
    """The port a name refers to: symbolic links resolved, COM names upper-case.
    Simulated ports (sim:…) and anything else are returned as given."""
    text = str(name or '').strip()
    if not text:
        return ''
    com = _COM.match(text)
    if com:
        return com.group(1).upper()
    # Links are resolved on POSIX only: there /dev/serial/by-id/… points at
    # /dev/ttyUSB0. On Windows realpath would make "/dev/ttyUSB0" into
    # "C:\\dev\\ttyUSB0" and two names of one port would no longer agree.
    if text.startswith('/') and os.name == 'posix':
        try:
            return os.path.realpath(text)
        except (OSError, ValueError):
            return text
    return text
