# -*- coding: utf-8 -*-
"""Daily counters and the admin overview trend the counters feed."""

import io
import time

import pytest

from sapic.libs import stats
from sapic.libs.stats import DAY, day_start
from sapic.models import DailyStat, User


@pytest.fixture(autouse=True)
def _reset_stats(app):
    """Isolate the process-wide counter between tests."""
    with app.app_context():
        stats.flush()
    yield
    with app.app_context():
        stats.flush()


def register_and_login(client, username="alice"):
    client.post(
        "/api/v2/auth/register",
        json={
            "username": username,
            "password": "secret123",
            "email": "%s@example.com" % username,
        },
    )
    response = client.post(
        "/api/v2/auth/login",
        json={"username": username, "password": "secret123"},
    )
    return response.get_json()["data"]["csrf"]


def promote_admin(app, username="alice"):
    with app.app_context():
        user = User.get(User.username == username)
        user.is_admin = True
        user.save(only=[User.is_admin])


def upload(client, csrf, name="raw.png"):
    response = client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"raw-bytes"), name)},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]["image"]["sha"]


def test_day_start_is_utc_midnight():
    assert day_start(0) == 0
    assert day_start(1) == 0
    assert day_start(DAY - 1) == 0
    assert day_start(DAY) == DAY
    assert day_start(DAY + 1) == DAY


def test_flush_is_noop_when_empty(app):
    with app.app_context():
        assert stats.flush() == 0


def test_bump_flush_writes_and_accumulates(app):
    stats.bump_proxied(100)
    stats.bump_proxied(50)
    with app.app_context():
        assert stats.flush() == 1
        row = DailyStat.get(DailyStat.day == day_start(int(time.time())))
        assert row.proxied_bytes == 150
        #: Buffered counters are cleared once flushed.
        assert stats.flush() == 0


def test_overview_returns_trend_buckets(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    response = client.get("/api/v2/overview", headers={"X-CSRF-Token": csrf})
    assert response.status_code == 200, response.get_json()

    trend = response.get_json()["data"]["metrics"]["trend"]
    assert trend["days"] == 30
    assert len(trend["uploads"]) == 30
    assert len(trend["proxied"]) == 30
    assert all("day" in u and "count" in u and "bytes" in u for u in trend["uploads"])
    assert all("day" in p and "bytes" in p for p in trend["proxied"])


def test_raw_request_records_proxied_bytes(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    #: 本地存储在 direct 模式下没有直链，公开图回落 /raw 由 sapic 转发。
    assert client.get("/raw/%s" % sha).status_code == 200

    day = day_start(int(time.time()))
    #: 埋点写的是进程内缓冲，先于落库即可见。
    assert stats._buffer.get(day, 0) >= 9  # "raw-bytes" is 9 bytes

    with app.app_context():
        stats.flush()
        row = DailyStat.get_or_none(DailyStat.day == day)
        assert row is not None
        assert row.proxied_bytes >= 9
