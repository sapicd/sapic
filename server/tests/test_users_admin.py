# -*- coding: utf-8 -*-
import io

import pytest

from sapic.models import Album, Image, User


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


def test_users_requires_admin(client):
    register_and_login(client)
    assert client.get("/api/v2/users").status_code == 403


def test_admin_lists_and_filters_users(app, client, admin):
    register(app.test_client(), "bobby")

    data = client.get("/api/v2/users").get_json()["data"]
    assert data["counts"] == {"total": 2, "pending": 0}
    assert {item["username"] for item in data["items"]} == {"alice", "bobby"}
    assert all("email" in item for item in data["items"])

    filtered = client.get(
        "/api/v2/users", query_string={"keyword": "bob"}
    ).get_json()["data"]
    assert [item["username"] for item in filtered["items"]] == ["bobby"]

    pending = client.get(
        "/api/v2/users", query_string={"status": -1}
    ).get_json()["data"]
    assert pending["items"] == []


def test_admin_user_list_supports_page_mode(app, client, admin):
    """后台用户列表要能跳页：默认每页 15，``total`` 跟着筛选条件走。"""
    for name in ("bobby", "cathy", "dave"):
        register(app.test_client(), name)

    data = client.get("/api/v2/users?page=1").get_json()["data"]
    assert data["page_size"] == 15
    assert data["total"] == 4
    assert len(data["items"]) == 4

    first = client.get("/api/v2/users?page=1&page_size=2").get_json()["data"]
    assert first["page"] == 1 and first["page_size"] == 2
    assert len(first["items"]) == 2 and first["has_more"] is True

    last = client.get("/api/v2/users?page=2&page_size=2").get_json()["data"]
    assert len(last["items"]) == 2 and last["has_more"] is False
    #: 两页不重叠，合计就是全部用户。
    assert not {row["id"] for row in first["items"]} & {
        row["id"] for row in last["items"]
    }

    #: ``total`` 跟着筛选条件走，不是全站用户数。
    pending = client.get("/api/v2/users?page=1&status=-1").get_json()["data"]
    assert pending["total"] == 0
    assert pending["items"] == []


def test_admin_user_list_reports_image_count(app, client, admin):
    """用户名旁的数量徽标直接来自列表接口：没传过图的账号是 0。"""
    bobby_client = app.test_client()
    register(bobby_client, "bobby")
    csrf = bobby_client.post(
        "/api/v2/auth/login",
        json={"username": "bobby", "password": "secret123"},
    ).get_json()["data"]["csrf"]
    for index in range(2):
        bobby_client.post(
            "/api/v2/upload",
            data={
                "file": (
                    io.BytesIO(b"fake-image-bytes-%d" % index),
                    "photo%d.png" % index,
                )
            },
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf},
        )

    items = client.get("/api/v2/users").get_json()["data"]["items"]
    counts = {item["username"]: item["image_count"] for item in items}
    assert counts == {"alice": 0, "bobby": 2}


def test_admin_reviews_and_disables_user(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")

    approved = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"status": 1},
        headers={"X-CSRF-Token": admin},
    )
    assert approved.status_code == 200
    assert approved.get_json()["data"]["user"]["status"] == 1

    disabled = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"status": 0},
        headers={"X-CSRF-Token": admin},
    )
    assert disabled.get_json()["data"]["user"]["status"] == 0
    #: 禁用后已有凭据不再可用。
    login = app.test_client().post(
        "/api/v2/auth/login",
        json={"username": "bobby", "password": "secret123"},
    )
    assert login.status_code == 403


def test_admin_grants_admin_flag(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")

    response = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"is_admin": True},
        headers={"X-CSRF-Token": admin},
    )
    assert response.status_code == 200
    assert response.get_json()["data"]["user"]["is_admin"] is True


def test_admin_cannot_lock_itself(app, client, admin):
    alice = user_id(app, "alice")

    status = client.patch(
        "/api/v2/users/%d" % alice,
        json={"status": 0},
        headers={"X-CSRF-Token": admin},
    )
    assert status.status_code == 403

    demote = client.patch(
        "/api/v2/users/%d" % alice,
        json={"is_admin": False},
        headers={"X-CSRF-Token": admin},
    )
    assert demote.status_code == 403


def test_admin_deletes_user_with_owned_data(app, client, admin):
    bobby_client = app.test_client()
    register(bobby_client, "bobby")
    csrf = bobby_client.post(
        "/api/v2/auth/login",
        json={"username": "bobby", "password": "secret123"},
    ).get_json()["data"]["csrf"]
    bobby_client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "photo.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    bobby = user_id(app, "bobby")

    response = client.delete(
        "/api/v2/users/%d" % bobby, headers={"X-CSRF-Token": admin}
    )

    assert response.status_code == 200
    assert response.get_json()["data"] == {"deleted": True}
    with app.app_context():
        assert User.get_or_none(User.id == bobby) is None
        #: 账号名与图片 sha 都要能被重新使用，所以是硬删除而不是软删除。
        assert Album.select().where(Album.owner == bobby).count() == 0
        assert Image.select().where(Image.owner == bobby).count() == 0


def test_admin_cannot_delete_itself_or_missing_user(app, client, admin):
    alice = user_id(app, "alice")
    headers = {"X-CSRF-Token": admin}

    assert client.delete("/api/v2/users/%d" % alice, headers=headers).status_code == 403
    assert client.delete("/api/v2/users/9999", headers=headers).status_code == 404


def test_delete_user_requires_admin(client):
    register_and_login(client)
    assert client.delete("/api/v2/users/1").status_code == 403


def test_admin_rejects_invalid_updates(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")
    headers = {"X-CSRF-Token": admin}

    for payload in ({"status": 9}, {"status": True}, {"status": "1"}, {"is_admin": 1}, {}):
        response = client.patch(
            "/api/v2/users/%d" % bobby, json=payload, headers=headers
        )
        assert response.status_code == 400, payload

    missing = client.patch("/api/v2/users/9999", json={"status": 1}, headers=headers)
    assert missing.status_code == 404


def labels_of(app, username):
    with app.app_context():
        return list(User.get(User.username == username).labels or [])


def test_admin_sets_user_labels(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")
    headers = {"X-CSRF-Token": admin}

    response = client.patch(
        "/api/v2/users/%d" % bobby,
        json={"labels": ["VIP", "beta", "vip"]},
        headers=headers,
    )
    assert response.status_code == 200
    #: 仍然是 list，且大小写归一、去重、保留顺序。
    assert response.get_json()["data"]["user"]["labels"] == ["vip", "beta"]
    assert labels_of(app, "bobby") == ["vip", "beta"]

    cleared = client.patch(
        "/api/v2/users/%d" % bobby, json={"labels": []}, headers=headers
    )
    assert cleared.get_json()["data"]["user"]["labels"] == []
    assert labels_of(app, "bobby") == []


def test_admin_rejects_invalid_labels(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")
    headers = {"X-CSRF-Token": admin}
    payloads = (
        {"labels": "vip"},
        {"labels": ["bad tag"]},
        {"labels": [1]},
        {"labels": ["a" * 33]},
        {"labels": ["tag%d" % i for i in range(17)]},
    )
    for payload in payloads:
        response = client.patch(
            "/api/v2/users/%d" % bobby, json=payload, headers=headers
        )
        assert response.status_code == 400, payload
    assert labels_of(app, "bobby") == []


def test_admin_bulk_labels(app, client, admin):
    for name in ("bobby", "cathy", "dave"):
        register(app.test_client(), name)
    ids = [user_id(app, name) for name in ("bobby", "cathy", "dave")]
    headers = {"X-CSRF-Token": admin}
    url = "/api/v2/users/labels"

    added = client.post(
        url, json={"ids": ids, "mode": "add", "labels": ["vip"]}, headers=headers
    )
    assert added.status_code == 200
    assert added.get_json()["data"]["updated"] == 3
    #: 候选始终带保留标签 default（管理员自己没有标签）。
    assert added.get_json()["data"]["labels"] == ["default", "vip"]
    #: 重复添加同一标签不产生重复，也不白白改动记录。
    again = client.post(
        url, json={"ids": ids, "mode": "add", "labels": ["vip"]}, headers=headers
    )
    assert again.get_json()["data"]["updated"] == 0
    assert labels_of(app, "bobby") == ["vip"]

    client.patch(
        "/api/v2/users/%d" % ids[0],
        json={"labels": ["vip", "beta"]},
        headers=headers,
    )
    removed = client.post(
        url, json={"ids": ids, "mode": "remove", "labels": ["vip"]}, headers=headers
    )
    assert removed.get_json()["data"]["updated"] == 3
    assert labels_of(app, "bobby") == ["beta"]
    assert labels_of(app, "cathy") == []

    replaced = client.post(
        url,
        json={"ids": ids[:2], "mode": "replace", "labels": ["trial"]},
        headers=headers,
    )
    assert replaced.get_json()["data"]["updated"] == 2
    assert labels_of(app, "bobby") == ["trial"]
    assert labels_of(app, "cathy") == ["trial"]
    assert labels_of(app, "dave") == []

    cleared = client.post(
        url, json={"ids": ids[:2], "mode": "replace", "labels": []}, headers=headers
    )
    assert cleared.get_json()["data"]["updated"] == 2
    assert labels_of(app, "bobby") == []


def test_admin_bulk_labels_validation(app, client, admin):
    register(app.test_client(), "bobby")
    bobby = user_id(app, "bobby")
    headers = {"X-CSRF-Token": admin}
    url = "/api/v2/users/labels"
    invalid = (
        {},
        {"ids": []},
        {"ids": "1"},
        {"ids": [True]},
        {"ids": [bobby], "mode": "unknown"},
        {"ids": [bobby], "labels": "vip"},
        {"ids": [bobby], "labels": ["bad tag"]},
        {"ids": list(range(1, 202))},
    )
    for payload in invalid:
        response = client.post(url, json=payload, headers=headers)
        assert response.status_code == 400, payload

    #: 不存在的 id 被忽略，updated 只数真正变化的行。
    response = client.post(
        url,
        json={"ids": [bobby, 9999], "mode": "add", "labels": ["vip"]},
        headers=headers,
    )
    assert response.get_json()["data"]["updated"] == 1
    assert labels_of(app, "bobby") == ["vip"]


def test_bulk_labels_requires_admin(client):
    csrf = register_and_login(client)
    response = client.post(
        "/api/v2/users/labels",
        json={"ids": [1], "labels": ["vip"]},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 403


def test_admin_filters_users_by_label(app, client, admin):
    for name in ("bobby", "cathy"):
        register(app.test_client(), name)
    ids = [user_id(app, name) for name in ("bobby", "cathy")]
    headers = {"X-CSRF-Token": admin}
    client.post(
        "/api/v2/users/labels",
        json={"ids": [ids[0]], "mode": "add", "labels": ["vip", "beta"]},
        headers=headers,
    )
    client.post(
        "/api/v2/users/labels",
        json={"ids": [ids[1]], "mode": "add", "labels": ["vip2"]},
        headers=headers,
    )

    data = client.get("/api/v2/users", query_string={"label": "vip"}).get_json()["data"]
    assert [item["username"] for item in data["items"]] == ["bobby"]
    assert data["labels"] == ["beta", "default", "vip", "vip2"]
    #: 带引号的 LIKE 不能把 vip 误匹配成 vip2 或 beta。
    partial = client.get(
        "/api/v2/users", query_string={"label": "bet"}
    ).get_json()["data"]
    assert partial["items"] == []
    #: 无标签（新注册）账号与显式 default 标签账号都能被 default 筛出。
    client.post(
        "/api/v2/users/labels",
        json={"ids": [ids[1]], "mode": "add", "labels": ["default"]},
        headers=headers,
    )
    grouped = client.get(
        "/api/v2/users", query_string={"label": "default"}
    ).get_json()["data"]
    assert {item["username"] for item in grouped["items"]} == {"alice", "cathy"}
    assert (
        client.get("/api/v2/users", query_string={"label": "bad tag"}).status_code
        == 400
    )


def test_new_account_has_no_stored_labels(app, client):
    """新注册账号不落标签，由 default 保留标签代表。"""
    register(client, "dave")
    with app.app_context():
        assert User.get(User.username == "dave").labels == []
