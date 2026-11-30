"""
Printing on a console that is not UTF-8.

The messages use a few characters (a check mark, a dash, a box) that the
default Windows console encoding does not have, and Python then raises instead
of printing. `tolerant_output()` makes the standard streams replace what they
cannot show; called first thing by everything that is run from a terminal.
"""
import sys


def tolerant_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace')
        except (AttributeError, ValueError):
            pass          # replaced by a test or a pipe that cannot be reconfigured
