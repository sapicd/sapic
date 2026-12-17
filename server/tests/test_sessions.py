# -*- coding: utf-8 -*-
"""Cookie session listing and revocation."""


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


def _items(client):
    return client.get("/api/v2/auth/sessions").get_json()["data"]["items"]


def _authenticated(client):
    return client.get("/api/v2/auth/session").get_json()["data"]["authenticated"]


def test_session_list_and_revoke_others(app, client):
    csrf = register_and_login(client)
    other = app.test_client()
    other.post(
        "/api/v2/auth/login",
        json={"username": "alice", "password": "secret123"},
    )

    items = _items(client)
    assert len(items) == 2
    assert sum(1 for row in items if row["current"]) == 1
    assert all(row["user_agent"] for row in items)

    response = client.delete(
        "/api/v2/auth/sessions/others", headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["revoked"] == 1

    assert not _authenticated(other)
    assert _authenticated(client)
    assert len(_items(client)) == 1


def test_revoke_single_session(app, client):
    csrf = register_and_login(client)
    other = app.test_client()
    other.post(
        "/api/v2/auth/login",
        json={"username": "alice", "password": "secret123"},
    )

    target = next(row for row in _items(client) if not row["current"])
    response = client.delete(
        "/api/v2/auth/sessions/%s" % target["id"],
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.get_json()
    assert not _authenticated(other)
    assert _authenticated(client)

    again = client.delete(
        "/api/v2/auth/sessions/%s" % target["id"],
        headers={"X-CSRF-Token": csrf},
    )
    assert again.status_code == 404


def test_session_list_includes_parsed_device(app, client):
    ua = (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    client.post(
        "/api/v2/auth/register",
        json={
            "username": "alice",
            "password": "secret123",
            "email": "alice@example.com",
        },
    )
    response = client.post(
        "/api/v2/auth/login",
        json={"username": "alice", "password": "secret123"},
        headers={"User-Agent": ua},
    )
    assert response.status_code == 200, response.get_json()

    device = _items(client)[0]["device"]
    assert device == {
        "type": "desktop",
        "os": "Windows",
        "os_version": "10/11",
        "browser": "Chrome",
        "browser_version": "131",
        "model": "",
    }


def test_logout_removes_session_row(app, client):
    register_and_login(client)
    assert len(_items(client)) == 1
    csrf = client.get("/api/v2/auth/session").get_json()["data"]["csrf"]
    assert client.post(
        "/api/v2/auth/logout", headers={"X-CSRF-Token": csrf}
    ).status_code == 200
    assert not _authenticated(client)
