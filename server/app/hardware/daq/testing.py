"""The conformance kit (app/boards/drivers/testing.py) at its old path, also as
`python -m app.hardware.daq.testing`."""
import sys

from ...boards.drivers.testing import *  # noqa: F401,F403
from ...boards.drivers.testing import _main, conformance_case, run  # noqa: F401

if __name__ == '__main__':
    sys.exit(_main(sys.argv[1:]))
