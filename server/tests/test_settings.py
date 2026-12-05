# -*- coding: utf-8 -*-
import io

import pytest

from sapic.basis.conf import _check_config_value
from sapic.basis.vars import DEFAULT_SECRET_KEY
from sapic.libs import mail
from sapic.libs.settings import get_setting, set_setting
from sapic.models import User
from sapic.utils.common import parse_proxy_url
from sapic.views.settings import EDITABLE_KEYS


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


def test_production_accepts_builtin_secret_key(monkeypatch):
    """生产不再强制配置 SECRET_KEY；过短的仍然拒绝（见 tests/test_conf.py）。"""
    monkeypatch.delenv("sapic_env", raising=False)
    monkeypatch.delenv("FLASK_ENV", raising=False)
    config = {
        "LOG_LEVEL": "INFO",
        "MAX_UPLOAD": 20,
        "SESSION_TTL": 3600,
        "SECRET_KEY": DEFAULT_SECRET_KEY,
        "STORAGE_DIR": "/tmp",
    }
    _check_config_value(config)

    config["SECRET_KEY"] = "abc"
    with pytest.raises(AssertionError):
        _check_config_value(config)


def test_settings_requires_admin(client):
    register_and_login(client)
    assert client.get("/api/v2/settings").status_code == 403


def test_admin_reads_and_writes_settings(app, client):
    csrf = register_and_login(client)
    promote_admin(app)

    data = client.get("/api/v2/settings").get_json()["data"]["items"]
    assert data["site_name"] == "sapic"
    #: 图片与视频有各自的默认上限（10M / 20M）。
    assert data["upload_image_max_size"] == 10
    assert data["upload_video_max_size"] == 20

    response = client.put(
        "/api/v2/settings",
        json={
            "site_name": "我的图床",
            "upload_image_max_size": 5,
            "upload_video_max_size": 8,
            "allow_video": False,
        },
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.get_json()
    items = response.get_json()["data"]["items"]
    assert items["site_name"] == "我的图床"
    assert items["upload_image_max_size"] == 5
    assert items["upload_video_max_size"] == 8
    assert items["allow_video"] is False

    site = client.get("/api/v2/site").get_json()["data"]
    assert site["name"] == "我的图床"
    assert site["allow_video"] is False


def test_login_notice_is_editable_and_public(app, client):
    """登录页提示由后台维护：改了走公开站点接口，清空就整句不显示。"""
    csrf = register_and_login(client)
    promote_admin(app)

    payload = client.get("/api/v2/settings").get_json()["data"]
    assert payload["items"]["login_notice"] == "登录后可上传与管理图片"
    assert "login_notice" in payload["editable"]

    updated = client.put(
        "/api/v2/settings",
        json={"login_notice": "欢迎回到私有图床"},
        headers={"X-CSRF-Token": csrf},
    )
    assert updated.status_code == 200, updated.get_json()

    site = client.get("/api/v2/site").get_json()["data"]
    assert site["login_notice"] == "欢迎回到私有图床"

    client.put(
        "/api/v2/settings",
        json={"login_notice": ""},
        headers={"X-CSRF-Token": csrf},
    )
    assert client.get("/api/v2/site").get_json()["data"]["login_notice"] == ""


def test_upload_filename_mode_is_editable_and_validated(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    headers = {"X-CSRF-Token": csrf}

    payload = client.get("/api/v2/settings").get_json()["data"]
    assert payload["items"]["upload_filename_mode"] == "original"
    assert "upload_filename_mode" in payload["editable"]

    updated = client.put(
        "/api/v2/settings",
        json={"upload_filename_mode": " HASH "},
        headers=headers,
    )
    assert updated.status_code == 200, updated.get_json()
    assert client.get("/api/v2/settings").get_json()["data"]["items"][
        "upload_filename_mode"
    ] == "hash"

    bad = client.put(
        "/api/v2/settings",
        json={"upload_filename_mode": "uuid"},
        headers=headers,
    )
    assert bad.status_code == 400
    assert bad.get_json()["code"] == "PARAM_ERROR"
    with app.app_context():
        assert get_setting("upload_filename_mode") == "hash"


def test_settings_reject_invalid_value(app, client):
    csrf = register_and_login(client)
    promote_admin(app)

    response = client.put(
        "/api/v2/settings",
        json={"upload_image_max_size": "abc"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "PARAM_ERROR"

    response = client.put(
        "/api/v2/settings",
        json={"not_a_setting": 1},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 400


def test_settings_grant_proxy_to_user_tags(app, client):
    """代理可按用户标签授权；标签写法与用户标签共用一套校验。"""
    csrf = register_and_login(client)
    promote_admin(app)
    headers = {"X-CSRF-Token": csrf}

    response = client.put(
        "/api/v2/settings",
        json={"upload_fetch_proxy_labels": ["vip", "beta-user"]},
        headers=headers,
    )
    assert response.status_code == 200, response.get_json()
    with app.app_context():
        assert get_setting("upload_fetch_proxy_labels") == ["vip", "beta-user"]

    bad = client.put(
        "/api/v2/settings",
        json={"upload_fetch_proxy_labels": ["not valid"]},
        headers=headers,
    )
    assert bad.status_code == 400
    assert bad.get_json()["code"] == "PARAM_ERROR"
    with app.app_context():
        assert get_setting("upload_fetch_proxy_labels") == ["vip", "beta-user"]

    granted = client.put(
        "/api/v2/settings",
        json={"upload_fetch_proxy_labels": ["default"]},
        headers=headers,
    )
    assert granted.status_code == 200, granted.get_json()
    with app.app_context():
        assert get_setting("upload_fetch_proxy_labels") == ["default"]


def test_upload_respects_site_limits(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    client.put(
        "/api/v2/settings",
        json={"upload_allowed_ext": "png", "upload_image_max_size": 1},
        headers={"X-CSRF-Token": csrf},
    )

    rejected = client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"GIF89a"), "photo.gif")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    assert rejected.status_code == 400
    assert rejected.get_json()["code"] == "PARAM_ERROR"

    too_big = client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"x" * (1024 * 1024 + 1)), "photo.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    assert too_big.status_code == 413


def test_demo_rotate_password_is_masked(app, client):
    """读取只回掩码；掩码原样回传表示不改，用户名按登录规则转小写。"""
    csrf = register_and_login(client)
    promote_admin(app)
    headers = {"X-CSRF-Token": csrf}

    client.put(
        "/api/v2/settings",
        json={
            "demo_rotate_enabled": True,
            "demo_rotate_username": "DemoUser",
            "demo_rotate_password": "secret123",
            "demo_rotate_interval": 600,
        },
        headers=headers,
    )
    items = client.get("/api/v2/settings").get_json()["data"]["items"]
    assert items["demo_rotate_password"] == "********"
    assert items["demo_rotate_username"] == "demouser"
    assert items["demo_rotate_interval"] == 600

    client.put(
        "/api/v2/settings",
        json={"demo_rotate_password": "********"},
        headers=headers,
    )
    with app.app_context():
        assert get_setting("demo_rotate_password") == "secret123"


def test_demo_password_reaches_storage_via_the_admin_form(app, client):
    """The UI only PUTs EDITABLE_KEYS; the demo password must be one of them."""
    csrf = register_and_login(client)
    promote_admin(app)
    form = {
        "demo_rotate_enabled": True,
        "demo_rotate_username": "demo01",
        "demo_rotate_password": "secret123",
        "demo_purge_enabled": True,
        "demo_purge_interval": 2592000,
    }
    payload = {key: value for key, value in form.items() if key in EDITABLE_KEYS}
    assert payload == form
    response = client.put(
        "/api/v2/settings", json=payload, headers={"X-CSRF-Token": csrf}
    )
    assert response.status_code == 200, response.get_json()
    with app.app_context():
        assert get_setting("demo_rotate_password") == "secret123"
        assert get_setting("demo_purge_enabled") is True
        assert get_setting("demo_purge_interval") == 2592000


def test_demo_rotate_password_must_meet_the_minimum(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    response = client.put(
        "/api/v2/settings",
        json={"demo_rotate_password": "short"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 400
    assert response.get_json()["code"] == "PARAM_ERROR"


SVG_PAYLOAD = (
    b'<svg xmlns="http://www.w3.org/2000/svg"><script>alert(1)</script></svg>'
)


def test_svg_needs_an_explicit_whitelist_and_is_never_served_inline(app, client):
    """SVG 默认不收；即使管理员加回白名单，/raw 也只给下载，不在同源渲染。"""
    csrf = register_and_login(client)
    promote_admin(app)
    headers = {"X-CSRF-Token": csrf}

    def upload():
        return client.post(
            "/api/v2/upload",
            data={"file": (io.BytesIO(SVG_PAYLOAD), "evil.svg")},
            content_type="multipart/form-data",
            headers=headers,
        )

    blocked = upload()
    assert blocked.status_code == 400
    assert blocked.get_json()["code"] == "PARAM_ERROR"

    imported = client.post(
        "/api/v2/images/import",
        json={"items": ["https://example.com/evil.svg"]},
        headers=headers,
    )
    assert imported.status_code == 200
    assert imported.get_json()["data"]["failed"][0]["message"] == (
        "file type is not allowed"
    )

    client.put(
        "/api/v2/settings",
        json={"upload_allowed_ext": "jpg,png,svg"},
        headers=headers,
    )
    allowed = upload()
    assert allowed.status_code == 201, allowed.get_json()
    sha = allowed.get_json()["data"]["image"]["sha"]

    raw = client.get("/raw/%s" % sha)
    assert raw.status_code == 200
    assert raw.headers["Content-Type"] == "application/octet-stream"
    assert raw.headers["Content-Disposition"] == "attachment"
    assert raw.headers["X-Content-Type-Options"] == "nosniff"


def test_upload_limits_are_per_media_type(app, client):
    """图片与视频各有上限：视频可以比图片大，但同样会被阈值拦住。"""
    mb = 1024 * 1024
    csrf = register_and_login(client)
    promote_admin(app)
    client.put(
        "/api/v2/settings",
        json={"upload_image_max_size": 1, "upload_video_max_size": 3},
        headers={"X-CSRF-Token": csrf},
    )

    def post(name, size):
        return client.post(
            "/api/v2/upload",
            data={"file": (io.BytesIO(b"x" * size), name)},
            content_type="multipart/form-data",
            headers={"X-CSRF-Token": csrf},
        )

    #: 2MB 图片超过 1MB 的图片上限。
    assert post("photo.png", 2 * mb).status_code == 413
    #: 同一个 2MB 的视频仍在 3MB 的视频上限内。
    assert post("clip.mp4", 2 * mb).status_code == 201
    assert post("clip2.mp4", 4 * mb).status_code == 413


def test_register_review_and_reserved_username(app, client):
    csrf = register_and_login(client)
    promote_admin(app)
    client.put(
        "/api/v2/settings",
        json={"register_review": True, "forbidden_username": "root,system"},
        headers={"X-CSRF-Token": csrf},
    )

    guest = app.test_client()
    reserved = guest.post(
        "/api/v2/auth/register",
        json={"username": "root", "password": "secret123"},
    )
    assert reserved.status_code == 400

    response = guest.post(
        "/api/v2/auth/register",
        json={"username": "bobby", "password": "secret123"},
    )
    assert response.status_code == 201
    assert response.get_json()["data"]["user"]["status"] == -1

    #: 待审核账号可以登录（v1 语义），但不能上传图片。
    allowed = guest.post(
        "/api/v2/auth/login",
        json={"username": "bobby", "password": "secret123"},
    )
    assert allowed.status_code == 200
    data = allowed.get_json()["data"]
    assert data["user"]["status"] == -1

    blocked = guest.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "photo.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": data["csrf"]},
    )
    assert blocked.status_code == 403
    assert "cannot upload" in blocked.get_json()["message"]

    #: 头像也落到默认相册，同一口径一起拦，避免成为绕过入口。
    avatar = guest.post(
        "/api/v2/auth/avatar",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "avatar.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": data["csrf"]},
    )
    assert avatar.status_code == 403

    #: 导入外链同样算新增图片。
    imported = guest.post(
        "/api/v2/images/import",
        json={"items": ["https://example.com/a.png"]},
        headers={"X-CSRF-Token": data["csrf"]},
    )
    assert imported.status_code == 403


def smtp_block(**overrides):
    config = {
        "host": "smtp.example.com",
        "port": 587,
        "user": "operator",
        "password": "s3cret",
        "from": "sapic@example.com",
        "tls": True,
    }
    config.update(overrides)
    return config


def test_smtp_settings_are_masked_and_kept(app, client):
    """密钥只回掩码；回传掩码表示不改密码，否则每次保存都会清空它。"""
    csrf = register_and_login(client)
    promote_admin(app)

    response = client.put(
        "/api/v2/settings",
        json={"smtp": smtp_block()},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.get_json()
    smtp = response.get_json()["data"]["items"]["smtp"]
    assert smtp["host"] == "smtp.example.com"
    assert smtp["port"] == 587
    assert smtp["password"] == "********"
    assert "s3cret" not in response.get_data(as_text=True)

    with app.app_context():
        assert get_setting("smtp")["password"] == "s3cret"

    echoed = client.put(
        "/api/v2/settings",
        json={"smtp": {**smtp, "port": 25}},
        headers={"X-CSRF-Token": csrf},
    )
    assert echoed.status_code == 200, echoed.get_json()
    with app.app_context():
        config = get_setting("smtp")
    assert config["password"] == "s3cret"
    assert config["port"] == 25

    #: 公开信息只说「邮件可用」，不泄露服务器与账号。
    site = client.get("/api/v2/site").get_json()["data"]
    assert site["mail_enabled"] is True
    assert "smtp.example.com" not in str(site)

    #: 清空 host 即停用邮件，前端据此隐藏验证入口。
    client.put(
        "/api/v2/settings",
        json={"smtp": {**smtp, "host": ""}},
        headers={"X-CSRF-Token": csrf},
    )
    assert client.get("/api/v2/site").get_json()["data"]["mail_enabled"] is False


def test_smtp_settings_reject_bad_values(app, client):
    csrf = register_and_login(client)
    promote_admin(app)

    for payload in (
        {"smtp": "smtp.example.com"},
        {"smtp": smtp_block(port=0)},
        {"smtp": smtp_block(port="abc")},
        {"smtp": smtp_block(tls="yes")},
        {"smtp": {**smtp_block(), "unexpected": 1}},
    ):
        response = client.put(
            "/api/v2/settings",
            json=payload,
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 400, payload
        assert response.get_json()["code"] == "PARAM_ERROR"


def test_smtp_test_mail_requires_configuration(app, client):
    csrf = register_and_login(client)
    promote_admin(app)

    response = client.post(
        "/api/v2/settings/smtp/test",
        json={"to": "ops@example.com"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 503
    assert response.get_json()["code"] == "SERVICE_UNAVAILABLE"

    #: 非管理员不能借测试接口探测服务器配置。
    other = app.test_client()
    assert other.post("/api/v2/settings/smtp/test", json={}).status_code in (401, 403)


#: Transport calls recorded by the fake SMTP clients below.
used: list = []


class FakeSMTP:
    """Stand-in for ``smtplib.SMTP`` that records how it was opened."""

    def __init__(self, host, port, timeout=None):
        used.append((type(self).__name__, host, port, timeout))

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def starttls(self):
        used.append("starttls")

    def login(self, user, password):
        used.append("login")

    def send_message(self, message):
        used.append("send")


class FakeSMTPSSL(FakeSMTP):
    pass


def test_smtp_port_465_uses_implicit_ssl(app, monkeypatch):
    """465 是隐式 SSL：用明文 SMTP 连会双向等待握手，只表现为连接超时。"""
    used.clear()
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTPSSL)

    with app.app_context():
        set_setting(
            "smtp",
            {
                "host": "smtp.qiye.aliyun.com",
                "port": 465,
                "user": "noreply@saintic.com",
                "password": "s3cret",
                "from": "noreply@saintic.com",
                "tls": False,
            },
        )
        mail._deliver("me@example.com", "subject", "body")

    assert used[0] == ("FakeSMTPSSL", "smtp.qiye.aliyun.com", 465, 10)
    assert "starttls" not in used
    assert used[-1] == "send"


def test_smtp_port_587_upgrades_with_starttls(app, monkeypatch):
    used.clear()
    monkeypatch.setattr(mail.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(mail.smtplib, "SMTP_SSL", FakeSMTPSSL)

    with app.app_context():
        set_setting(
            "smtp",
            {
                "host": "smtp.example.com",
                "port": 587,
                "user": "",
                "password": "",
                "from": "sapic@example.com",
                "tls": True,
            },
        )
        mail._deliver("me@example.com", "subject", "body")

    assert used[0] == ("FakeSMTP", "smtp.example.com", 587, 10)
    assert used[1] == "starttls"
    assert "login" not in used


def test_upload_fetch_proxy_requires_an_http_url(app, client):
    """代理只接受 http(s)：urllib 不支持 socks，写错在保存时就拒掉。"""
    csrf = register_and_login(client)
    promote_admin(app)

    for value in (
        "127.0.0.1:7890",  # 缺 scheme
        "socks5://127.0.0.1:1080",  # socks 不支持
        "http://",  # 缺 host
        "http://1.1.1.1:99999",  # 端口越界
    ):
        response = client.put(
            "/api/v2/settings",
            json={"upload_fetch_proxy": value},
            headers={"X-CSRF-Token": csrf},
        )
        assert response.status_code == 400, value
        assert response.get_json()["code"] == "PARAM_ERROR"

    #: basic auth 的代理照收，尾部斜杠原样保存。
    proxy = "http://user:pass@127.0.0.1:7890/"
    response = client.put(
        "/api/v2/settings",
        json={"upload_fetch_proxy": proxy},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.get_json()
    data = response.get_json()["data"]
    assert data["items"]["upload_fetch_proxy"] == proxy
    assert "upload_fetch_proxy" in data["editable"]

    #: 留空是合法值，表示回到直连。
    response = client.put(
        "/api/v2/settings",
        json={"upload_fetch_proxy": ""},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200, response.get_json()


def test_parse_proxy_url_accepts_and_rejects():
    assert parse_proxy_url("  http://user:pass@127.0.0.1:7890/ ") == (
        "http://user:pass@127.0.0.1:7890/"
    )
    assert parse_proxy_url("https://proxy.example.com:8080") == (
        "https://proxy.example.com:8080"
    )
    #: 空值表示不配置代理，不是错误。
    assert parse_proxy_url("") == ""

    for raw in ("127.0.0.1:7890", "socks5://127.0.0.1:1080", "http://"):
        with pytest.raises(ValueError):
            parse_proxy_url(raw)
