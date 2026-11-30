"""
Read-side access to the experiment's time series, shared by everything that
plots history.

The series are kept in WebDAQ's built-in store or on a Graphite server,
whichever ``conf/stats.json`` says (Settings → Monitoring; see
``services/metrics.py``, which decides and holds both back-ends). This module
keeps its name from when there was only Graphite; what it hands out is the
experiment's back-end, and the callers do not need to know which it is.

With Graphite there are two ports that are easy to confuse:

  * ``carbon_port`` (2003) is the plaintext ingest that the DAQ rates and the
    picoammeter samples are PUSHED to. Nothing can be read back from it.
  * ``graphite_port`` is the *render API* (HTTP) that the Stats page READS from.

History queries are reads, so they use the second one. Taking it from the same
file as everything else means an operator sets the server once and every page
follows, rather than a plot silently querying port 2003 and reporting "no data".

The client is rebuilt whenever that file changes, so editing the settings in
the UI takes effect without restarting the server.
"""

import logging
from typing import List, Optional

from . import metrics

logger = logging.getLogger(__name__)


def get_client():
    """The experiment's back-end: the built-in store, or a render-API client
    for the Graphite server, rebuilt when conf/stats.json changes."""
    return metrics.get_backend()


def fetch_series(target: str,
                 from_time: str,
                 until_time: str = 'now',
                 max_points: Optional[int] = None,
                 scale: float = 1.0) -> List[List[float]]:
    """
    ``[[epoch_seconds, value], ...]`` for a metric.

    ``max_points`` is handed to Graphite as ``maxDataPoints``, so the
    consolidation happens on the Graphite side: asking for three days of a
    one-second metric costs the same as asking for three minutes of it.

    Returns an empty list rather than raising when Graphite cannot answer — the
    callers all have another source to fall back to, and a plot that briefly
    stops extending is better than one that errors.
    """
    if not target:
        return []

    try:
        points = get_client().get_data(
            target, from_time, until_time, max_data_points=max_points)
    except Exception as e:
        logger.warning(f"Metric query for '{target}' failed: {e}")
        return []

    series: List[List[float]] = []
    for moment, value in points:
        if value is None:
            continue
        try:
            series.append([moment.timestamp(), float(value) * scale])
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
    return series


def is_configured() -> bool:
    """Whether there is anything to read history from at all: the built-in
    store always is, a Graphite server when one is named."""
    config = metrics.read_config()
    return metrics.backend_kind(config) == metrics.BUILTIN or bool(config.get("graphite_host"))
