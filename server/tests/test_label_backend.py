# -*- coding: utf-8 -*-
"""Tag-routed storage: tagged accounts write only to their assigned backend."""

import io

import pytest

from sapic.libs.settings import set_setting
from sapic.libs.storage import flush_replicas, list_backends
from sapic.models import Image, ImageBackend, StorageBackend, User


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


@pytest.fixture()
def admin(app, client):
    csrf = register_and_login(client)
    with app.app_context():
        user = User.get(User.username == "alice")
        user.is_admin = True
        user.save(only=[User.is_admin])
    return csrf


def add_backend(app, client, csrf, name, root, priority=200):
    response = client.post(
        "/api/v2/backends",
        json={
            "name": name,
            "hook_name": "up2local",
            "config": {"root": str(root)},
            "priority": priority,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.get_json()
    with app.app_context():
        return StorageBackend.get(StorageBackend.name == name).id


def set_routing(app, mapping):
    with app.app_context():
        set_setting("label_backend_map", mapping)


def tag_user(app, username, labels):
    with app.app_context():
        user = User.get(User.username == username)
        user.labels = list(labels)
        user.save(only=[User.labels])


def upload(client, csrf):
    return client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "photo.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )


def replicas(app):
    with app.app_context():
        return [
            (row.backend.name, row.is_primary, row.state)
            for row in ImageBackend.select().order_by(ImageBackend.id)
        ]


def test_label_routes_upload_and_skips_replicas(app, client, admin, tmp_path):
    with app.app_context():
        set_setting("storage_replica", True)
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target})
    tag_user(app, "alice", ["vip"])

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    flush_replicas()
    #: 目标后端优先级低于默认后端，只有分流生效才会写它；即使开了多副本，
    #: 单元素候选列表也不会把对象补回默认后端。
    assert replicas(app) == [("target", True, "ok")]
    assert any((tmp_path / "target").rglob("photo-*.png"))


def test_conflicting_labels_reject_upload(app, client, admin, tmp_path):
    first = add_backend(app, client, admin, "first", tmp_path / "first")
    second = add_backend(app, client, admin, "second", tmp_path / "second")
    set_routing(app, {"vip": first, "beta": second})
    tag_user(app, "alice", ["vip", "beta"])

    response = upload(client, admin)
    assert response.status_code == 403, response.get_json()
    assert response.get_json()["code"] == "FORBIDDEN"
    with app.app_context():
        assert Image.select().count() == 0
        assert ImageBackend.select().count() == 0


def test_two_labels_pointing_at_one_backend_are_unambiguous(
    app, client, admin, tmp_path
):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target, "beta": target})
    tag_user(app, "alice", ["vip", "beta"])

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    assert replicas(app) == [("target", True, "ok")]


def test_unavailable_target_rejects_without_fallback(app, client, admin, tmp_path):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target})
    tag_user(app, "alice", ["vip"])

    with app.app_context():
        row = StorageBackend.get_by_id(target)
        row.enabled = False
        row.save(only=[StorageBackend.enabled])
    response = upload(client, admin)
    assert response.status_code == 503, response.get_json()
    assert response.get_json()["code"] == "SERVICE_UNAVAILABLE"

    #: 后端被删掉、映射还留着旧 id 时同样拒绝，不会回落到默认后端。
    with app.app_context():
        StorageBackend.delete().where(StorageBackend.id == target).execute()
    response = upload(client, admin)
    assert response.status_code == 503, response.get_json()
    with app.app_context():
        assert Image.select().count() == 0
        assert ImageBackend.select().count() == 0


def test_unmapped_and_anonymous_uploads_keep_default(app, client, admin, tmp_path):
    with app.app_context():
        set_setting("storage_replica", True)
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target})

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    flush_replicas()
    assert replicas(app) == [
        ("up2local", True, "ok"),
        ("target", False, "ok"),
    ]

    #: 匿名上传没有用户上下文，映射对它无效。
    with app.app_context():
        assert list_backends(None)[0]["name"] == "up2local"


def test_label_backend_map_is_validated_and_editable(app, client, admin, tmp_path):
    headers = {"X-CSRF-Token": admin}
    payload = client.get("/api/v2/settings").get_json()["data"]
    assert payload["items"]["label_backend_map"] == {}
    assert "label_backend_map" in payload["editable"]

    target = add_backend(app, client, admin, "target", tmp_path / "target")
    bad_values = [
        [],
        {"bad tag": target},
        {"vip": True},
        {"vip": "3"},
        {"vip": 99999},
        {"vip": 0},
        {"tag%02d" % index: target for index in range(65)},
    ]
    for value in bad_values:
        response = client.put(
            "/api/v2/settings", json={"label_backend_map": value}, headers=headers
        )
        assert response.status_code == 400, (value, response.get_json())

    #: 用户自定义后端不能作为分流目标。
    with app.app_context():
        row = StorageBackend.get_by_id(target)
        row.scope = "user"
        row.save(only=[StorageBackend.scope])
    response = client.put(
        "/api/v2/settings", json={"label_backend_map": {"vip": target}}, headers=headers
    )
    assert response.status_code == 400, response.get_json()
    with app.app_context():
        row = StorageBackend.get_by_id(target)
        row.scope = "system"
        row.save(only=[StorageBackend.scope])

    updated = client.put(
        "/api/v2/settings",
        json={"label_backend_map": {" VIP ": target}},
        headers=headers,
    )
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["data"]["items"]["label_backend_map"] == {"vip": target}
