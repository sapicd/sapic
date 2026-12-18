# -*- coding: utf-8 -*-
"""``/raw`` access controls: link mode, rate limit, IP rules and the cache."""

import io

from sapic.libs.access import _is_site_ip_allowed
from sapic.libs.auth import hash_token
from sapic.libs.cache import RAW_KEY, Cache, get_cache
from sapic.libs.ratelimit import forget_rate_limit
from sapic.libs.settings import set_setting
from sapic.models import ApiToken, Image, User
from sapic.models.album import VISIBILITY_PRIVATE
from sapic.models.base import now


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


def set_site(app, **values):
    with app.app_context():
        for key, value in values.items():
            set_setting(key, value)


def issue_token(client, csrf, scopes=None):
    payload = {"name": "raw-reader"}
    if scopes is not None:
        payload["scopes"] = scopes
    response = client.post(
        "/api/v2/auth/tokens",
        json=payload,
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 201, response.get_json()
    return response.get_json()["data"]["token"]


def mark_private(app, sha):
    with app.app_context():
        image = Image.get(Image.sha == sha)
        image.visibility = VISIBILITY_PRIVATE
        image.save(only=[Image.visibility])


def test_link_mode_defaults_to_direct(app, client):
    """默认 direct：站点信息与后台设置都返回规范值。"""
    csrf = register_and_login(client)
    promote_admin(app)
    upload(client, csrf)
    site = client.get("/api/v2/site").get_json()["data"]
    assert site["link_mode"] == "direct"
    settings = client.get(
        "/api/v2/settings", headers={"X-CSRF-Token": csrf}
    ).get_json()["data"]["items"]
    assert settings["link_mode"] == "direct"
    #: 本地存储没有可用直链，公开图仍回落 /raw。
    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"] == "http://localhost/raw/%s" % listing["sha"]
    #: 未知值也按默认处理，不让老库里的怪值把出口锁在代理上。
    with app.app_context():
        set_setting("link_mode", "obsolete")
    assert client.get("/api/v2/site").get_json()["data"]["link_mode"] == "direct"


def test_empty_ip_list_disables_the_rule(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    set_site(app, ip_access_mode="deny")

    #: 规则开着但列表为空：不能因此把全站锁死。
    assert client.get("/raw/%s" % sha).status_code == 200


def test_loopback_always_allowed(app, client):
    """127.0.0.1 和 ::1 无论规则如何都放行，防止误配置把自己锁在外面。"""
    csrf = register_and_login(client)
    sha = upload(client, csrf)

    #: deny 模式把 127.0.0.0/8 写入黑名单也不能拦住本机。
    set_site(app, ip_access_mode="deny", ip_access_list="127.0.0.0/8")
    assert client.get("/raw/%s" % sha).status_code == 200

    #: allow 模式只放行 10.0.0.0/8，本机不在列表但也必须放行。
    set_site(app, ip_access_mode="allow", ip_access_list="10.0.0.0/8")
    assert client.get("/raw/%s" % sha).status_code == 200


def test_ip_deny_blocks_the_listed_network(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    assert client.get("/raw/%s" % sha).status_code == 200

    set_site(app, ip_access_mode="deny", ip_access_list="10.0.0.0/8")
    with app.app_context():
        #: 10.1.2.3 在 10.0.0.0/8 范围内 → 被拒绝。
        assert not _is_site_ip_allowed("10.1.2.3")
        #: 外部地址不在列表内 → 放行。
        assert _is_site_ip_allowed("8.8.8.8")


def test_ip_allow_list_must_cover_the_client(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)

    set_site(app, ip_access_mode="allow", ip_access_list="10.0.0.0/8")
    with app.app_context():
        #: 只在列表内的 IP 才放行。
        assert _is_site_ip_allowed("10.1.2.3")
        assert not _is_site_ip_allowed("8.8.8.8")

    set_site(app, ip_access_mode="allow", ip_access_list="8.8.8.8, 10.0.0.0/8")
    with app.app_context():
        assert _is_site_ip_allowed("10.1.2.3")
        assert _is_site_ip_allowed("8.8.8.8")
        assert not _is_site_ip_allowed("1.1.1.1")


def test_ipv6_entries_do_not_match_ipv4_clients(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)

    set_site(app, ip_access_mode="allow", ip_access_list="::1/128")
    #: IPv4 地址不在纯 v6 的 allow 列表内 → 被拒绝。
    with app.app_context():
        assert not _is_site_ip_allowed("10.0.0.1")
        #: IPv6 loopback 不在列表中但也必须放行。
        assert _is_site_ip_allowed("::1")


def test_raw_rate_limit_is_separate_from_the_api_budget(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    set_site(app, raw_rate_limit=2)
    with app.app_context():
        forget_rate_limit(reset=True)

    assert client.get("/raw/%s" % sha).status_code == 200
    assert client.get("/raw/%s" % sha).status_code == 200

    blocked = client.get("/raw/%s" % sha)
    assert blocked.status_code == 429
    assert 1 <= int(blocked.headers["Retry-After"]) <= 61

    #: 图片预算用尽不影响 API，反之亦然。
    assert client.get("/api/v2/site").status_code == 200


def test_zero_disables_the_raw_limit(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    set_site(app, raw_rate_limit=0)
    with app.app_context():
        forget_rate_limit(reset=True)

    for _ in range(5):
        assert client.get("/raw/%s" % sha).status_code == 200


def test_resolved_target_is_cached_and_invalidated_on_delete(app, client):
    csrf = register_and_login(client)
    #: 完全代理模式不缓存跳转决策，这里用 raw-jump 覆盖缓存路径。
    with app.app_context():
        set_setting("link_mode", "raw-jump")
    sha = upload(client, csrf)
    assert client.get("/raw/%s" % sha).status_code == 200

    with app.app_context():
        assert get_cache().get(RAW_KEY % (sha, 0))

    removed = client.delete(
        "/api/v2/images/%s" % sha, headers={"X-CSRF-Token": csrf}
    )
    assert removed.status_code == 200, removed.get_json()

    with app.app_context():
        assert get_cache().get(RAW_KEY % (sha, 0)) is None


def test_legacy_i_alias_is_gone(app, client):
    """``/i/<sha>`` 已移除，只有 ``/raw/<sha>`` 是有效入口。"""
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    assert client.get("/raw/%s" % sha).status_code == 200
    assert client.get("/i/%s" % sha).status_code == 404


def test_memory_cache_honours_ttl_and_prefix(monkeypatch):
    now = [1000.0]
    monkeypatch.setattr("sapic.libs.cache.monotonic", lambda: now[0])
    cache = Cache()
    assert cache.backend == "memory"

    cache.set("sapic:raw:a:0", "a", 10)
    cache.set("sapic:raw:b:0", "b", 10)
    assert cache.get("sapic:raw:a:0") == "a"

    now[0] += 11
    assert cache.get("sapic:raw:a:0") is None

    cache.set("sapic:raw:a:0", "a", 10)
    cache.clear_prefix("sapic:raw:")
    assert cache.get("sapic:raw:a:0") is None


def test_redis_backend_is_used_when_reachable(monkeypatch):
    """配置了地址就走 Redis；这里用假客户端验证调用的是哪套接口。"""

    class FakeRedis:
        def __init__(self):
            self.store = {}

        def ping(self):
            return True

        def get(self, key):
            return self.store.get(key)

        def set(self, key, value, ex=None):
            self.store[key] = value

        def delete(self, *keys):
            for key in keys:
                self.store.pop(key, None)

        def scan_iter(self, match=None, count=None):
            prefix = (match or "").rstrip("*")
            return [key for key in list(self.store) if key.startswith(prefix)]

    monkeypatch.setattr(
        "sapic.libs.cache.redis.Redis.from_url",
        lambda *args, **kwargs: FakeRedis(),
    )
    cache = Cache("redis://cache:6379/0")
    assert cache.backend == "redis"

    cache.set("sapic:raw:a:0", "a", 30)
    assert cache.get("sapic:raw:a:0") == "a"
    cache.clear_prefix("sapic:raw:")
    assert cache.get("sapic:raw:a:0") is None


def test_legacy_raw_setting_is_normalised_on_read(app, client):
    """两态时代存下的 ``raw`` 读出来仍是规范值，后台下拉不会落空。"""
    csrf = register_and_login(client)
    promote_admin(app)
    with app.app_context():
        set_setting("link_mode", "raw")
    headers = {"X-CSRF-Token": csrf}
    response = client.get("/api/v2/settings", headers=headers)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["items"]["link_mode"] == "raw-proxy"
    site = client.get("/api/v2/site").get_json()["data"]
    assert site["link_mode"] == "raw-proxy"


def test_raw_settings_are_validated_and_normalised(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    headers = {"X-CSRF-Token": csrf}

    for payload in (
        {"link_mode": "weird"},
        {"link_mode": "raw"},
        {"ip_access_mode": "maybe"},
        {"ip_access_list": "not-an-ip"},
        {"raw_rate_limit": -1},
        {"raw_rate_limit": 60001},
    ):
        response = client.put("/api/v2/settings", json=payload, headers=headers)
        assert response.status_code == 400, payload
        assert response.get_json()["code"] == "PARAM_ERROR"

    response = client.put(
        "/api/v2/settings", json={"link_mode": "raw-jump"}, headers=headers
    )
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["data"]["items"]["link_mode"] == "raw-jump"

    response = client.put(
        "/api/v2/settings",
        json={
            "link_mode": "direct",
            "ip_access_mode": "deny",
            "ip_access_list": "10.0.0.0/8, 192.168.1.10",
            "raw_rate_limit": 300,
            "hotlink_allow_empty": False,
        },
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    items = response.get_json()["data"]["items"]
    assert items["link_mode"] == "direct"
    assert items["ip_access_mode"] == "deny"
    #: 单个地址按 /32 归一，重复项去重。
    assert items["ip_access_list"] == "10.0.0.0/8,192.168.1.10/32"
    assert items["raw_rate_limit"] == 300
    assert items["hotlink_allow_empty"] is False


def test_private_image_stays_private_in_both_raw_modes(app, client):
    """raw-proxy / raw-jump 都先鉴权：私有图只对本人开放。"""
    csrf = register_and_login(client)
    private_sha = upload(client, csrf, "private.png")
    mark_private(app, private_sha)
    public_sha = upload(client, csrf, "public.png")
    anon = app.test_client()

    for mode in ("raw-proxy", "raw-jump"):
        set_site(app, link_mode=mode)
        denied = anon.get("/raw/%s" % private_sha)
        assert denied.status_code == 403
        assert "Location" not in denied.headers
        assert client.get("/raw/%s" % private_sha).status_code == 200
        assert anon.get("/raw/%s" % public_sha).status_code == 200


def test_query_token_opens_the_owners_private_image(app, client):
    """``?token=`` 让 CLI / ``<img>`` 也能取私有图，且响应不缓存。"""
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    mark_private(app, sha)
    token = issue_token(client, csrf, ["read"])
    anon = app.test_client()

    assert anon.get("/raw/%s" % sha).status_code == 403
    response = anon.get("/raw/%s?token=%s" % (sha, token))
    assert response.status_code == 200, response.get_data(as_text=True)
    assert response.data == b"raw-bytes"
    assert "Location" not in response.headers
    assert response.headers["Cache-Control"] == "no-store"
    assert response.headers["Referrer-Policy"] == "no-referrer"

    #: thumb 与 token 可以共存；Bearer 仍走原有 header 通道。
    assert anon.get("/raw/%s?thumb=1&token=%s" % (sha, token)).status_code == 200
    assert anon.get(
        "/raw/%s" % sha, headers={"Authorization": "Bearer %s" % token}
    ).status_code == 200


def test_query_token_cannot_open_someone_elses_private_image(app, client):
    """别人的 PAT 打不开私有图；令牌无效时回落匿名，公开图照常可见。"""
    csrf = register_and_login(client, "alice")
    private_sha = upload(client, csrf)
    mark_private(app, private_sha)
    public_sha = upload(client, csrf, "public.png")
    issue_token(client, csrf, ["read"])

    other = app.test_client()
    bob_csrf = register_and_login(other, "bobby")
    bob_token = issue_token(other, bob_csrf, ["read"])
    anon = app.test_client()

    assert anon.get("/raw/%s?token=%s" % (private_sha, bob_token)).status_code == 403
    assert other.get("/raw/%s" % private_sha).status_code == 403
    denied = anon.get("/raw/%s?token=bogus" % private_sha)
    assert denied.status_code == 403
    assert denied.headers["Cache-Control"] == "no-store"
    assert anon.get("/raw/%s?token=%s" % (public_sha, bob_token)).status_code == 200


def test_raw_token_requires_read_scope(app, client):
    """URL 令牌与 Bearer 都按 read 收口；缺 scope 不能借 /raw 读私有图。"""
    csrf = register_and_login(client)
    private_sha = upload(client, csrf)
    mark_private(app, private_sha)
    public_sha = upload(client, csrf, "public.png")
    upload_only = issue_token(client, csrf, ["upload"])
    anon = app.test_client()

    assert anon.get("/raw/%s?token=%s" % (private_sha, upload_only)).status_code == 403
    assert anon.get(
        "/raw/%s" % private_sha,
        headers={"Authorization": "Bearer %s" % upload_only},
    ).status_code == 403
    #: 公开图不因为带了不够格的令牌就被锁死。
    assert anon.get("/raw/%s?token=%s" % (public_sha, upload_only)).status_code == 200


def test_raw_jump_never_redirects_private_images(app, client):
    """raw-jump 下私有图即便带 PAT 也由 sapic 转发，不给存储直链。"""
    csrf = register_and_login(client)
    set_site(app, link_mode="raw-jump")
    sha = upload(client, csrf)
    mark_private(app, sha)
    token = issue_token(client, csrf, ["read"])

    response = app.test_client().get("/raw/%s?token=%s" % (sha, token))
    assert response.status_code == 200
    assert "Location" not in response.headers
    assert response.data == b"raw-bytes"


def test_raw_download_sets_attachment_with_original_filename(app, client):
    """?download=1 以附件形式返回原图，并带上上传时的文件名。"""
    csrf = register_and_login(client)
    sha = upload(client, csrf, "photo.png")

    response = client.get("/raw/%s?download=1" % sha)
    assert response.status_code == 200
    assert response.data == b"raw-bytes"
    assert response.headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''photo.png"
    )

    mark_private(app, sha)
    private = client.get("/raw/%s?download=1" % sha)
    assert private.status_code == 200
    assert private.headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''photo.png"
    )


def test_revoked_token_cannot_open_private_image(app, client):
    """令牌撤销后，带 URL 令牌的私有图立即重新变回 403。"""
    csrf = register_and_login(client)
    sha = upload(client, csrf)
    mark_private(app, sha)
    token = issue_token(client, csrf, ["read"])
    anon = app.test_client()
    assert anon.get("/raw/%s?token=%s" % (sha, token)).status_code == 200

    with app.app_context():
        ApiToken.update(revoked_at=now()).where(
            ApiToken.token_hash == hash_token(token)
        ).execute()
    assert anon.get("/raw/%s?token=%s" % (sha, token)).status_code == 403
