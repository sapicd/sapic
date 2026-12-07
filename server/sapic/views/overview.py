# -*- coding: utf-8 -*-
"""Admin overview API: system metrics and client diagnostics."""

from __future__ import annotations

import sys
import time
from urllib.parse import urlparse

from flask import Blueprint, current_app, request
from peewee import fn

from ..libs.auth import admin_required
from ..libs.cache import get_cache
from ..libs.scheduler import external_leader
from ..libs.settings import get_setting, link_mode
from ..libs.stats import DAY, day_start, flush
from ..models import Album, ApiToken, DailyStat, Image, StorageBackend, User
from ..models.image import STATUS_ENABLED
from ..models.user import STATUS_NORMAL, STATUS_PENDING
from ..utils.web import get_client_ip, ok
from ..version import __version__

bp = Blueprint("overview", __name__)

#: Number of trailing days the upload/proxy trend covers.
TREND_DAYS = 30


def _count_users(status: int | None = None) -> int:
    expr = User.select()
    if status is not None:
        expr = expr.where(User.status == status)
    return expr.count()


def _count_images(status: str = STATUS_ENABLED) -> int:
    return Image.select().where(Image.status == status).count()


def _sum_sizes(model, status_filter=None):
    """Sum the ``size`` column, returning 0 when the table is empty."""
    expr = model.select(fn.SUM(model.size))
    if status_filter is not None:
        expr = expr.where(status_filter)
    result = expr.scalar()
    return int(result) if result else 0


def _trend_buckets(days: int):
    """Return ``(start_ts, [day_ts, ...])`` for the trailing ``days`` days."""
    end = day_start(int(time.time()))
    start = end - (days - 1) * DAY
    return start, [start + i * DAY for i in range(days)]


def _upload_trend(days: int):
    """Daily count/bytes of currently-live images, bucketed by ``created_at``.

    Aggregation happens in Python so we avoid dialect-specific ``strftime`` in
    the GROUP BY; the admin dashboard is low-traffic and this keeps the query
    portable across sqlite/mysql/postgres.
    """
    start, days_list = _trend_buckets(days)
    buckets = {day: [0, 0] for day in days_list}
    rows = (
        Image.select(Image.created_at, Image.size)
        .where(Image.status == STATUS_ENABLED, Image.created_at >= start)
    )
    for row in rows:
        bucket = buckets.get(day_start(row.created_at))
        if bucket is not None:
            bucket[0] += 1
            bucket[1] += int(row.size or 0)
    return [
        {"day": day, "count": buckets[day][0], "bytes": buckets[day][1]}
        for day in days_list
    ]


def _proxied_trend(days: int):
    """Daily bytes relayed through sapic's ``/raw``, flush-before-read."""
    flush()
    start, days_list = _trend_buckets(days)
    by_day = {
        row.day: int(row.proxied_bytes)
        for row in DailyStat.select().where(DailyStat.day >= start)
    }
    return [{"day": day, "bytes": by_day.get(day, 0)} for day in days_list]


@bp.get("/overview")
@admin_required
def get_overview():
    """Return a dashboard snapshot: system metrics + current client info."""
    db_url = current_app.config.get("DATABASE_URL", "")
    db_type = urlparse(db_url).scheme or "sqlite"

    return ok(
        {
            "client": {
                "ip": get_client_ip(),
                "ua": (request.headers.get("User-Agent") or "")[:200],
            },
            "site_status": {
                "upload_enabled": get_setting("upload_enabled", True),
                "allow_register": get_setting("allow_register", True),
                "link_mode": link_mode(),
                "plaza_enabled": get_setting("plaza_enabled", False),
            },
            "metrics": {
                "users": {
                    "total": _count_users(),
                    "active": _count_users(STATUS_NORMAL),
                    "pending": _count_users(STATUS_PENDING),
                    "admin": User.select().where(User.is_admin == True).count(),
                },
                "images": {
                    "total": _count_images(STATUS_ENABLED),
                    "total_size": _sum_sizes(Image, Image.status == STATUS_ENABLED),
                    "video": Image.select()
                    .where(Image.status == STATUS_ENABLED, Image.is_video == True)
                    .count(),
                },
                "albums": {"total": Album.select().count()},
                "backends": {
                    "total": StorageBackend.select().count(),
                    "enabled": StorageBackend.select()
                    .where(StorageBackend.enabled == True)
                    .count(),
                },
                "tokens": {"total": ApiToken.select().count()},
                "trend": {
                    "days": TREND_DAYS,
                    "uploads": _upload_trend(TREND_DAYS),
                    "proxied": _proxied_trend(TREND_DAYS),
                },
            },
            "system": {
                "version": __version__,
                "database": db_type,
                "cache": get_cache().backend,
                "python": sys.version.split()[0],
                "proxyfix": bool(current_app.config.get("PROXY_FIX")),
                "scheduler": _scheduler_status(),
                "timestamp": int(time.time()),
            },
        }
    )


def _scheduler_status() -> str:
    """Return a short label for the scheduler's current role."""
    if not current_app.config.get("SCHEDULER"):
        leader = external_leader()
        return "external" if leader else "disabled"
    #: The web worker's own role is already detailed in /api/v2/scheduler;
    #: here we just need a coarse overview flag.
    return "running"