# -*- coding: utf-8 -*-
"""Authentication primitives: signed-cookie sessions, PATs and CSRF.

Login state lives in a signed cookie (itsdangerous, salt
``SESSION_COOKIE_SALT``) carrying ``{uid, sv, csrf, sid}``. ``sv`` snapshots
``User.session_version``, so bumping it revokes every session; ``sid`` points at
a ``user_sessions`` row, which lets the account page list devices and revoke a
single one without touching the others.
"""

from __future__ import annotations

import hmac
import secrets
from functools import wraps
from hashlib import sha256

from flask import current_app, g, request

from ..basis.errors import ApiError, ErrorCode
from ..basis.vars import SESSION_COOKIE_NAME
from ..models import ApiToken, User, UserSession
from ..models.base import now
from ..models.user import STATUS_NORMAL, STATUS_PENDING
from ..utils.web import (
    clear_cookie_state,
    get_client_ip,
    get_cookie_state,
    set_cookie_state,
)
from .ua import parse_user_agent

TOKEN_PREFIX = "sp_"
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")

#: Personal access token scopes. ``read`` covers safe methods, ``upload`` the
#: upload endpoint, ``write`` every other mutation and ``admin`` the admin API,
#: so a token can never do more than it was issued for.
SCOPE_READ = "read"
SCOPE_UPLOAD = "upload"
SCOPE_WRITE = "write"
SCOPE_ADMIN = "admin"
PAT_SCOPES = (SCOPE_READ, SCOPE_UPLOAD, SCOPE_WRITE, SCOPE_ADMIN)
DEFAULT_PAT_SCOPES = (SCOPE_READ, SCOPE_UPLOAD, SCOPE_WRITE)

#: Endpoint → scopes accepted for a ``?token=`` credential. Some clients cannot
#: set request headers: userscript installers need ``upload``, while ``<img>``
#: tags and Markdown embeds need ``read`` so a PAT can open private images on
#: ``/raw``. ``write``/``admin`` are never allowed there. Every other endpoint
#: is header/session only.
QUERY_TOKEN_SCOPES: dict[str, tuple[str, ...]] = {
    "userscript.script": (SCOPE_UPLOAD,),
    "public.image": (SCOPE_READ,),
}

#: Token authentication rewrites ``last_used_at``; throttling keeps a polling
#: client from turning every request into a write.
TOUCH_INTERVAL = 60

#: Session rows refresh ``last_seen_at`` at most once per minute.
SESSION_TOUCH_INTERVAL = 60


def hash_token(token: str) -> str:
    return sha256(token.encode("utf-8")).hexdigest()


def generate_token() -> str:
    return TOKEN_PREFIX + secrets.token_urlsafe(32)


def _session_ttl() -> int:
    return int(current_app.config.get("SESSION_TTL") or 7 * 24 * 3600)


def _create_session(user: User) -> str:
    sid = secrets.token_urlsafe(32)
    UserSession.create(
        user=user,
        sid=sid,
        ip=get_client_ip(),
        user_agent=(request.headers.get("User-Agent") or "")[:255],
        created_at=now(),
        last_seen_at=now(),
    )
    return sid


def login_user(user: User) -> str:
    """Start a cookie session and return the CSRF token.

    The cookie itself is attached to the outgoing response by the
    ``after_request`` hook registered in :func:`init_app`.
    """
    csrf = secrets.token_urlsafe(32)
    g.login_state = {
        "uid": user.id,
        "sv": int(user.session_version or 0),
        "csrf": csrf,
        "sid": _create_session(user),
    }
    return csrf


def logout_user() -> None:
    """Drop the login-state cookie and its session row."""
    sid = current_session_id()
    if sid:
        UserSession.delete().where(UserSession.sid == sid).execute()
    g.login_state = None
    g.login_state_cleared = True


def current_user() -> User | None:
    return getattr(g, "user", None)


def current_csrf() -> str:
    return getattr(g, "csrf", "") or ""


def current_token() -> str:
    """Plaintext of the PAT that authenticated this request, if any."""
    return getattr(g, "auth_token", "") or ""


def current_token_row() -> ApiToken | None:
    """The ``api_tokens`` row behind this request, when a PAT authenticated it."""
    return getattr(g, "token_row", None)


def current_session_id() -> str:
    return str(getattr(g, "session_id", "") or "")


def list_sessions(user: User) -> list[dict]:
    """Active cookie sessions, most recently seen first."""
    rows = UserSession.select().where(UserSession.user == user).order_by(
        UserSession.last_seen_at.desc(), UserSession.id.desc()
    )
    current = current_session_id()
    return [
        {
            "id": row.id,
            "ip": row.ip,
            "user_agent": row.user_agent,
            "device": parse_user_agent(row.user_agent),
            "created_at": row.created_at,
            "last_seen_at": row.last_seen_at,
            "current": row.sid == current,
        }
        for row in rows
    ]


def revoke_sessions(user: User, session_id: int = 0, others: bool = False) -> int:
    """Revoke one session or every session except the current device."""
    query = UserSession.delete().where(UserSession.user == user)
    if others:
        query = query.where(UserSession.sid != current_session_id())
    elif session_id:
        query = query.where(UserSession.id == session_id)
    return query.execute()


def revoke_all_sessions(user: User) -> int:
    return UserSession.delete().where(UserSession.user == user).execute()


def _query_token() -> str:
    """``?token=`` is accepted only where a client cannot send headers."""
    if request.method not in SAFE_METHODS:
        return ""
    if request.endpoint not in QUERY_TOKEN_SCOPES:
        return ""
    return (request.args.get("token") or "").strip()


def resolve_pat(token: str) -> tuple[User, list[str], ApiToken] | None:
    """Resolve a personal access token to its owner, scope list and row.

    The row is returned so callers can read token-level preferences (e.g. the
    default album) without hashing the token a second time.
    """
    row = ApiToken.get_or_none(ApiToken.token_hash == hash_token(token))
    if row is None or row.revoked_at is not None:
        return None
    if row.expires_at is not None and row.expires_at <= now():
        return None
    user = row.owner
    #: 已拒绝/已禁用的账号一律不放行；待审核仍可登录（只是不能上传）。
    if user is None or user.status not in (STATUS_NORMAL, STATUS_PENDING):
        return None
    moment = now()
    if row.last_used_at is None or moment - int(row.last_used_at) >= TOUCH_INTERVAL:
        #: Best effort, never fail the request because of statistics.
        try:
            ApiToken.update(last_used_at=moment).where(
                ApiToken.id == row.id
            ).execute()
        except Exception:
            pass
    return user, row.scope_list, row


def _load_current_user() -> None:
    g.user = None
    g.auth_type = None
    g.token_scopes = []
    g.token_row = None
    g.auth_token = ""
    g.csrf = ""
    g.session_id = ""
    g.login_state = None
    g.login_state_cleared = False

    auth = request.headers.get("Authorization", "")
    if auth.lower().startswith("bearer "):
        token = auth[7:].strip()
        resolved = resolve_pat(token)
        if resolved is not None:
            g.user, g.token_scopes, g.token_row = resolved
            g.auth_type = "token"
            g.auth_token = token
            return

    token = _query_token()
    if token:
        resolved = resolve_pat(token)
        allowed = QUERY_TOKEN_SCOPES.get(request.endpoint or "", ())
        #: URL 里的令牌按端点限定 scope，宽权限令牌不允许走 query。
        if resolved is not None and any(
            scope in allowed for scope in resolved[1]
        ):
            g.user, g.token_scopes, g.token_row = resolved
            g.auth_type = "token"
            g.auth_token = token
            return

    state = get_cookie_state(_session_ttl(), SESSION_COOKIE_NAME)
    if not isinstance(state, dict):
        return

    try:
        uid = int(state["uid"])
        version = int(state.get("sv", -1))
    except (KeyError, TypeError, ValueError):
        g.login_state_cleared = True
        return

    user = User.get_or_none(User.id == uid)
    if user is None or user.status not in (STATUS_NORMAL, STATUS_PENDING):
        #: 停用、已拒绝的账号都不再持有有效会话；待审核仍可登录（只是不能上传）。
        g.login_state_cleared = True
        return
    if int(user.session_version or 0) != version:
        #: Password changed or sessions revoked.
        g.login_state_cleared = True
        return

    sid = state.get("sid") or ""
    if sid:
        row = UserSession.get_or_none(
            (UserSession.sid == sid) & (UserSession.user == user)
        )
        if row is None:
            #: This device was revoked from another session.
            g.login_state_cleared = True
            return
        moment = now()
        if (
            row.last_seen_at is None
            or moment - int(row.last_seen_at) >= SESSION_TOUCH_INTERVAL
        ):
            #: Best effort, never fail a request just to refresh a timestamp.
            try:
                UserSession.update(last_seen_at=moment).where(
                    UserSession.id == row.id
                ).execute()
            except Exception:
                pass
    else:
        #: Cookies issued before session rows existed: register this device and
        #: write the upgraded state back with the outgoing response.
        g.login_state = {
            "uid": uid,
            "sv": int(user.session_version or 0),
            "csrf": state.get("csrf", ""),
            "sid": _create_session(user),
        }

    g.user = user
    g.auth_type = "session"
    g.session_id = sid
    g.csrf = state.get("csrf", "")


def csrf_valid() -> bool:
    """Whether the request carries the session's CSRF token."""
    token = request.headers.get("X-CSRF-Token") or request.form.get("_csrf", "")
    expected = current_csrf()
    if not token or not expected:
        return False
    return hmac.compare_digest(str(token), str(expected))


def _csrf_protect() -> None:
    if request.method in SAFE_METHODS:
        return
    if getattr(g, "auth_type", None) != "session":
        #: Bearer tokens are not vulnerable to CSRF.
        return
    if not csrf_valid():
        raise ApiError("invalid csrf token", ErrorCode.FORBIDDEN, 403)


def _save_login_state(response):
    """Write or clear the login-state cookie on the outgoing response."""
    state = getattr(g, "login_state", None)
    if isinstance(state, dict):
        return set_cookie_state(
            response, state, _session_ttl(), SESSION_COOKIE_NAME
        )
    if getattr(g, "login_state_cleared", False):
        return clear_cookie_state(response, SESSION_COOKIE_NAME)
    return response


def init_app(app) -> None:
    app.before_request(_load_current_user)
    app.before_request(_csrf_protect)
    app.after_request(_save_login_state)


def require_scope(scope: str) -> None:
    """Bearer tokens must carry ``scope``; cookie sessions are unrestricted."""
    if getattr(g, "auth_type", None) != "token":
        return
    if scope not in (getattr(g, "token_scopes", None) or []):
        raise ApiError(
            "token scope does not allow this action", ErrorCode.FORBIDDEN, 403
        )


def _method_scope() -> str:
    #: 默认按方法判定：安全方法要 read，其余要 write；特例在视图里显式声明。
    return SCOPE_READ if request.method in SAFE_METHODS else SCOPE_WRITE


def login_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        if not current_user():
            raise ApiError(
                "authentication required", ErrorCode.UNAUTHORIZED, 401
            )
        require_scope(_method_scope())
        return view(*args, **kwargs)

    return wrapper


def admin_required(view):
    @wraps(view)
    def wrapper(*args, **kwargs):
        user = current_user()
        if not user:
            raise ApiError(
                "authentication required", ErrorCode.UNAUTHORIZED, 401
            )
        if not user.is_admin:
            raise ApiError("admin permission required", ErrorCode.FORBIDDEN, 403)
        require_scope(SCOPE_ADMIN)
        return view(*args, **kwargs)

    return wrapper
