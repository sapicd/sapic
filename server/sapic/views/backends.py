# -*- coding: utf-8 -*-
"""Storage backend APIs (admin only).

``/backends`` maintains the ``scope="system"`` backends: one configured
instance per storage driver, selectable as the site's fallback upload backend
or by a user-tag route. Each image lives on exactly one backend, so disabling
or deleting a backend is refused while it still owns images. Secrets are never
echoed back — password fields come back masked.
"""

from __future__ import annotations

from flask import Blueprint, request

from ..basis.errors import ApiError, ErrorCode
from ..libs.auth import admin_required
from ..libs.cache import invalidate_all_raw
from ..libs.storage import (
    backend_payload,
    create_backend,
    default_upload_backend_id,
    delete_backend,
    list_backend_rows,
    private_readable,
    public_readable,
    update_backend,
    upload_drivers,
)
from ..models import StorageBackend
from ..utils.web import ok

bp = Blueprint("backends", __name__)


def _json_body() -> dict:
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        raise ApiError("payload must be a JSON object", ErrorCode.PARAM_ERROR)
    return data


def _drivers() -> list[dict]:
    items = []
    for manifest in upload_drivers():
        item = {
            "name": manifest["name"],
            "title": manifest["title"],
            "description": manifest["description"],
            "fields": manifest["config_schema"],
            #: 能否作为「私有」后端：驱动要能签发临时读地址（本地驱动除外）。
            "private_readable": private_readable(manifest["name"]),
            #: 能否作为「公开」后端：驱动得能给出直链，否则公开行毫无意义。
            "public_readable": public_readable(manifest["name"]),
        }
        if manifest.get("title_key"):
            item["title_key"] = manifest["title_key"]
        items.append(item)
    return items


def _payload() -> dict:
    #: Order matters: rows are synced first so a freshly enabled driver has a
    #: row before ``default_upload_backend_id`` answers.
    rows = list_backend_rows()
    return {
        "items": [backend_payload(row, default_upload_backend_id()) for row in rows],
        "drivers": _drivers(),
    }


@bp.get("/backends")
@admin_required
def read_backends():
    return ok(_payload())


@bp.post("/backends")
@admin_required
def add_backend():
    data = _json_body()
    hook_name = str(data.get("hook_name") or "").strip()
    if not hook_name:
        raise ApiError("hook_name is required", ErrorCode.PARAM_ERROR)
    create_backend(
        name=data.get("name") or "",
        hook_name=hook_name,
        config=data.get("config"),
        priority=data.get("priority"),
        enabled=data.get("enabled", True),
        #: 省略时由驱动决定初始访问方式（只有 sapic 能读的存储默认 private）。
        visibility=data.get("visibility"),
    )
    invalidate_all_raw()
    return ok(_payload(), status=201)


@bp.patch("/backends/<int:backend_id>")
@admin_required
def modify_backend(backend_id: int):
    row = StorageBackend.get_or_none(StorageBackend.id == backend_id)
    if row is None:
        raise ApiError("backend not found", ErrorCode.NOT_FOUND, 404)
    update_backend(row, _json_body())
    invalidate_all_raw()
    return ok(_payload())


@bp.delete("/backends/<int:backend_id>")
@admin_required
def remove_backend(backend_id: int):
    row = StorageBackend.get_or_none(StorageBackend.id == backend_id)
    if row is None:
        raise ApiError("backend not found", ErrorCode.NOT_FOUND, 404)
    delete_backend(row)
    invalidate_all_raw()
    return ok(_payload())
