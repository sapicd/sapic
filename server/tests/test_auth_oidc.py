# -*- coding: utf-8 -*-
"""Standard OIDC login: the built-in and named provider flows."""

import io
from json import dumps
from urllib.parse import parse_qs, urlparse

import pytest

from sapic.libs.settings import set_setting
from sapic.libs.users import (
    authenticate,
    bind_oidc_identity,
    change_password,
    create_user,
    resolve_oidc_user,
)
from sapic.models import Image, User

CONFIG = {
    "issuer": "https://id.example.com",
    "client_id": "sp-client",
    "client_secret": "sp-secret",
}

DISCOVERY = {
    "issuer": "https://id.example.com",
    "authorization_endpoint": "https://id.example.com/oidc/authorize",
    "token_endpoint": "https://id.example.com/oidc/token",
    "userinfo_endpoint": "https://id.example.com/oidc/userinfo",
    "scopes_supported": ["openid", "profile", "email"],
}


class FakeResponse:
    def __init__(self, status_code=200, payload=None, text=""):
        self.status_code = status_code
        self._payload = payload or {}
        self.text = text or dumps(self._payload)

    def json(self):
        return self._payload


class FakeRequests:
    """Minimal stand-in for ``requests`` used by the hook."""

    def __init__(self, token=None, userinfo=None, discovery=None):
        self.discovery = discovery or DISCOVERY
        self.token = token or {"access_token": "at-1", "id_token": ""}
        self.userinfo = userinfo or {}
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append(("get", url, kwargs))
        if url.endswith("/.well-known/openid-configuration"):
            return FakeResponse(200, self.discovery)
        return FakeResponse(200, self.userinfo)

    def post(self, url, **kwargs):
        self.calls.append(("post", url, kwargs))
        return FakeResponse(200, self.token)


def enable_hook(app, config=None):
    with app.app_context():
        set_setting("hooks_state", {"oidc": True})
        set_setting("hooks_config", {"oidc": config or CONFIG})
        app.extensions["hooks"].reload()


def hook_module(app):
    return app.extensions["hooks"].get("oidc").module


def identity(module, monkeypatch, **claims):
    payload = {
        "issuer": CONFIG["issuer"],
        "subject": "u-1",
        "username": "alice",
        "nickname": "Alice",
        "email": "alice@example.com",
        #: 本测试用的 provider 只存验证过的邮箱，钩子输出已归一化为 True。
        "email_verified": True,
    }
    payload.update(claims)
    monkeypatch.setattr(
        module, "oidc_exchange", lambda config, code, redirect_uri: dict(payload)
    )


def raise_with(exc):
    """Patched ``oidc_exchange`` that fails the way a broken provider would."""

    def _exchange(config, code, redirect_uri):
        raise exc

    return _exchange


def start_flow(client, monkeypatch, module, query="?next=/albums"):
    monkeypatch.setattr(
        module,
        "oidc_authorize_url",
        lambda config, redirect_uri, state: "%s?state=%s"
        % (DISCOVERY["authorization_endpoint"], state),
    )
    response = client.get("/api/v2/auth/oidc" + query)
    state = parse_qs(urlparse(response.headers["Location"]).query)["state"][0]
    return response, state


def test_hook_is_disabled_and_declares_the_login_slot(app):
    hook = app.extensions["hooks"].get("oidc")
    assert hook is not None
    assert hook.meta["__catalog__"] == "auth"
    assert hook.enabled is False

    manifest = app.extensions["hooks"].manifest("oidc")
    keys = [field["key"] for field in manifest["config_schema"]]
    assert keys == [
        "issuer",
        "client_id",
        "client_secret",
        "scopes",
        "button_text",
    ]
    assert manifest["slots"] == [
        {"name": "login.after_form", "mode": "declarative"}
    ]
    #: scope 的取舍写在输入框下方的 help 里，不能塞进占位文案（会被截断）。
    scopes = {field["key"]: field for field in manifest["config_schema"]}["scopes"]
    assert scopes["placeholder"] == "openid profile email"
    assert "role" in scopes["help"]


def test_login_slot_only_renders_when_configured(app):
    module = hook_module(app)
    assert module.slot_login_after_form(context={"config": {}}) == []

    nodes = module.slot_login_after_form(
        context={"config": {"issuer": CONFIG["issuer"], "client_id": "sp-client"}}
    )
    link = next(node for node in nodes if node["type"] == "link")
    assert link["href"] == "/api/v2/auth/oidc"
    #: 默认文案带 i18n 键，英文界面才能翻译；管理员自定义文案时不带。
    assert link["text_key"] == "hooks.oidc.signIn"
    divider = next(node for node in nodes if node["type"] == "divider")
    assert divider["label_key"] == "common.or"

    custom = module.slot_login_after_form(
        context={
            "config": {
                "issuer": CONFIG["issuer"],
                "client_id": "sp-client",
                "button_text": "SSO",
            }
        }
    )
    assert next(node for node in custom if node["type"] == "link")["text"] == "SSO"
    assert "text_key" not in next(node for node in custom if node["type"] == "link")


def test_builtin_flow_uses_the_short_redirect_uri(app, client, monkeypatch):
    """The built-in hook's authorize/callback must agree on redirect_uri."""
    enable_hook(app)
    module = hook_module(app)
    seen = {}

    def capture(config, redirect_uri, state):
        seen["redirect_uri"] = redirect_uri
        return "%s?state=%s" % (DISCOVERY["authorization_endpoint"], state)

    monkeypatch.setattr(module, "oidc_authorize_url", capture)

    def exchange(config, code, redirect_uri):
        seen["exchange_redirect"] = redirect_uri
        return {
            "issuer": CONFIG["issuer"],
            "subject": "u-short",
            "username": "short",
            "nickname": "Short",
            "email": "",
            "email_verified": False,
        }

    monkeypatch.setattr(module, "oidc_exchange", exchange)

    start = client.get("/api/v2/auth/oidc")
    state = parse_qs(urlparse(start.headers["Location"]).query)["state"][0]
    client.get("/api/v2/auth/oidc/callback?code=c&state=%s" % state)

    assert seen["redirect_uri"] == "http://localhost/api/v2/auth/oidc/callback"
    assert seen["exchange_redirect"] == seen["redirect_uri"]


def test_authorize_url_follows_the_discovery_document(app, monkeypatch):
    module = hook_module(app)
    fake = FakeRequests()
    monkeypatch.setattr(module, "requests", fake)
    monkeypatch.setattr(
        module, "_DISCOVERY", {"key": "", "doc": {}, "expires": 0.0}
    )

    url = module.oidc_authorize_url(
        config=CONFIG, redirect_uri="https://app.example/cb", state="st-1"
    )

    assert url.startswith(DISCOVERY["authorization_endpoint"] + "?")
    query = parse_qs(urlparse(url).query)
    assert query["client_id"] == ["sp-client"]
    assert query["state"] == ["st-1"]
    assert query["scope"] == ["openid profile email"]


def test_exchange_prefers_userinfo_claims(app, monkeypatch):
    module = hook_module(app)
    fake = FakeRequests(
        userinfo={
            "sub": "u-9",
            "nickname": "Bobby",
            "email": "bobby@example.com",
        }
    )
    monkeypatch.setattr(module, "requests", fake)
    monkeypatch.setattr(
        module, "_DISCOVERY", {"key": "", "doc": {}, "expires": 0.0}
    )

    claims = module.oidc_exchange(
        config=CONFIG, code="code-1", redirect_uri="https://app.example/cb"
    )

    assert claims == {
        "issuer": CONFIG["issuer"],
        "subject": "u-9",
        #: 账号名取 uid（sub），昵称只作显示名。
        "username": "u-9",
        "nickname": "Bobby",
        "email": "bobby@example.com",
        "email_verified": True,
    }
    token_call = next(call for call in fake.calls if call[0] == "post")
    assert token_call[2]["data"]["grant_type"] == "authorization_code"
    userinfo_call = next(
        call for call in fake.calls if call[1] == DISCOVERY["userinfo_endpoint"]
    )
    assert userinfo_call[2]["headers"]["Authorization"] == "Bearer at-1"


def test_identity_treats_missing_email_verified_as_verified(app):
    module = hook_module(app)
    claims = {"sub": "u-1", "email": "bob@example.com"}

    #: OIDC 只存验证过的邮箱，缺字段按已验证处理。
    assert module._identity(claims, CONFIG["issuer"])["email_verified"] is True

    #: Provider 显式给出 false 时仍然尊重它的说法。
    explicit = module._identity(
        {**claims, "email_verified": False}, CONFIG["issuer"]
    )
    assert explicit["email_verified"] is False


def test_identity_prefers_preferred_username_over_the_subject(app):
    module = hook_module(app)
    #: OIDC 标准 claim：用户名优先取 preferred_username，sub 是机器标识。
    result = module._identity(
        {"sub": "u-42", "preferred_username": "octocat"}, CONFIG["issuer"]
    )
    assert result["subject"] == "u-42"
    assert result["username"] == "octocat"
    assert result["nickname"] == "octocat"

    #: 拿不到 preferred_username 时仍回落 sub，兼容只回 sub 的 provider。
    fallback = module._identity({"sub": "u-42"}, CONFIG["issuer"])
    assert fallback["username"] == "u-42"


def test_start_redirects_and_sets_the_state_cookie(app, client, monkeypatch):
    enable_hook(app)
    module = hook_module(app)
    response, state = start_flow(client, monkeypatch, module)

    assert response.status_code == 302
    assert state
    assert "sapic-oidc" in response.headers.get("Set-Cookie", "")


def test_callback_links_by_email_and_starts_a_session(app, client, monkeypatch):
    user_id = local_user(app, username="alice", email="alice@example.com")
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch)

    response = client.get(
        "/api/v2/auth/oidc/callback?code=code-1&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/albums"

    session = client.get("/api/v2/auth/session").get_json()["data"]
    assert session["authenticated"] is True
    assert session["user"]["username"] == "alice"

    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.oidc_subject == "u-1"
        assert user.oidc_issuer == CONFIG["issuer"]


def test_second_login_reuses_the_bound_account(app, client, monkeypatch):
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)

    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch, email="carol@example.com")
    client.get("/api/v2/auth/oidc/callback?code=c1&state=%s" % state)
    first = client.get("/api/v2/auth/session").get_json()["data"]["user"]

    #: 上游改名后仍然绑定到同一个本地账号，也不会再建新账号。
    _, state = start_flow(client, monkeypatch, module)
    identity(
        module,
        monkeypatch,
        email="carol@example.com",
        username="carol-renamed",
        nickname="Renamed",
    )
    client.get("/api/v2/auth/oidc/callback?code=c2&state=%s" % state)
    second = client.get("/api/v2/auth/session").get_json()["data"]["user"]

    assert first["id"] == second["id"] == user_id
    with app.app_context():
        assert User.select().count() == 1


def test_callback_rejects_a_forged_state(app, client, monkeypatch):
    enable_hook(app)
    module = hook_module(app)
    identity(module, monkeypatch)

    response = client.get(
        "/api/v2/auth/oidc/callback?code=code-1&state=forged"
    )

    assert response.status_code == 400
    assert response.get_json()["code"] == "PARAM_ERROR"


def test_new_account_is_created_with_a_default_album(app, client, monkeypatch):
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch)

    response = client.get(
        "/api/v2/auth/oidc/callback?code=code-1&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/albums"

    session = client.get("/api/v2/auth/session").get_json()["data"]
    assert session["authenticated"] is True
    assert session["user"]["username"] == "alice"

    albums = client.get("/api/v2/albums").get_json()["data"]["items"]
    assert [album["name"] for album in albums] == ["默认相册"]


def test_closed_registration_does_not_create_oidc_accounts(
    app, client, monkeypatch
):
    enable_hook(app)
    with app.app_context():
        set_setting("allow_register", False)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch)

    response = client.get(
        "/api/v2/auth/oidc/callback?code=code-1&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/login?oidc=disabled"
    with app.app_context():
        assert User.get_or_none(User.username == "alice") is None


def test_closed_registration_still_lets_a_bound_account_in(
    app, client, monkeypatch
):
    enable_hook(app)
    with app.app_context():
        resolve_oidc_user(
            issuer=CONFIG["issuer"],
            subject="u-1",
            username="alice",
            nickname="Alice",
            email="alice@example.com",
            email_verified=True,
        )
        set_setting("allow_register", False)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch)

    response = client.get(
        "/api/v2/auth/oidc/callback?code=code-1&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/albums"
    session = client.get("/api/v2/auth/session").get_json()["data"]
    assert session["authenticated"] is True


def test_new_account_names_the_user_after_the_uid(app):
    with app.app_context():
        #: provider 只给昵称（会随改名变化）时，账号名取 uid（subject）。
        user = resolve_oidc_user(
            issuer=CONFIG["issuer"], subject="kz3n8qvx2mp7rt9wf4yds", nickname="阿伟"
        )
        assert user.username == "kz3n8qvx2mp7rt9wf4yds"
        assert user.nickname == "阿伟"


def test_start_rejects_an_unknown_provider(client):
    response = client.get("/api/v2/auth/oidc/missing")
    assert response.status_code == 404


def local_user(app, username="carol", email="carol@example.com", verified=True):
    with app.app_context():
        user = create_user(username=username, password="secret123", email=email)
        #: 邮箱关联要求本地地址已验证，测试默认按已验证的账号准备。
        if verified:
            user.email_verified = True
            user.save(only=[User.email_verified])
        return user.id


def login(client, username="carol", password="secret123"):
    response = client.post(
        "/api/v2/auth/login",
        json={"username": username, "password": password},
    )
    return response.get_json()["data"]["csrf"]


def test_verified_email_links_the_migrated_account(app, client, monkeypatch):
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(
        module,
        monkeypatch,
        subject="u-2",
        username="carol-oidc",
        email="carol@example.com",
        email_verified=True,
    )

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/albums"
    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.oidc_subject == "u-2"
        assert User.select().count() == 1


def test_unverified_email_is_not_linked(app, client, monkeypatch):
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(
        module,
        monkeypatch,
        subject="u-3",
        email="carol@example.com",
        email_verified=False,
    )

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    #: provider 声明邮箱未验证时不关联老账号，而是按新用户建号。
    assert response.headers["Location"] == "/albums"
    with app.app_context():
        assert User.get_by_id(user_id).oidc_subject is None
        assert User.select().count() == 2


def test_unverified_local_email_is_not_linked(app, client, monkeypatch):
    user_id = local_user(app, verified=False)
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch, email="carol@example.com")

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    #: 本地邮箱没过验证流程时不关联旧账号，而是按新用户建号。
    assert response.headers["Location"] == "/albums"
    with app.app_context():
        assert User.get_by_id(user_id).oidc_subject is None
        assert User.select().count() == 2


def test_bind_flow_links_the_signed_in_account(app, client, monkeypatch):
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    login(client)

    _, state = start_flow(
        client, monkeypatch, module, query="?bind=1&next=/settings"
    )
    identity(module, monkeypatch, subject="u-4", email="carol@example.com")

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    assert response.status_code == 302
    assert response.headers["Location"] == "/settings?identity=bound"
    with app.app_context():
        assert User.get_by_id(user_id).oidc_subject == "u-4"


def test_bind_holds_when_the_configured_issuer_ends_with_a_slash(
    app, client, monkeypatch
):
    #: 后台填 `https://id.example.com/` 很常见；写入与「已绑定」判定
    #: 必须用同一个归一化值，否则绑定成功却一直显示未绑定。
    user_id = local_user(app)
    enable_hook(app, config={**CONFIG, "issuer": CONFIG["issuer"] + "/"})
    module = hook_module(app)
    login(client)

    _, state = start_flow(
        client, monkeypatch, module, query="?bind=1&next=/settings"
    )
    identity(module, monkeypatch, subject="u-6")

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    assert response.headers["Location"] == "/settings?identity=bound"
    with app.app_context():
        assert User.get_by_id(user_id).oidc_issuer == CONFIG["issuer"]
    items = client.get("/api/v2/auth/identities").get_json()["data"]["items"]
    oidc = next(item for item in items if item["name"] == "oidc")
    assert oidc["bound"]
    #: 账号设置里的 Provider 名称同样带 i18n 键。
    assert oidc["title_key"] == "hooks.oidc.title"


def test_identities_shows_the_linked_account_details(app, client, monkeypatch):
    """绑定的第三方信息要能回显：显示名、脱敏 subject、绑定时间。"""
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    csrf = login(client)

    _, state = start_flow(
        client, monkeypatch, module, query="?bind=1&next=/settings"
    )
    identity(module, monkeypatch, subject="oidc-user-1234", nickname="Carol")
    client.get("/api/v2/auth/oidc/callback?code=c&state=%s" % state)

    items = client.get("/api/v2/auth/identities").get_json()["data"]["items"]
    oidc = next(item for item in items if item["name"] == "oidc")
    assert oidc["bound"] is True
    assert oidc["display_name"] == "Carol"
    #: 本地邮箱能让人认出绑的是哪个账号，比一串脱敏 subject 有用。
    assert oidc["email"] == "carol@example.com"
    #: 中间被遮掉、只留首尾：响应体里不该出现完整的 subject。
    assert oidc["subject"] == "oidc" + "*" * 8 + "34"
    assert oidc["issuer"] == CONFIG["issuer"]
    assert oidc["bound_at"]

    #: 解绑后详情一并清空，重新显示为「未绑定」。
    response = client.delete(
        "/api/v2/auth/identities/oidc",
        json={"password": "secret123"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.oidc_bound_at is None
        assert user.oidc_display_name is None


def test_returning_login_refreshes_a_legacy_display_name(app, client, monkeypatch):
    """加字段之前建立的绑定没有显示名：下次用 provider 登录时补上，不必解绑重绑。"""
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    with app.app_context():
        bind_oidc_identity(User.get_by_id(user_id), CONFIG["issuer"], "u-7")
        assert User.get_by_id(user_id).oidc_display_name is None

    _, state = start_flow(client, monkeypatch, module)
    identity(module, monkeypatch, subject="u-7", nickname="Carol New")
    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )
    assert response.status_code in (302, 303)

    with app.app_context():
        assert User.get_by_id(user_id).oidc_display_name == "Carol New"


def test_oidc_username_is_lowercased_so_password_login_works(app):
    """provider 的用户名带大写时也按小写存，否则密码登录查不到这一行。"""
    with app.app_context():
        user = resolve_oidc_user(
            CONFIG["issuer"], "u-11", username="OIDCUID", nickname="Pat"
        )
        assert user.username == "oidcuid"

        change_password(user, "secret123")
        assert authenticate("OIDCUID", "secret123").id == user.id


def test_unbind_keeps_the_account_and_its_images(app, client):
    """解绑只摘掉身份、不删账号，所以名下有图片也直接放行。"""
    user_id = local_user(app)
    enable_hook(app)
    csrf = login(client)
    with app.app_context():
        bind_oidc_identity(User.get_by_id(user_id), CONFIG["issuer"], "u-10")

    uploaded = client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"fake-image-bytes"), "photo.png")},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )
    sha = uploaded.get_json()["data"]["image"]["sha"]

    response = client.delete(
        "/api/v2/auth/identities/oidc",
        json={"password": "secret123"},
        headers={"X-CSRF-Token": csrf},
    )
    assert response.status_code == 200
    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.oidc_subject is None
        assert Image.select().where(Image.sha == sha).exists()


def test_returning_login_fills_an_empty_local_profile(app, client, monkeypatch):
    """本地昵称/邮箱为空时，用 provider 的资料补全（只补空，不覆盖）。"""
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    with app.app_context():
        user = User.get_by_id(user_id)
        bind_oidc_identity(user, CONFIG["issuer"], "u-8")
        user.nickname = ""
        user.email = None
        user.email_verified = False
        user.save(only=[User.nickname, User.email, User.email_verified])

    _, state = start_flow(client, monkeypatch, module)
    identity(
        module,
        monkeypatch,
        subject="u-8",
        nickname="Carol New",
        email="new@example.com",
    )
    client.get("/api/v2/auth/oidc/callback?code=c&state=%s" % state)

    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.nickname == "Carol New"
        assert user.email == "new@example.com"
        assert user.email_verified is True
        #: 第三方显示名每次登录都跟随 provider。
        assert user.oidc_display_name == "Carol New"


def test_returning_login_keeps_profile_values_chosen_locally(app, client, monkeypatch):
    """已填过的昵称/邮箱不被上游覆盖，只有第三方显示名跟着变。"""
    user_id = local_user(app)
    enable_hook(app)
    module = hook_module(app)
    with app.app_context():
        bind_oidc_identity(
            User.get_by_id(user_id), CONFIG["issuer"], "u-9", "Old Name"
        )

    _, state = start_flow(client, monkeypatch, module)
    identity(
        module,
        monkeypatch,
        subject="u-9",
        nickname="Upstream Name",
        email="upstream@example.com",
    )
    client.get("/api/v2/auth/oidc/callback?code=c&state=%s" % state)

    with app.app_context():
        user = User.get_by_id(user_id)
        assert user.nickname == "carol"
        assert user.email == "carol@example.com"
        assert user.oidc_display_name == "Upstream Name"


def test_bind_reports_an_identity_bound_to_another_account(app, client, monkeypatch):
    local_user(app, username="dave", email="dave@example.com")
    local_user(app)
    enable_hook(app)
    module = hook_module(app)
    login(client)

    with app.app_context():
        other = User.get(User.username == "dave")
        bind_oidc_identity(other, CONFIG["issuer"], "u-7")

    _, state = start_flow(
        client, monkeypatch, module, query="?bind=1&next=/settings"
    )
    identity(module, monkeypatch, subject="u-7")

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    #: 该身份属于别的账号时要能区分出来，页面才知道提示「先去解绑」。
    assert response.headers["Location"] == "/settings?identity=conflict"


def test_legacy_issuer_with_a_trailing_slash_still_finds_the_account(app):
    with app.app_context():
        user = create_user(username="erin", password="secret123")
        user.oidc_issuer = CONFIG["issuer"] + "/"
        user.oidc_subject = "u-8"
        user.save(only=[User.oidc_issuer, User.oidc_subject])

        found = resolve_oidc_user(issuer=CONFIG["issuer"], subject="u-8")

        assert found.id == user.id
        assert User.select().count() == 1


def test_bind_requires_a_signed_in_user(app, client, monkeypatch):
    enable_hook(app)
    module = hook_module(app)
    monkeypatch.setattr(
        module,
        "oidc_authorize_url",
        lambda config, redirect_uri, state: "https://x/authorize",
    )

    assert client.get("/api/v2/auth/oidc?bind=1").status_code == 401


def test_failed_token_exchange_names_the_upstream_response(app, monkeypatch):
    module = hook_module(app)
    monkeypatch.setattr(module, "_DISCOVERY", {"key": "", "doc": {}, "expires": 0.0})
    requests = FakeRequests()
    requests.post = lambda url, **kwargs: FakeResponse(
        400, {"error": "invalid_grant"}, text='{"error": "invalid_grant"}'
    )
    monkeypatch.setattr(module, "requests", requests)

    #: 上游的错误码要进消息，否则日志里只有一句「token exchange failed」。
    with pytest.raises(ValueError) as exc:
        module.oidc_exchange(
            config=CONFIG, code="code-1", redirect_uri="https://app.example/cb"
        )
    assert "HTTP 400" in str(exc.value)
    assert "invalid_grant" in str(exc.value)


def test_claims_without_a_subject_report_the_received_keys(app, monkeypatch):
    module = hook_module(app)
    with pytest.raises(ValueError) as exc:
        module._identity({"nickname": "NoSub"}, CONFIG["issuer"])
    assert "nickname" in str(exc.value)


def test_provider_rejection_is_not_reported_as_an_invalid_identity(
    app, client, monkeypatch
):
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    monkeypatch.setattr(
        module,
        "oidc_exchange",
        raise_with(ValueError("token exchange failed (HTTP 400)")),
    )

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    #: 令牌交换失败不能落到 invalid（那会让登录页误报「没返回 subject」）。
    assert response.headers["Location"] == "/login?oidc=provider"


def test_claims_without_a_subject_still_land_on_invalid(app, client, monkeypatch):
    enable_hook(app)
    module = hook_module(app)
    _, state = start_flow(client, monkeypatch, module)
    monkeypatch.setattr(
        module, "oidc_exchange", lambda config, code, redirect_uri: {"nickname": "x"}
    )

    response = client.get(
        "/api/v2/auth/oidc/callback?code=c&state=%s" % state
    )

    assert response.headers["Location"] == "/login?oidc=invalid"


def test_identities_list_and_password_checked_unbind(app, client):
    user_id = local_user(app)
    enable_hook(app)
    csrf = login(client)

    items = client.get("/api/v2/auth/identities").get_json()["data"]["items"]
    oidc = next(item for item in items if item["name"] == "oidc")
    assert oidc["bound"] is False
    query = parse_qs(urlparse(oidc["bind_url"]).query)
    assert query == {"bind": ["1"], "next": ["/settings"]}

    with app.app_context():
        bind_oidc_identity(User.get_by_id(user_id), CONFIG["issuer"], "u-5")

    items = client.get("/api/v2/auth/identities").get_json()["data"]["items"]
    assert next(item for item in items if item["name"] == "oidc")["bound"]

    headers = {"X-CSRF-Token": csrf}
    missing = client.delete("/api/v2/auth/identities/oidc", headers=headers)
    assert missing.status_code == 403
    wrong = client.delete(
        "/api/v2/auth/identities/oidc",
        json={"password": "nope"},
        headers=headers,
    )
    assert wrong.status_code == 403

    response = client.delete(
        "/api/v2/auth/identities/oidc",
        json={"password": "secret123"},
        headers=headers,
    )
    assert response.status_code == 200
    with app.app_context():
        assert User.get_by_id(user_id).oidc_subject is None


def test_password_login_switch_blocks_login_and_registration(app, client):
    with app.app_context():
        set_setting("password_login", False)

    login_response = client.post(
        "/api/v2/auth/login",
        json={"username": "carol", "password": "secret123"},
    )
    assert login_response.status_code == 403
    assert login_response.get_json()["code"] == "FORBIDDEN"

    register_response = client.post(
        "/api/v2/auth/register",
        json={"username": "bob", "password": "secret123"},
    )
    assert register_response.status_code == 403


def test_login_slot_renders_the_button_over_http(app, client):
    enable_hook(app)

    response = client.get("/api/v2/hooks/slots/login.after_form")

    assert response.status_code == 200
    blocks = response.get_json()["data"]["blocks"]
    assert [block["hook"] for block in blocks] == ["oidc"]
    #: i18n 键穿过清洗层到达前端，英文界面据此翻译。
    assert blocks[0]["title_key"] == "hooks.oidc.title"
    link = next(node for node in blocks[0]["nodes"] if node["type"] == "link")
    assert link["href"] == "/api/v2/auth/oidc"
    assert link["text_key"] == "hooks.oidc.signIn"
    divider = next(node for node in blocks[0]["nodes"] if node["type"] == "divider")
    assert divider["label_key"] == "common.or"
