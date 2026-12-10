"""
One convention for timestamps: write timezone-aware UTC, read naive as UTC.

PostgreSQL `timestamptz` columns round-trip aware values. SQLite drops the
zone and hands back the UTC wall-clock time, which is also what its
`CURRENT_TIMESTAMP` server defaults produce. Writing naive local time - as the
worker used to - is only correct while the host happens to run in UTC.
"""

from datetime import datetime, timezone
from typing import Optional


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(moment: Optional[datetime]) -> Optional[datetime]:
    if moment is None:
        return None
    if moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc)


def seconds_since(moment: Optional[datetime], now: Optional[datetime] = None) -> Optional[float]:
    """Age of a stored timestamp in seconds, never negative; None if unset."""
    if moment is None:
        return None
    now = now or utcnow()
    return max(0.0, (as_utc(now) - as_utc(moment)).total_seconds())
