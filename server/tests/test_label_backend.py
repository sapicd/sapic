# -*- coding: utf-8 -*-
"""Tag-routed storage: tagged accounts write only to their assigned backend."""

import io

import pytest

from sapic.libs.settings import set_setting
from sapic.libs.storage import resolve_upload_backend
from sapic.models import Image, StorageBackend, User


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


def stored(app):
    """``(backend name, write state)`` of every image, in insertion order."""
    with app.app_context():
        backends = {row.id: row.name for row in StorageBackend.select()}
        return [
            (backends.get(row.backend_id), row.store_state)
            for row in Image.select().order_by(Image.id)
        ]


def test_label_routes_upload_to_the_assigned_backend(app, client, admin, tmp_path):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target})
    tag_user(app, "alice", ["vip"])

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    #: 目标后端优先级低于默认后端，只有分流生效才会写它；不会再补写默认后端。
    assert stored(app) == [("target", "ok")]
    assert any((tmp_path / "target").rglob("photo-*.png"))


@pytest.mark.parametrize("labels", [[], ["default"]])
def test_default_label_routes_untagged_and_explicit_accounts(
    app, client, admin, tmp_path, labels
):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"default": target})
    tag_user(app, "alice", labels)

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    assert stored(app) == [("target", "ok")]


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


def test_two_labels_pointing_at_one_backend_are_unambiguous(
    app, client, admin, tmp_path
):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target, "beta": target})
    tag_user(app, "alice", ["vip", "beta"])

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    assert stored(app) == [("target", "ok")]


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


def test_unmapped_and_anonymous_uploads_keep_default(app, client, admin, tmp_path):
    target = add_backend(app, client, admin, "target", tmp_path / "target")
    set_routing(app, {"vip": target})

    response = upload(client, admin)
    assert response.status_code == 201, response.get_json()
    assert stored(app) == [("up2local", "ok")]

    #: 匿名上传没有用户上下文，映射对它无效，仍写管理员指定的默认后端。
    with app.app_context():
        assert resolve_upload_backend(None)["name"] == "up2local"


def test_upload_backend_id_is_validated_and_editable(app, client, admin, tmp_path):
    headers = {"X-CSRF-Token": admin}
    payload = client.get("/api/v2/settings").get_json()["data"]
    assert payload["items"]["upload_backend_id"] is not None
    assert "upload_backend_id" in payload["editable"]

    target = add_backend(app, client, admin, "target", tmp_path / "target")
    for value in [True, "3", -1, 0, 99999]:
        response = client.put(
            "/api/v2/settings", json={"upload_backend_id": value}, headers=headers
        )
        assert response.status_code == 400, (value, response.get_json())

    updated = client.put(
        "/api/v2/settings", json={"upload_backend_id": target}, headers=headers
    )
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["data"]["items"]["upload_backend_id"] == target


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

    #: 非系统后端不能作为分流目标。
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
