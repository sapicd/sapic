# -*- coding: utf-8 -*-
"""Cumulative upload caps: per-user and per-tag, in bytes and image count."""

import io

import pytest

from sapic.libs.settings import set_setting
from sapic.models import Image, User


def register(client, username, password="secret123"):
    return client.post(
        "/api/v2/auth/register",
        json={
            "username": username,
            "password": password,
            "email": "%s@example.com" % username,
        },
    )


def register_and_login(client, username="alice"):
    register(client, username)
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


def user_id(app, username):
    with app.app_context():
        return User.get(User.username == username).id


@pytest.fixture()
def admin(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    return csrf


def upload(client, csrf, name="photo.png", content=b"fake-image-bytes"):
    return client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(content), name)},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )


def set_quota(app, client, csrf, username, bytes=None, count=None):
    """Set a single user's caps through the admin PATCH endpoint."""
    uid = user_id(app, username)
    return client.patch(
        "/api/v2/users/%d" % uid,
        json={"upload_quota_bytes": bytes, "upload_quota_count": count},
        headers={"X-CSRF-Token": csrf},
    )


def set_label_quota(app, mapping):
    with app.app_context():
        set_setting("label_upload_quota_map", mapping)


def tag_user(app, username, labels):
    with app.app_context():
        user = User.get(User.username == username)
        user.labels = list(labels)
        user.save(only=[User.labels])


def image_count(app):
    with app.app_context():
        return Image.select().count()


def test_user_byte_cap_rejects_oversize(app, client, admin):
    assert set_quota(app, client, admin, "alice", bytes=10).status_code == 200

    response = upload(client, admin)
    assert response.status_code == 403, response.get_json()
    assert response.get_json()["code"] == "FORBIDDEN"
    assert image_count(app) == 0


def test_user_count_cap_rejects_second_upload(app, client, admin):
    assert set_quota(app, client, admin, "alice", count=1).status_code == 200

    first = upload(client, admin)
    assert first.status_code == 201, first.get_json()
    second = upload(client, admin)
    assert second.status_code == 403, second.get_json()
    assert image_count(app) == 1


def test_user_cap_can_be_cleared(app, client, admin):
    set_quota(app, client, admin, "alice", bytes=10)
    assert upload(client, admin).status_code == 403

    #: 清成 null（不限）后恢复上传。
    assert set_quota(app, client, admin, "alice", bytes=None).status_code == 200
    assert upload(client, admin).status_code == 201


def test_tag_byte_cap_rejects(app, client, admin):
    tag_user(app, "alice", ["vip"])
    set_label_quota(app, {"vip": {"bytes": 10, "count": None}})

    response = upload(client, admin)
    assert response.status_code == 403, response.get_json()
    assert image_count(app) == 0


def test_tag_count_cap_rejects(app, client, admin):
    tag_user(app, "alice", ["vip"])
    set_label_quota(app, {"vip": {"bytes": None, "count": 1}})

    assert upload(client, admin).status_code == 201
    assert upload(client, admin).status_code == 403
    assert image_count(app) == 1


def test_tag_cap_uses_strictest_of_matching_labels(app, client, admin):
    tag_user(app, "alice", ["vip", "beta"])
    set_label_quota(app, {"vip": {"bytes": 100}, "beta": {"bytes": 10}})

    #: 命中两个标签，取更严的 10 字节，16 字节的上传被拒。
    assert upload(client, admin).status_code == 403


def test_cap_counts_existing_images(app, client, admin):
    #: 先占掉一张（16 字节），再把字节封顶设为恰好 16，下一张必然超限。
    assert upload(client, admin).status_code == 201
    set_quota(app, client, admin, "alice", bytes=16)

    assert upload(client, admin).status_code == 403
    assert image_count(app) == 1


def test_anonymous_upload_is_not_capped(app, client):
    with app.app_context():
        set_setting("allow_anonymous_upload", True)
        set_setting("label_upload_quota_map", {"default": {"count": 1}})

    response = client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "photo.png")},
        content_type="multipart/form-data",
    )
    assert response.status_code == 201, response.get_json()


def test_user_patch_validates_quota(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")
    headers = {"X-CSRF-Token": admin}

    invalid = (
        {"upload_quota_bytes": "10"},
        {"upload_quota_bytes": True},
        {"upload_quota_bytes": -1},
        {"upload_quota_bytes": 0},
        {"upload_quota_count": "2"},
        {"upload_quota_count": True},
        {"upload_quota_count": -1},
    )
    for payload in invalid:
        response = client.patch(
            "/api/v2/users/%d" % bobby, json=payload, headers=headers
        )
        assert response.status_code == 400, payload

    ok = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"upload_quota_bytes": 10, "upload_quota_count": 2},
        headers=headers,
    )
    assert ok.status_code == 200
    assert ok.get_json()["data"]["user"]["upload_quota_bytes"] == 10
    assert ok.get_json()["data"]["user"]["upload_quota_count"] == 2

    cleared = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"upload_quota_bytes": None, "upload_quota_count": None},
        headers=headers,
    )
    assert cleared.status_code == 200
    assert cleared.get_json()["data"]["user"]["upload_quota_bytes"] is None
    assert cleared.get_json()["data"]["user"]["upload_quota_count"] is None


def test_label_upload_quota_map_is_validated_and_editable(app, client, admin):
    headers = {"X-CSRF-Token": admin}
    payload = client.get("/api/v2/settings").get_json()["data"]
    assert payload["items"]["label_upload_quota_map"] == {}
    assert "label_upload_quota_map" in payload["editable"]

    bad_values = [
        [],
        {"bad tag": {"bytes": 10}},
        {"vip": True},
        {"vip": {"bytes": "10"}},
        {"vip": {"bytes": 0}},
        {"vip": {"bytes": -1}},
        {"vip": {"bytes": True}},
        {"vip": {"unknown": 1}},
        {"tag%02d" % index: {"bytes": 10} for index in range(65)},
    ]
    for value in bad_values:
        response = client.put(
            "/api/v2/settings", json={"label_upload_quota_map": value}, headers=headers
        )
        assert response.status_code == 400, value

    #: 标签大小写归一，值保留为 int / None。
    updated = client.put(
        "/api/v2/settings",
        json={"label_upload_quota_map": {"VIP": {"bytes": 10, "count": 3}}},
        headers=headers,
    )
    assert updated.status_code == 200, updated.get_json()
    assert updated.get_json()["data"]["items"]["label_upload_quota_map"] == {
        "vip": {"bytes": 10, "count": 3}
    }
