"""
Times as they leave the server: always with their offset from UTC.

Two kinds of time are kept, for historical reasons:

* **Run times** (RunMetadata.start_time / end_time), the accounts' and the
  API tokens' dates, and the "time" of the histories under conf/ are the
  *server's local wall-clock time* without a zone — that is how they have
  always been written, and the files of a run (the current log's start time)
  are aligned against exactly that clock. They are left as they are: turning
  them into UTC from one day on would make old and new rows impossible to
  tell apart.
* The logbook, the audit trail, the backups and everything newer keep UTC.

What must never happen is that such a time is sent or exported *without
saying which clock it is*: a browser in another time zone reads a bare
"2026-10-22T09:45:00" as its own local time and shows the run an hour off.
So everything that goes out passes through here and carries its offset
("2026-10-22T09:45:00+02:00"), which every reader — a browser, pandas,
datetime.fromisoformat — understands, and which is still the same wall-clock
time to a reader that ignores the offset.
"""

from datetime import datetime, timezone
from typing import Optional


def local_aware(value: Optional[datetime]) -> Optional[datetime]:
    """A stored local wall-clock time with the server's offset at that date."""
    if value is None:
        return None
    if value.tzinfo is not None:
        return value
    try:
        # A naive datetime is taken as local time; the offset is the one in
        # force on that date (summer or winter time), not today's.
        return value.astimezone()
    except (OverflowError, OSError, ValueError):
        return value                 # outside what the platform can convert


def local_iso(value: Optional[datetime], timespec: str = 'auto') -> Optional[str]:
    """ISO 8601 with the UTC offset, for a time stored as server-local."""
    aware = local_aware(value)
    return aware.isoformat(timespec=timespec) if aware is not None else None


def utc_iso(value: Optional[datetime], timespec: str = 'seconds') -> Optional[str]:
    """ISO 8601 ending in +00:00, for a time stored as naive UTC."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(timespec=timespec)


def now_iso(timespec: str = 'seconds') -> str:
    """Now, as local time with its offset."""
    return datetime.now().astimezone().isoformat(timespec=timespec)


def local_stamp(value: Optional[datetime]) -> str:
    """'2026-10-22 09:45:00 +0200' for a text a person reads; '-' for none."""
    aware = local_aware(value)
    if aware is None:
        return '-'
    return aware.strftime('%Y-%m-%d %H:%M:%S %z').strip()
