# -*- coding: utf-8 -*-
"""Storage backend resolution and driver invocation.

Each image lives on exactly one backend. Uploads pick that backend once, up
front, and write a single object; ``/raw`` then reads that same backend. The
choice is: a tag route (``label_backend_map``) when the user's tags match,
otherwise the administrator's default backend (``upload_backend_id``).

A *driver* (a hook module such as ``up2local``) only knows how to save, delete
and address one object. It never decides *where* an upload goes.
"""

from __future__ import annotations

import logging
import posixpath
from pathlib import Path

import requests
from flask import current_app
from peewee import IntegrityError

from ..basis.db import db
from ..basis.errors import ApiError, ErrorCode
from ..models import Image, StorageBackend, UploadTicket
from ..models.base import now
from ..models.image import STATUS_DELETED
from ..models.storage import (
    SCOPE_SYSTEM,
    STATE_FAILED,
    STATE_OK,
    SYSTEM_SCOPES,
    VISIBILITY_PRIVATE,
    VISIBILITY_PUBLIC,
)
from ..utils.common import effective_labels
from . import ext
from .hook import get_hook_manager
from .rawcache import invalidate as invalidate_raw_cache
from .settings import get_setting, set_setting

logger = logging.getLogger(__name__)

DEFAULT_BACKEND_NAME = "local"
#: Driver that keeps objects on the local filesystem: ``/raw`` streams the file
#: itself, so it needs no read address of its own.
LOCAL_DRIVER = "up2local"
#: Fallback priority; smaller wins.
DEFAULT_PRIORITY = 100
#: Priority step for a backend created automatically from a storage hook.
PRIORITY_STEP = 10
#: Lifetime of a temporary read address handed out by ``upimg_url``.
READ_URL_EXPIRES = 300
#: Images copied per batch by ``migrate_storage``; also the page size of the
#: id cursor, so one huge backend never loads its rows into memory at once.
MIGRATE_BATCH = 50
#: Failures quoted by the CLI before it stops collecting details.
MIGRATE_MAX_ERRORS = 200


def ensure_default_backend() -> StorageBackend:
    """Make sure a local backend exists so a fresh install can still upload."""
    row = StorageBackend.get_or_none(StorageBackend.name == DEFAULT_BACKEND_NAME)
    if row is not None:
        return row
    try:
        return StorageBackend.create(
            name=DEFAULT_BACKEND_NAME,
            hook_name="up2local",
            config={},
            scope=SCOPE_SYSTEM,
            visibility=VISIBILITY_PUBLIC,
            priority=DEFAULT_PRIORITY,
            enabled=True,
        )
    except IntegrityError:
        #: Another worker created it concurrently.
        return StorageBackend.get(StorageBackend.name == DEFAULT_BACKEND_NAME)


def _as_dict(row: StorageBackend) -> dict:
    return {
        "id": row.id,
        "name": row.name,
        "hook_name": row.hook_name,
        "config": dict(row.config or {}),
        "visibility": row.visibility,
        "priority": row.priority,
    }


def backend_row(image) -> StorageBackend | None:
    """The backend row an image was written to (``None`` for external links)."""
    backend_id = getattr(image, "backend_id", None)
    if backend_id is None:
        return None
    return StorageBackend.get_or_none(StorageBackend.id == backend_id)


def private_readable(hook_name: str) -> bool:
    """Whether a backend of ``hook_name`` can serve objects without a public URL.

    Local objects are streamed by ``/raw`` from disk; remote ones need the driver
    to hand out a temporary read address (``upimg_url``). Anything else can only
    be used as a public link, so it is refused as a ``private`` backend up front
    instead of failing on every read.
    """
    if hook_name == LOCAL_DRIVER:
        return True
    hook = get_hook_manager().get(hook_name)
    return bool(
        hook is not None
        and ext.VISIBILITY_PRIVATE in ext.visibility_modes(hook.module)
    )


def public_readable(hook_name: str) -> bool:
    """Whether a backend of ``hook_name`` may publish a direct link.

    Drivers with nothing but their own protocol endpoint (WebDAV, an intranet
    server) declare ``__visibility__ = "private"``: every read goes through
    ``/raw``, so a ``public`` row would only store an unusable URL.
    """
    hook = get_hook_manager().get(hook_name)
    return bool(
        hook is not None
        and ext.VISIBILITY_PUBLIC in ext.visibility_modes(hook.module)
    )


def default_visibility(hook_name: str) -> str:
    """Access mode a new backend row starts with (the first one the driver serves)."""
    hook = get_hook_manager().get(hook_name)
    if hook is None:
        return VISIBILITY_PUBLIC
    modes = ext.visibility_modes(hook.module)
    return modes[0] if modes else VISIBILITY_PUBLIC


def clean_visibility(value) -> str:
    """Normalise a backend ``visibility``; unknown values are a client error."""
    text = str(value or "").strip().lower()
    if not text:
        return VISIBILITY_PUBLIC
    if text not in (VISIBILITY_PUBLIC, VISIBILITY_PRIVATE):
        raise ApiError("invalid visibility", ErrorCode.PARAM_ERROR)
    return text


def _assert_visibility(hook_name: str, visibility: str) -> None:
    """Refuse an access mode the driver declared it cannot serve."""
    if visibility == VISIBILITY_PRIVATE:
        if not private_readable(hook_name):
            raise ApiError(
                "driver cannot read private objects: missing %s"
                % ext.DRIVER_READ_FUNC,
                ErrorCode.PARAM_ERROR,
            )
        return
    if not public_readable(hook_name):
        raise ApiError(
            "driver does not support public access: it has no direct link",
            ErrorCode.PARAM_ERROR,
        )


def public_src(image) -> str | None:
    """Direct link of the image, only when its backend is world-readable.

    A ``private`` backend stores the same URL, but the bucket rejects anonymous
    requests, so returning it would hand the browser a 403.
    """
    backend = backend_row(image)
    if backend is None:
        return None
    if (backend.visibility or VISIBILITY_PRIVATE) != VISIBILITY_PUBLIC:
        return None
    return image.object_url or None


def replica_link(image) -> str | None:
    """Copy-ready address of an image, ``None`` when it has no direct link.

    Prefers the URL the driver reported at upload time. Rows written before the
    backend got a ``domain`` have no URL at all, so fall back to
    ``domain/<object_key>`` — every shipped driver builds ``src`` exactly that
    way, which is what makes the guess safe.

    The fallback deliberately lives here rather than in :func:`public_src`: that
    one decides published ``src`` values, and silently swapping existing images
    from ``/raw/<sha>`` to a guessed CDN address could break links that work
    today. A private bucket has no anonymous address, so it gets ``None`` and the
    UI keeps serving it through ``/raw/<sha>``.
    """
    direct = public_src(image)
    if direct:
        return direct
    backend = backend_row(image)
    if backend is None:
        return None
    if (backend.visibility or VISIBILITY_PRIVATE) != VISIBILITY_PUBLIC:
        return None
    config = driver_backend(_as_dict(backend)).get("config") or {}
    domain = str(config.get("domain") or "").strip().rstrip("/")
    key = str(image.object_key or "").lstrip("/")
    if not domain or not key:
        return None
    return "%s/%s" % (domain, key)


def thumb_suffix(backend, is_video: bool = False) -> str:
    """Image-processing suffix the backend declares (``?imageView2/2/w/400``).

    The syntax belongs to the bucket or its CDN, so it is configured per backend
    and is only ever appended to a direct link. Videos use their own
    ``video_thumb_suffix`` (frame snapshot syntax differs from image resize).
    Whitespace and quotes are rejected: the value ends up inside an ``<img src>``
    attribute, and a broken suffix would silently turn every thumbnail into a
    404.
    """
    key = "video_thumb_suffix" if is_video else "thumb_suffix"
    config = (
        backend.get("config")
        if isinstance(backend, dict)
        else getattr(backend, "config", None)
    ) or {}
    text = str(config.get(key) or "").strip()
    if not text:
        return ""
    if any(char.isspace() for char in text) or any(
        char in text for char in "<>\"'"
    ):
        logger.warning("ignoring invalid %s: %r", key, text)
        return ""
    #: Qiniu/OSS start with ``?``, Upyun with ``!``; everything else is treated
    #: as a query string so a bare ``x-oss-process=...`` also works.
    if not text.startswith(("?", "!", "/")):
        text = "?" + text
    return text


def object_url(image, expires: int = READ_URL_EXPIRES) -> dict | None:
    """Ask the driver for a temporary read address of an image.

    Used by ``/raw`` for ``private`` backends: the driver signs the request (or
    returns the headers it needs, as Upyun does) and sapic relays the body, so
    the bucket stays closed and the address never reaches the browser. Returns
    ``{"url": ..., "headers": {...}}`` or ``None`` when the driver refuses.
    """
    backend = backend_row(image)
    if backend is None:
        return None
    results = get_hook_manager().call(
        ext.DRIVER_READ_FUNC,
        include=[backend.hook_name],
        sha=image.sha if image is not None else "",
        filename=image.filename if image is not None else "",
        save_result={
            "path": image.object_key,
            "size": image.size,
            "etag": image.etag,
        },
        backend=driver_backend(_as_dict(backend)),
        expires=expires,
    )
    if not results:
        return None
    result = results[0] or {}
    url = str(result.get("url") or "").strip()
    if result.get("code") != 0 or not url:
        logger.warning(
            "upimg_url of %s failed: %s",
            backend.hook_name,
            str(result.get("message") or result.get("msg") or "unknown error")[:200],
        )
        return None
    headers = result.get("headers")
    return {"url": url, "headers": dict(headers) if isinstance(headers, dict) else {}}


def upload_drivers() -> list[dict]:
    """Enabled hooks that can actually store objects, with their config fields."""
    manager = get_hook_manager()
    drivers = []
    for manifest in manager.manifests():
        if not manifest.get("enabled"):
            continue
        hook = manager.get(manifest["name"])
        #: 契约判断收敛在 libs.ext：声明 upload 但没实现 upimg_save 的插件
        #: 不能出现在后端下拉里，否则上传时才发现失败。
        if hook is None or not ext.is_driver(hook.module):
            continue
        drivers.append(manifest)
    return drivers


def _hook_defaults(manifest: dict) -> dict:
    """Hook-wide config values that a fresh backend row should inherit."""
    saved = get_setting("hooks_config", {}) or {}
    values = saved.get(manifest["name"]) if isinstance(saved, dict) else None
    if not isinstance(values, dict):
        return {}
    keys = {field["key"] for field in manifest.get("config_schema") or []}
    return {
        key: str(value).strip()
        for key, value in values.items()
        if key in keys and str(value).strip()
    }


def _unique_backend_name(base: str) -> str:
    candidate = (base or "backend")[:64]
    index = 1
    while StorageBackend.get_or_none(StorageBackend.name == candidate):
        index += 1
        suffix = "-%d" % index
        candidate = (base or "backend")[: 64 - len(suffix)] + suffix
    return candidate


def sync_backends() -> list[str]:
    """Give every enabled storage hook a backend row.

    Enabling a hook is the one switch an operator expects to be enough, so the
    row is provisioned here instead of asking them to insert it by hand.
    Credentials stay in the hook config (``hooks_config``) and are merged per
    call by :func:`driver_backend`, so a fresh row works immediately.
    """
    rows = {
        row.hook_name: row
        for row in StorageBackend.select().where(
            StorageBackend.scope.in_(SYSTEM_SCOPES)
        )
    }
    priorities = [row.priority for row in StorageBackend.select(StorageBackend.priority)]
    priority = max(priorities or [DEFAULT_PRIORITY - PRIORITY_STEP])
    created = []
    for manifest in upload_drivers():
        name = manifest["name"]
        defaults = _hook_defaults(manifest)
        existing = rows.get(name)
        if existing is not None:
            if defaults and not existing.config:
                existing.config = defaults
                existing.save(only=[StorageBackend.config])
            continue
        priority += PRIORITY_STEP
        try:
            StorageBackend.create(
                name=_unique_backend_name(name),
                hook_name=name,
                config=defaults,
                scope=SCOPE_SYSTEM,
                visibility=default_visibility(name),
                priority=priority,
                enabled=True,
            )
        except IntegrityError:  # pragma: no cover - concurrent boot
            continue
        created.append(name)
    #: 单副本后兜底后端由管理员显式选定；全新安装或删掉兜底后端之后，按旧的
    #: priority 规则自动选中一个，保证开箱即用、不留下上传即 503 的窗口。
    if not get_setting("upload_backend_id"):
        first = (
            StorageBackend.select()
            .where(
                StorageBackend.scope.in_(SYSTEM_SCOPES)
                & (StorageBackend.enabled == True)  # noqa: E712
            )
            .order_by(StorageBackend.priority, StorageBackend.id)
            .first()
        )
        if first is not None:
            set_setting("upload_backend_id", first.id)
    return created


def list_backend_rows() -> list[StorageBackend]:
    """System backend rows in priority order (the admin view's data source)."""
    sync_backends()
    return list(
        StorageBackend.select()
        .where(StorageBackend.scope.in_(SYSTEM_SCOPES))
        .order_by(StorageBackend.priority, StorageBackend.id)
    )


def enabled_backend_dicts() -> list[dict]:
    """Enabled system backends as driver-ready dicts, in priority order.

    Used by the v1 migration tool, which needs the same plain-dict shape that
    ``save_object`` / ``driver_backend`` accept without a request context.
    """
    sync_backends()
    rows = (
        StorageBackend.select()
        .where(
            StorageBackend.scope.in_(SYSTEM_SCOPES)
            & (StorageBackend.enabled == True)  # noqa: E712
        )
        .order_by(StorageBackend.priority, StorageBackend.id)
    )
    return [_as_dict(row) for row in rows]


def _image_count(row: StorageBackend) -> int:
    """Images still stored on this backend.

    Soft-deleted rows keep their ``backend_id`` but their object is already
    gone, so counting them would keep a drained backend locked forever.
    """
    return (
        Image.select()
        .where((Image.backend_id == row.id) & (Image.status != STATUS_DELETED))
        .count()
    )


def _required_missing(manifest: dict, config: dict) -> list[str]:
    """Labels of the required fields that ``config`` does not fill."""
    return [
        field.get("label") or field["key"]
        for field in manifest.get("config_schema") or []
        if field.get("required") and not config.get(field["key"])
    ]


def _assert_configured(manifest: dict, config: dict) -> None:
    missing = _required_missing(manifest, config)
    if missing:
        raise ApiError(
            "missing required config: %s" % ", ".join(missing),
            ErrorCode.PARAM_ERROR,
        )


def backend_payload(row: StorageBackend, default_id: int | None = None) -> dict:
    """Serialize a backend row for the admin UI."""
    manifest = get_hook_manager().manifest(row.hook_name) or {}
    config = dict(hook_config(row.hook_name) or {})
    config.update(dict(row.config or {}))
    payload = {
        "id": row.id,
        "name": row.name,
        "hook_name": row.hook_name,
        "title": manifest.get("title") or row.hook_name,
        "priority": row.priority,
        "enabled": bool(row.enabled),
        "scope": row.scope,
        "config": dict(row.config or {}),
        "visibility": row.visibility or VISIBILITY_PUBLIC,
        "private_readable": private_readable(row.hook_name),
        "public_readable": public_readable(row.hook_name),
        "images": _image_count(row),
        #: 该后端是否是「兜底上传存储」，前端据此高亮。
        "default": row.id == default_id,
        "configured": not _required_missing(manifest, config),
    }
    if manifest.get("title_key"):
        payload["title_key"] = manifest["title_key"]
    return payload


def _upload_manifest(hook_name: str) -> dict:
    """Validate that ``hook_name`` may back a storage row."""
    manager = get_hook_manager()
    manifest = manager.manifest(hook_name)
    if manifest is None:
        raise ApiError("hook not found: %s" % hook_name, ErrorCode.NOT_FOUND, 404)
    hook = manager.get(hook_name)
    if hook is None or not ext.is_driver(hook.module):
        missing = ext.missing_callables(hook.module, ext.DRIVER_FUNCS) if hook else []
        raise ApiError(
            "hook is not a storage driver%s"
            % (": missing %s" % missing[0] if missing else ""),
            ErrorCode.PARAM_ERROR,
        )
    if not manifest.get("enabled"):
        raise ApiError("hook is disabled", ErrorCode.CONFLICT, 409)
    return manifest


def clean_backend_config(manifest: dict, config) -> dict:
    """Keep only the fields the driver declares, as trimmed strings."""
    if config is None:
        return {}
    if not isinstance(config, dict):
        raise ApiError("config must be a JSON object", ErrorCode.PARAM_ERROR)
    fields = {field["key"] for field in manifest.get("config_schema") or []}
    unknown = sorted(set(config) - fields)
    if unknown:
        raise ApiError("unknown config key: %s" % unknown[0], ErrorCode.PARAM_ERROR)
    cleaned = {}
    for key, value in config.items():
        if isinstance(value, bool) or not isinstance(value, (str, int, float)):
            raise ApiError("%s must be a string" % key, ErrorCode.PARAM_ERROR)
        text = str(value).strip()
        if text:
            cleaned[key] = text
    return cleaned


def _clean_name(name) -> str:
    value = str(name or "").strip()[:64]
    if not value:
        raise ApiError("name is required", ErrorCode.PARAM_ERROR)
    return value


def _assert_name_free(name: str, row: StorageBackend | None = None) -> None:
    other = StorageBackend.get_or_none(StorageBackend.name == name)
    if other is not None and (row is None or other.id != row.id):
        raise ApiError("backend name already exists", ErrorCode.CONFLICT, 409)


def _other_enabled(row: StorageBackend) -> list[StorageBackend]:
    return [
        item
        for item in StorageBackend.select().where(
            StorageBackend.enabled == True  # noqa: E712
        )
        if item.id != row.id
    ]


def _guard_images(row: StorageBackend) -> None:
    """Refuse to disable a backend that still owns image bytes."""
    count = _image_count(row)
    if count:
        raise ApiError(
            "backend still holds %d images" % count, ErrorCode.CONFLICT, 409
        )


def _guard_last_enabled(row: StorageBackend) -> None:
    """Keep one writable target; removing it entirely means deleting the row."""
    if row.enabled and not _other_enabled(row):
        raise ApiError(
            "at least one backend must stay enabled", ErrorCode.CONFLICT, 409
        )


def create_backend(
    name: str = "",
    hook_name: str = "",
    config=None,
    priority: int | None = None,
    enabled: bool = True,
    visibility: str | None = None,
) -> StorageBackend:
    """Add one configured instance of a storage driver.

    ``visibility=None`` means "whatever the driver serves by default": drivers
    that can only be read through sapic start out ``private``.
    """
    manifest = _upload_manifest((hook_name or "").strip())
    if not str(visibility or "").strip():
        visibility = default_visibility(manifest["name"])
    visibility = clean_visibility(visibility)
    _assert_visibility(manifest["name"], visibility)
    cleaned = clean_backend_config(manifest, config)
    merged = _hook_defaults(manifest)
    merged.update(cleaned)
    _assert_configured(manifest, merged)
    if name:
        row_name = _clean_name(name)
        _assert_name_free(row_name)
    else:
        row_name = _unique_backend_name(manifest["name"])
    if priority is None:
        priorities = [
            row.priority for row in StorageBackend.select(StorageBackend.priority)
        ]
        priority = max(priorities or [DEFAULT_PRIORITY - PRIORITY_STEP]) + PRIORITY_STEP
    try:
        return StorageBackend.create(
            name=row_name,
            hook_name=manifest["name"],
            config=cleaned,
            scope=SCOPE_SYSTEM,
            visibility=visibility,
            priority=int(priority),
            enabled=bool(enabled),
        )
    except IntegrityError as exc:
        raise ApiError("backend name already exists", ErrorCode.CONFLICT, 409) from exc


def update_backend(
    row: StorageBackend, data: dict, guard_last_enabled: bool = True
) -> StorageBackend:
    """Rename, reorder, enable/disable or reconfigure one backend."""
    fields = []
    if "name" in data:
        name = _clean_name(data.get("name"))
        _assert_name_free(name, row)
        row.name = name
        fields.append(StorageBackend.name)
    if "priority" in data:
        try:
            row.priority = int(data.get("priority"))
        except (TypeError, ValueError) as exc:
            raise ApiError("invalid priority", ErrorCode.PARAM_ERROR) from exc
        fields.append(StorageBackend.priority)
    if "enabled" in data:
        enabled = data.get("enabled")
        if not isinstance(enabled, bool):
            raise ApiError("enabled must be a boolean", ErrorCode.PARAM_ERROR)
        if not enabled:
            _guard_images(row)
            if guard_last_enabled:
                _guard_last_enabled(row)
        row.enabled = enabled
        fields.append(StorageBackend.enabled)
    if "visibility" in data:
        visibility = clean_visibility(data.get("visibility"))
        _assert_visibility(row.hook_name, visibility)
        row.visibility = visibility
        fields.append(StorageBackend.visibility)
    if "config" in data:
        manifest = _upload_manifest(row.hook_name)
        cleaned = clean_backend_config(manifest, data.get("config"))
        merged = _hook_defaults(manifest)
        merged.update(dict(row.config or {}))
        merged.update(cleaned)
        _assert_configured(manifest, merged)
        row.config = cleaned
        fields.append(StorageBackend.config)
    if not fields:
        raise ApiError("nothing to update", ErrorCode.PARAM_ERROR)
    row.save(only=fields)
    return row


def delete_backend(row: StorageBackend) -> None:
    """Remove a backend row, refusing when it still holds images."""
    _guard_images(row)
    hook_name = row.hook_name
    UploadTicket.update(backend=None).where(UploadTicket.backend == row).execute()
    #: 若该后端被选为兜底上传存储，清掉设置避免悬空 id。
    if get_setting("upload_backend_id") == row.id:
        set_setting("upload_backend_id", None)
    row.delete_instance()

    remaining = StorageBackend.get_or_none(
        (StorageBackend.hook_name == hook_name)
        & StorageBackend.scope.in_(SYSTEM_SCOPES)
    )
    if remaining is None:
        states = dict(get_setting("hooks_state", {}) or {})
        states[hook_name] = False
        set_setting("hooks_state", states)
        get_hook_manager().reload()


def default_upload_backend_id() -> int | None:
    """The configured fallback backend for uploads (admin view)."""
    configured = get_setting("upload_backend_id")
    if configured:
        try:
            return int(configured)
        except (TypeError, ValueError):
            return None
    return None


def _label_backend_target(user, drivers: set[str]) -> dict | None:
    """Backend pinned by one of the user's tags, or ``None`` for the default.

    Routing is deliberately strict: ambiguous or unavailable targets fail the
    upload instead of quietly writing to the default backend. The reserved
    ``default`` tag matches untagged accounts.
    """
    if user is None:
        return None
    mapping = get_setting("label_backend_map") or {}
    if not isinstance(mapping, dict) or not mapping:
        return None
    labels = effective_labels(user.labels)
    hits = {
        value
        for label, value in mapping.items()
        if label in labels
        and isinstance(value, int)
        and not isinstance(value, bool)
    }
    if not hits:
        return None
    if len(hits) > 1:
        raise ApiError(
            "conflicting storage backends for user tags",
            ErrorCode.FORBIDDEN,
            403,
        )
    row = StorageBackend.get_or_none(StorageBackend.id == hits.pop())
    if (
        row is None
        or row.scope not in SYSTEM_SCOPES
        or not row.enabled
        or row.hook_name not in drivers
    ):
        raise ApiError(
            "assigned storage backend is unavailable",
            ErrorCode.SERVICE_UNAVAILABLE,
            503,
        )
    return _as_dict(row)


def resolve_upload_backend(user) -> dict:
    """Pick the single backend an upload writes to.

    A matching tag route wins; otherwise the administrator's explicitly
    configured fallback is used. An unavailable fallback fails the upload
    rather than silently writing elsewhere.
    """
    sync_backends()
    drivers = {manifest["name"] for manifest in upload_drivers()}
    target = _label_backend_target(user, drivers)
    if target is not None:
        return target
    configured = get_setting("upload_backend_id")
    row = None
    if configured:
        try:
            row = StorageBackend.get_or_none(StorageBackend.id == int(configured))
        except (TypeError, ValueError):
            row = None
    if (
        row is None
        or row.scope not in SYSTEM_SCOPES
        or not row.enabled
        or row.hook_name not in drivers
    ):
        raise ApiError(
            "default upload backend is unavailable",
            ErrorCode.SERVICE_UNAVAILABLE,
            503,
        )
    return _as_dict(row)


def hook_config(hook_name: str) -> dict:
    """Hook-wide defaults managed on the hooks page (site settings)."""
    saved = get_setting("hooks_config", {}) or {}
    if not isinstance(saved, dict):
        return {}
    data = saved.get(hook_name) or {}
    return dict(data) if isinstance(data, dict) else {}


def driver_backend(backend: dict) -> dict:
    """Merge hook defaults, per-backend config and runtime-only options."""
    data = dict(backend)
    hook_name = data.get("hook_name") or ""
    config = hook_config(hook_name)
    config.update(dict(data.get("config") or {}))
    if hook_name == LOCAL_DRIVER and not config.get("root"):
        config["root"] = current_app.config["STORAGE_DIR"]
    data["config"] = config
    return data


def save_object(
    backend: dict,
    sha: str,
    filename: str,
    stream: bytes,
    upload_path: str,
) -> dict:
    results = get_hook_manager().call(
        "upimg_save",
        include=[backend["hook_name"]],
        filename=filename,
        stream=stream,
        upload_path=upload_path,
        backend=driver_backend(backend),
    )
    if not results:
        return {"code": 1, "message": "no storage driver available"}
    return results[0]


def delete_object(image) -> bool:
    """Delete the single object an image owns on its backend."""
    backend = backend_row(image)
    if backend is None:
        return True
    return delete_object_from(image, backend)


def delete_object_from(
    image, backend: StorageBackend, object_key: str | None = None
) -> bool:
    """Delete one object on ``backend``; shared references keep the bytes.

    ``object_key`` defaults to the image's current key. Migration passes the
    source key explicitly, because the row may already point at the target.
    """
    key = (image.object_key or "") if object_key is None else object_key
    #: Content-hash names may put two images on one object of the same backend.
    #: Only the last reference may remove the bytes.
    if key and Image.select().where(
        (Image.backend_id == backend.id)
        & (Image.object_key == key)
        & (Image.id != image.id)
        & (Image.store_state == STATE_OK)
        & (Image.status != STATUS_DELETED)
    ).exists():
        return True
    runtime = driver_backend(_as_dict(backend))
    result = {
        "path": key,
        "size": image.size,
        "etag": image.etag,
    }
    results = get_hook_manager().call(
        "upimg_delete",
        include=[backend.hook_name],
        sha=image.sha,
        upload_path="",
        filename=image.filename,
        basedir=(runtime.get("config") or {}).get("root", ""),
        save_result=result,
        backend=runtime,
    )
    deleted = bool(results and results[0].get("code") == 0)
    if not deleted:
        detail = results[0].get("message") if results else "no storage driver"
        logger.warning(
            "delete %s on backend %s failed: %s",
            key,
            backend.name,
            detail,
        )
    return deleted


def local_path(image) -> Path | None:
    """Local filesystem path of an image, when its backend is ``up2local``."""
    backend = backend_row(image)
    if backend is None or backend.hook_name != LOCAL_DRIVER:
        return None
    config = driver_backend(_as_dict(backend)).get("config") or {}
    path = Path(config["root"]) / (image.object_key or "")
    return path if path.is_file() else None


def _read_bytes(url: str, headers: dict | None = None) -> bytes | None:
    """Fetch an object body in full; ``None`` on any transport error."""
    try:
        response = requests.get(url, headers=headers, timeout=60, stream=True)
        response.raise_for_status()
        chunks = []
        for chunk in response.iter_content(chunk_size=64 * 1024):
            if chunk:
                chunks.append(chunk)
        return b"".join(chunks)
    except Exception:
        logger.warning("read object failed", exc_info=True)
        return None


def read_object(image) -> bytes | None:
    """Bytes of an image: local file, public URL or signed private URL."""
    path = local_path(image)
    if path is not None:
        try:
            return path.read_bytes()
        except OSError:
            logger.warning("read local object %s failed", path, exc_info=True)
            return None
    direct = public_src(image)
    if direct is not None:
        return _read_bytes(direct)
    signed = object_url(image)
    if signed is not None:
        return _read_bytes(signed["url"], signed.get("headers"))
    return None


def resolve_backend_ref(ref) -> StorageBackend:
    """Resolve a CLI argument (numeric id or unique name) to a backend row."""
    text = str(ref or "").strip()
    if not text:
        raise ApiError("backend is required", ErrorCode.PARAM_ERROR)
    row = None
    if text.isdigit():
        row = StorageBackend.get_or_none(StorageBackend.id == int(text))
    if row is None:
        row = StorageBackend.get_or_none(StorageBackend.name == text)
    if row is None or row.scope not in SYSTEM_SCOPES:
        raise ApiError("backend not found: %s" % text, ErrorCode.NOT_FOUND, 404)
    return row


def migratable_images(source: StorageBackend):
    """Live, stored images still living on ``source`` (migration candidates)."""
    return Image.select().where(
        (Image.backend_id == source.id)
        & (Image.store_state == STATE_OK)
        & (Image.status != STATUS_DELETED)
        & (Image.source_url.is_null(True))
    )


def _assert_migration_target(target: StorageBackend) -> None:
    """Refuse a target that cannot accept writes right now."""
    if target.scope not in SYSTEM_SCOPES:
        raise ApiError("target backend is not a system backend", ErrorCode.PARAM_ERROR)
    if not target.enabled:
        raise ApiError("target backend is disabled", ErrorCode.CONFLICT, 409)
    hook = get_hook_manager().get(target.hook_name)
    if hook is None or not ext.is_driver(hook.module):
        raise ApiError(
            "target backend has no usable storage driver", ErrorCode.PARAM_ERROR
        )


def migrate_storage(
    source: StorageBackend,
    target: StorageBackend,
    copy_only: bool = False,
    keep_source: bool = False,
    limit: int = 0,
    batch: int = MIGRATE_BATCH,
    progress=None,
) -> dict:
    """Move stored objects from one backend to another, batch by batch.

    The default is a full switch: every object is read from ``source``, written
    to ``target`` and then the ``images`` row is repointed inside a transaction
    (``backend_id`` / ``object_key`` / object metadata). Only after that does the
    source object get deleted, so an interrupted run never loses the last copy.
    Re-running is safe: rows already on the target no longer match the source
    filter, and a failed image keeps its source row for the next run.

    ``copy_only`` writes the objects to the target but leaves the rows and the
    source objects untouched (a dry run that costs bandwidth); ``keep_source``
    repoints the rows and keeps the old objects, reporting them as orphans for a
    manual cleanup.

    The image sha never changes, so ``/raw/<sha>`` and published direct links
    stay valid regardless of where the bytes end up.
    """
    if source.id == target.id:
        raise ApiError("source and target must differ", ErrorCode.PARAM_ERROR)
    _assert_migration_target(target)
    target_dict = _as_dict(target)
    report = {
        "scanned": 0,
        "migrated": 0,
        "copied": 0,
        "skipped": 0,
        "failed": 0,
        "errors": [],
        "orphans": [],
    }
    cursor = 0
    while True:
        if limit and report["scanned"] >= limit:
            break
        size = batch if not limit else min(batch, limit - report["scanned"])
        rows = list(
            migratable_images(source)
            .where(Image.id > cursor)
            .order_by(Image.id)
            .limit(size)
        )
        if not rows:
            break
        for image in rows:
            cursor = image.id
            report["scanned"] += 1
            old_key = image.object_key or ""
            data = read_object(image)
            if data is None:
                _record_migration_failure(
                    report, image.sha, "cannot read source object"
                )
                continue
            saved = save_object(
                target_dict,
                image.sha,
                posixpath.basename(old_key) or image.filename,
                data,
                posixpath.dirname(old_key),
            )
            if saved.get("code") != 0:
                _record_migration_failure(
                    report,
                    image.sha,
                    saved.get("message") or saved.get("msg") or "save failed",
                )
                continue
            if copy_only:
                report["copied"] += 1
                continue
            new_key = saved.get("path") or ""
            #: 迁移期间用户可能删了这张图或把它挪去了别处：只在行仍指向源后端时
            #: 才切换，否则删掉刚写入的副本，避免留下无人引用的对象。
            changed = (
                Image.update(
                    backend_id=target.id,
                    object_key=new_key,
                    object_url=saved.get("src"),
                    size=saved.get("size") or len(data),
                    etag=saved.get("etag"),
                    updated_at=now(),
                )
                .where(
                    (Image.id == image.id)
                    & (Image.backend_id == source.id)
                    & (Image.status != STATUS_DELETED)
                )
                .execute()
            )
            if not changed:
                delete_object_from(image, target, new_key)
                report["skipped"] += 1
                continue
            #: 对象标识变了，旧的本机字节缓存不能再被这个 sha 命中。
            invalidate_raw_cache(image.sha)
            report["migrated"] += 1
            if keep_source:
                report["orphans"].append(old_key)
            elif not delete_object_from(image, source, old_key):
                #: 行已经指向目标，图本身可用；源对象删不掉只留一条可清理的提示。
                report["orphans"].append(old_key)
                _record_migration_failure(
                    report, image.sha, "cannot delete source object"
                )
        if progress is not None:
            progress(dict(report, errors=list(report["errors"])))
    return report


def _record_migration_failure(report: dict, sha: str, message: str) -> None:
    """Count one failure and keep a bounded error list for the CLI output."""
    report["failed"] += 1
    if len(report["errors"]) < MIGRATE_MAX_ERRORS:
        report["errors"].append("%s: %s" % (sha, message))
    elif len(report["errors"]) == MIGRATE_MAX_ERRORS:
        report["errors"].append("... more errors suppressed")
