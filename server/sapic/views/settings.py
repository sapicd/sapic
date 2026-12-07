# -*- coding: utf-8 -*-
"""Site settings API (admin only)."""

from __future__ import annotations

from flask import Blueprint, g, request

from ..basis.common import as_bool
from ..basis.errors import ApiError, ErrorCode
from ..libs import release
from ..libs.access import clean_mode, validate_ip_list
from ..libs.auth import admin_required
from ..libs.mail import SMTP_DEFAULTS, mail_ready, send_test_mail
from ..libs.ratelimit import forget_rate_limit
from ..libs.settings import (
    DEFAULTS,
    LINK_MODES,
    UPLOAD_FILENAME_MODES,
    get_setting,
    link_mode,
    set_setting,
)
from ..libs.users import normalize_labels, normalize_username, validate_password
from ..models import StorageBackend
from ..models.storage import SYSTEM_SCOPES
from ..utils.common import parse_proxy_url
from ..utils.web import ok

bp = Blueprint("settings", __name__)

#: 前端把这个占位符原样回传时表示「密码没改」，服务端保留库里的旧值；
#: 读取设置时也用它替换真实密码，密钥永远不会出现在响应里。
SMTP_PASSWORD_MASK = "********"

#: 演示账号密码同理：读取时只回掩码，回传掩码表示不改。
DEMO_PASSWORD_MASK = "********"

_SMTP_FIELDS = {"host", "port", "user", "password", "from", "tls"}

#: Editable string settings.
_STR_KEYS = {
    "demo_rotate_username",
    "forbidden_username",
    "login_notice",
    "site_announcement",
    "site_background",
    "site_background_mobile",
    "site_description",
    "site_footer",
    "site_icp",
    "site_keywords",
    "site_logo",
    "site_name",
    "ua_block_keywords",
    "upload_allowed_ext",
    "upload_fetch_proxy",
    "upload_notice",
}

#: 代理地址长度上限，与其它字符串设置保持一致。
MAX_PROXY_LENGTH = 500

#: Integer settings and their inclusive bounds.
_INT_KEYS = {
    "upload_count_limit": (1, 100),
    "upload_image_max_size": (1, 1024),
    "upload_video_max_size": (1, 1024),
    #: 0 表示不启用（永久 / 不限制上限）。
    "image_expire_default_days": (0, 3650),
    "image_expire_max_days": (0, 3650),
    #: API 限速（次 / 分钟）；0 关闭。
    "api_rate_limit": (0, 6000),
    #: /raw 图片请求的独立限额；图片量级远大于 API，默认更宽。
    "raw_rate_limit": (0, 60000),
    #: 演示账号改密间隔（秒）：最短一分钟，最长一天。
    "demo_rotate_interval": (60, 86400),
    #: 演示账号清图间隔（秒）：最短一分钟，最长一年（默认按月）。
    "demo_purge_interval": (60, 31536000),
}

_BOOL_KEYS = {
    "allow_anonymous_upload",
    "allow_register",
    "allow_video",
    "demo_purge_enabled",
    "demo_rotate_enabled",
    "hotlink_allow_empty",
    "password_login",
    "plaza_enabled",
    "register_review",
    "review_auto_purge",
    "ua_allow_empty",
    "ua_control_enabled",
    "upload_enabled",
}

#: Enum settings and their accepted values.
_ENUM_KEYS = {
    "link_mode": LINK_MODES,
    "upload_filename_mode": UPLOAD_FILENAME_MODES,
}

_FLOAT_KEYS = {"site_background_opacity": (0.0, 1.0)}

#: Keys the admin UI may write; everything else in ``DEFAULTS`` is internal.
EDITABLE_KEYS = sorted(
    _STR_KEYS
    | set(_INT_KEYS)
    | _BOOL_KEYS
    | set(_FLOAT_KEYS)
    | set(_ENUM_KEYS)
    #: 密码不走 _STR_KEYS（掩码回传语义），但后台表单按这份白名单提交，漏掉就永远存不上。
    | {
        "ip_access_mode",
        "ip_access_list",
        "smtp",
        "demo_rotate_password",
        "label_backend_map",
        "label_upload_quota_map",
        "upload_backend_id",
        "upload_fetch_proxy_labels",
    }
)


def _smtp_payload() -> dict:
    """SMTP config with the password replaced by a mask."""
    config = dict(SMTP_DEFAULTS)
    config.update(get_setting("smtp", {}) or {})
    config["password"] = SMTP_PASSWORD_MASK if config.get("password") else ""
    return config


def _payload_of_settings() -> dict:
    items = {key: get_setting(key) for key in DEFAULTS}
    #: 历史库里可能存着两态时代的 ``raw``；统一回规范值，后台下拉才不会落空。
    items["link_mode"] = link_mode()
    items["smtp"] = _smtp_payload()
    if items.get("demo_rotate_password"):
        items["demo_rotate_password"] = DEMO_PASSWORD_MASK
    return {"items": items, "editable": EDITABLE_KEYS}


def _clean_proxy(value: str) -> str:
    """Accept ``http(s)://[user:pass@]host[:port]``; empty disables the proxy."""
    try:
        return parse_proxy_url(value)[:MAX_PROXY_LENGTH]
    except ValueError as exc:
        raise ApiError(
            "invalid upload_fetch_proxy: %s" % exc, ErrorCode.PARAM_ERROR
        ) from exc


def _clean_smtp(value) -> dict:
    """Normalise the SMTP block, keeping the stored password on mask echo."""
    if not isinstance(value, dict):
        raise ApiError("smtp must be an object", ErrorCode.PARAM_ERROR)
    unknown = set(value) - _SMTP_FIELDS
    if unknown:
        raise ApiError(
            "unknown smtp field: %s" % sorted(unknown)[0], ErrorCode.PARAM_ERROR
        )

    current = dict(get_setting("smtp", {}) or {})

    def pick(key: str, default):
        return value[key] if key in value else current.get(key, default)

    try:
        port = int(pick("port", 25))
    except (TypeError, ValueError) as exc:
        raise ApiError("smtp.port must be an integer", ErrorCode.PARAM_ERROR) from exc
    if not 1 <= port <= 65535:
        raise ApiError(
            "smtp.port must be between 1 and 65535", ErrorCode.PARAM_ERROR
        )

    tls = pick("tls", False)
    if not isinstance(tls, bool):
        raise ApiError("smtp.tls must be a boolean", ErrorCode.PARAM_ERROR)

    password = pick("password", "")
    password = "" if password is None else str(password)
    #: 掩码原样回传表示不改密码，否则前端每次保存都会把密钥清空。
    if password == SMTP_PASSWORD_MASK:
        password = str(current.get("password") or "")

    return {
        "host": str(pick("host", "") or "").strip()[:255],
        "port": port,
        "user": str(pick("user", "") or "").strip()[:255],
        "password": password[:255],
        "from": str(pick("from", SMTP_DEFAULTS["from"]) or "").strip()[:255],
        "tls": tls,
    }


#: 标签分流规则条数上限，避免后台表单被塞入超大对象。
MAX_LABEL_BACKEND_RULES = 64


def _clean_label_backend_map(value) -> dict:
    """Validate the ``tag -> backend id`` routing table.

    Only the row's existence and scope are checked here: a backend may be
    disabled (or its hook removed) later, and uploads must fail loudly at
    that point instead of silently falling back to the default backend.
    """
    if not isinstance(value, dict):
        raise ApiError("label_backend_map must be an object", ErrorCode.PARAM_ERROR)
    if len(value) > MAX_LABEL_BACKEND_RULES:
        raise ApiError("too many label backend rules", ErrorCode.PARAM_ERROR)
    cleaned = {}
    for raw_label, raw_id in value.items():
        if not isinstance(raw_label, str):
            raise ApiError("invalid label", ErrorCode.PARAM_ERROR)
        label = normalize_labels([raw_label])[0]
        if label in cleaned:
            raise ApiError("duplicate label: %s" % label, ErrorCode.PARAM_ERROR)
        if isinstance(raw_id, bool) or not isinstance(raw_id, int) or raw_id <= 0:
            raise ApiError("invalid backend id: %s" % label, ErrorCode.PARAM_ERROR)
        row = StorageBackend.get_or_none(StorageBackend.id == raw_id)
        if row is None or row.scope not in SYSTEM_SCOPES:
            raise ApiError("invalid backend: %s" % label, ErrorCode.PARAM_ERROR)
        cleaned[label] = raw_id
    return cleaned


#: 标签封顶规则条数上限，与标签分流一致。
MAX_LABEL_QUOTA_RULES = 64


def _clean_label_upload_quota_map(value) -> dict:
    """Validate the ``tag -> {bytes, count}`` upload cap table.

    ``bytes``/``count`` are each either ``None`` (that dimension is uncapped)
    or a positive integer; a rule with both unset is dropped. The label syntax
    reuses :func:`normalize_labels`, so it matches user tags everywhere else.
    """
    if not isinstance(value, dict):
        raise ApiError("label_upload_quota_map must be an object", ErrorCode.PARAM_ERROR)
    if len(value) > MAX_LABEL_QUOTA_RULES:
        raise ApiError("too many label quota rules", ErrorCode.PARAM_ERROR)
    cleaned = {}
    for raw_label, spec in value.items():
        if not isinstance(raw_label, str):
            raise ApiError("invalid label", ErrorCode.PARAM_ERROR)
        label = normalize_labels([raw_label])[0]
        if label in cleaned:
            raise ApiError("duplicate label: %s" % label, ErrorCode.PARAM_ERROR)
        if not isinstance(spec, dict):
            raise ApiError("label quota must be an object", ErrorCode.PARAM_ERROR)
        unknown = set(spec) - {"bytes", "count"}
        if unknown:
            raise ApiError(
                "unknown quota field: %s" % sorted(unknown)[0], ErrorCode.PARAM_ERROR
            )
        entry = {}
        for field_name in ("bytes", "count"):
            raw = spec.get(field_name)
            if raw is None or raw == "":
                entry[field_name] = None
                continue
            if isinstance(raw, bool) or not isinstance(raw, int) or raw <= 0:
                raise ApiError(
                    "invalid quota %s: %s" % (field_name, label), ErrorCode.PARAM_ERROR
                )
            entry[field_name] = raw
        if entry.get("bytes") is None and entry.get("count") is None:
            #: 两个维度都空等于没有这条规则，直接丢弃。
            continue
        cleaned[label] = entry
    return cleaned


def _clean_upload_backend_id(value):
    """Validate the single fallback backend; ``None`` clears the setting."""
    if value is None or value == "":
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
        raise ApiError("upload_backend_id must be a backend id", ErrorCode.PARAM_ERROR)
    row = StorageBackend.get_or_none(StorageBackend.id == value)
    if (
        row is None
        or row.scope not in SYSTEM_SCOPES
        or not row.enabled
    ):
        raise ApiError(
            "upload backend is unavailable", ErrorCode.PARAM_ERROR
        )
    return value


def _clean(key: str, value):
    """Validate one setting value, raising ``ApiError`` when out of contract."""
    if key == "label_backend_map":
        return _clean_label_backend_map(value)

    if key == "upload_fetch_proxy_labels":
        #: 空列表表示回到「只有管理员可用」；标签写法与用户标签共用一套规则。
        return normalize_labels(value)

    if key == "label_upload_quota_map":
        return _clean_label_upload_quota_map(value)

    if key == "upload_backend_id":
        return _clean_upload_backend_id(value)

    if key == "smtp":
        return _clean_smtp(value)

    if key == "demo_rotate_password":
        if not isinstance(value, str):
            raise ApiError(
                "demo_rotate_password must be a string", ErrorCode.PARAM_ERROR
            )
        value = value.strip()
        #: 掩码原样回传表示不改密码，否则前端每次保存都会把它清空。
        if value == DEMO_PASSWORD_MASK:
            return str(get_setting("demo_rotate_password") or "")
        if not value:
            return ""
        return validate_password(value)[:128]

    if key in _ENUM_KEYS:
        text = str(value or "").strip().lower()
        allowed = _ENUM_KEYS[key]
        if text not in allowed:
            raise ApiError(
                "%s must be one of %s" % (key, ", ".join(allowed)),
                ErrorCode.PARAM_ERROR,
            )
        return text

    if key == "ip_access_mode":
        return clean_mode(value)

    if key == "ip_access_list":
        if not isinstance(value, str):
            raise ApiError("ip_access_list must be a string", ErrorCode.PARAM_ERROR)
        return validate_ip_list(value)

    if key in _STR_KEYS:
        if not isinstance(value, str):
            raise ApiError("%s must be a string" % key, ErrorCode.PARAM_ERROR)
        if key == "upload_fetch_proxy":
            return _clean_proxy(value)
        if key == "demo_rotate_username":
            return normalize_username(value)
        return value.strip()[:500]

    if key in _INT_KEYS:
        low, high = _INT_KEYS[key]
        try:
            number = int(value)
        except (TypeError, ValueError) as exc:
            raise ApiError(
                "%s must be an integer" % key, ErrorCode.PARAM_ERROR
            ) from exc
        if not low <= number <= high:
            raise ApiError(
                "%s must be between %d and %d" % (key, low, high),
                ErrorCode.PARAM_ERROR,
            )
        return number

    if key in _BOOL_KEYS:
        if not isinstance(value, bool):
            raise ApiError("%s must be a boolean" % key, ErrorCode.PARAM_ERROR)
        return value

    if key in _FLOAT_KEYS:
        low, high = _FLOAT_KEYS[key]
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ApiError(
                "%s must be a number" % key, ErrorCode.PARAM_ERROR
            ) from exc
        if not low <= number <= high:
            raise ApiError(
                "%s must be between %s and %s" % (key, low, high),
                ErrorCode.PARAM_ERROR,
            )
        return number

    raise ApiError("unknown setting: %s" % key, ErrorCode.PARAM_ERROR)


@bp.get("/settings")
@admin_required
def read_settings():
    return ok(_payload_of_settings())


@bp.put("/settings")
@admin_required
def write_settings():
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        raise ApiError("settings must be a JSON object", ErrorCode.PARAM_ERROR)

    updated = {}
    for key, value in data.items():
        updated[key] = _clean(key, value)
    for key, value in updated.items():
        set_setting(key, value)
    #: 当前 worker 立即生效；其它 worker 最多等 CONFIG_TTL 秒（见 libs/ratelimit.py）。
    #: 改了限额就清空窗口，避免旧计数按新阈值误伤马上到来的请求。
    forget_rate_limit(
        reset=bool({"api_rate_limit", "raw_rate_limit"} & set(updated))
    )
    return ok(_payload_of_settings())


@bp.get("/settings/version")
@admin_required
def check_version():
    """Current version against the newest release; ``?refresh=1`` skips the cache."""
    return ok(release.release_info(refresh=as_bool(request.args.get("refresh"))))


@bp.post("/settings/smtp/test")
@admin_required
def test_smtp():
    """Send a probe mail so the operator can verify the mail transport.

    The path still says ``smtp`` for compatibility, but delivery follows
    :func:`sapic.libs.mail.mail_ready`: a configured ``mail`` hook wins, SMTP is
    the transport only when no hook takes over.
    """
    data = request.get_json(silent=True) or {}
    to = str(data.get("to") or "").strip() or (getattr(g.user, "email", "") or "")
    if not to:
        raise ApiError("email is required", ErrorCode.PARAM_ERROR)
    if not mail_ready():
        raise ApiError(
            "mail service is not configured", ErrorCode.SERVICE_UNAVAILABLE, 503
        )
    send_test_mail(to)
    return ok({"sent": True, "to": to})
