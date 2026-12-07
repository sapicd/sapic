# -*- coding: utf-8 -*-
"""Per-day counters for the admin dashboard.

``day`` is the Unix timestamp of that day's 00:00 UTC; ``proxied_bytes`` is the
number of body bytes sapic itself relayed to clients via ``/raw`` (local files
streamed from disk and remote objects proxied). It deliberately excludes 302
redirects and the ``direct`` link mode, where bytes leave the storage/CDN
without passing through sapic, so the number is always an undercount of the
site's real bandwidth.
"""

from __future__ import annotations

from peewee import BigIntegerField, IntegerField

from .base import BaseModel


class DailyStat(BaseModel):
    day = IntegerField(primary_key=True)
    proxied_bytes = BigIntegerField(default=0)

    class Meta:
        table_name = "daily_stats"
