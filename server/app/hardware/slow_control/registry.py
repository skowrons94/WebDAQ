"""The slow-control drivers this server knows, by key."""

from typing import Dict, List, Optional, Type

from .base import Driver
from .edwards import NEXT, NXDS
from .leybold_cryo import CoolDrive
from .pfeiffer_gauge import TPG256, TPG36x
from .pfeiffer_turbo import HiPace

# Probe order matters on a port of unknown kind: the TPG 36x answers AYT,
# which tells it from the MaxiGauge.
DRIVERS: Dict[str, Type[Driver]] = {d.key: d for d in (TPG36x, TPG256, NXDS, NEXT, HiPace, CoolDrive)}


def get(key: str) -> Optional[Type[Driver]]:
    return DRIVERS.get(key)


def describe() -> List[dict]:
    return [d.describe() for d in DRIVERS.values()]
