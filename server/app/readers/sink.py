"""
Where readings go besides the pages: the columns of stats.csv.

A current monitor or a slow-control reading marked for stats.csv is a stats
path of the run's stats.csv (services/stats_manager.py). Both kinds keep that
list in step through here.
"""

import logging
from typing import Any, Dict, List

logger = logging.getLogger(__name__)


def stats():
    """The server's stats.csv manager."""
    from ..services import stats_manager
    return stats_manager.instance()


def sync_stats(before: List[Dict[str, Any]], after: List[Dict[str, Any]]) -> None:
    """Make the stats paths follow what is marked for stats.csv: `before` and
    `after` are lists of {'metric', 'alias', 'unit'}, in column order."""
    old = {m['metric'] for m in before}
    new = {m['metric']: m for m in after}
    if old == set(new):
        return
    try:
        manager = stats()
    except Exception as e:
        logger.warning(f'stats.csv not updated: {e}')
        return
    for path in sorted(old - set(new)):
        manager.remove_path(path)
    for m in after:
        if m['metric'] not in old:
            manager.add_path(m['metric'], alias=m['alias'], unit=m['unit'])
