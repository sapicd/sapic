# -*- coding: utf-8 -*-
"""In-process, per-day byte counters flushed to ``daily_stats`` on read.

``/raw`` is hot path: every image load would otherwise cost a database write.
Counters therefore accumulate in memory and are flushed lazily — the admin
dashboard calls :func:`flush` before aggregating, so numbers are at most one
view away from the database. A worker restart drops its unflushed counters,
which is acceptable for a trend dashboard, not a billing ledger.

``day`` is always the UTC midnight timestamp; see :func:`day_start`.
"""

from __future__ import annotations

import time
from threading import Lock

from peewee import IntegrityError

from ..basis.db import db
from ..models import DailyStat

#: Seconds in one day; the day bucket is ``ts // DAY * DAY`` (UTC midnight).
DAY = 86400

_lock = Lock()
#: Unflushed proxied bytes, keyed by UTC-midnight timestamp.
_buffer: dict[int, int] = {}


def day_start(ts: int) -> int:
    """The UTC midnight timestamp of the day containing ``ts``."""
    return int(ts) // DAY * DAY


def bump_proxied(n: int) -> None:
    """Accumulate ``n`` relayed body bytes for the current day."""
    if not n or n <= 0:
        return
    day = day_start(int(time.time()))
    with _lock:
        _buffer[day] = _buffer.get(day, 0) + int(n)


def _apply(day: int, delta: int) -> None:
    """Atomically add ``delta`` to one day's counter, creating the row lazily."""
    with db.atomic():
        if DailyStat.get_or_none(DailyStat.day == day) is None:
            try:
                DailyStat.create(day=day, proxied_bytes=delta)
                return
            except IntegrityError:
                #: Another worker created the row first; fall through to update.
                pass
        DailyStat.update(proxied_bytes=DailyStat.proxied_bytes + delta).where(
            DailyStat.day == day
        ).execute()


def flush() -> int:
    """Write buffered counters to the database and clear them.

    Returns the number of day buckets written (0 when nothing was buffered).
    The atomic ``SET col = col + delta`` update keeps concurrent workers from
    losing counts even though every process flushes its own buffer.
    """
    with _lock:
        if not _buffer:
            return 0
        pending = dict(_buffer)
        _buffer.clear()
    for day, delta in pending.items():
        _apply(day, delta)
    return len(pending)
