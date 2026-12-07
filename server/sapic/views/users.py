# -*- coding: utf-8 -*-
"""User management API (admin only).

The admin UI needs to review registrations, enable/disable accounts, grant the
admin flag, manage user tags (singly or in bulk) and remove accounts for good.
Deleting is the one destructive operation here -- ``purge_user`` takes the
account's albums, images, replicas and tokens with it, so it is done in one
transaction rather than as a table-row toggle.
"""

from __future__ import annotations

from flask import Blueprint, g, request

from ..basis.db import db
from ..basis.errors import ApiError, ErrorCode
from ..libs.auth import admin_required
from ..libs.images import user_image_counts
from ..libs.users import (
    MAX_USER_LABELS,
    normalize_labels,
    notify_review,
    purge_user,
    serialize_user,
)
from ..models import User
from ..models.base import now
from ..models.user import (
    STATUS_DISABLED,
    STATUS_NORMAL,
    STATUS_PENDING,
    STATUS_REJECTED,
)
from ..utils.common import DEFAULT_LABEL, effective_labels
from ..utils.web import ok, page_params, paginate, paginate_page

bp = Blueprint("users", __name__)

#: Every status a user row may carry.
STATUSES = (STATUS_REJECTED, STATUS_PENDING, STATUS_DISABLED, STATUS_NORMAL)
#: A bulk tag edit is capped so one request cannot rewrite the whole table.
MAX_BATCH_USERS = 200
LABEL_MODES = ("add", "remove", "replace")


def _serializer(user: User) -> dict:
    return serialize_user(user, include_private=True)


def _attach_image_counts(items: list[dict]) -> None:
    """Add ``image_count`` to a page of users, batched per page (no N+1)."""
    if not items:
        return
    counts = user_image_counts([item["id"] for item in items])
    for item in items:
        item["image_count"] = counts.get(item["id"], 0)


def _limit() -> int:
    try:
        return int(request.args.get("limit", 20))
    except (TypeError, ValueError) as exc:
        raise ApiError("invalid limit", ErrorCode.PARAM_ERROR) from exc


def _label_index() -> tuple[list[str], dict[str, list[int]]]:
    """All tags in use, plus the user ids carrying each one.

    Reading the JSON column in Python keeps filtering exact on SQLite, MySQL
    and PostgreSQL alike (no JSON operators or LIKE escapes to disagree), and
    one scan serves both the dropdown and the filter. ``default`` is always
    offered: untagged accounts (new registrations) and accounts explicitly
    tagged ``default`` are one group.
    """
    catalog: set[str] = {DEFAULT_LABEL}
    by_label: dict[str, list[int]] = {}
    for row in User.select(User.id, User.labels):
        for label in effective_labels(row.labels):
            catalog.add(label)
            by_label.setdefault(label, []).append(row.id)
    return sorted(catalog), by_label


@bp.get("/users")
@admin_required
def list_users():
    labels, by_label = _label_index()
    query = User.select()

    keyword = (request.args.get("keyword") or "").strip()
    if keyword:
        query = query.where(
            (User.username.contains(keyword))
            | (User.nickname.contains(keyword))
            | (User.email.contains(keyword))
        )

    raw_status = request.args.get("status")
    if raw_status not in (None, ""):
        try:
            status = int(raw_status)
        except (TypeError, ValueError) as exc:
            raise ApiError("invalid status", ErrorCode.PARAM_ERROR) from exc
        if status not in STATUSES:
            raise ApiError("invalid status", ErrorCode.PARAM_ERROR)
        query = query.where(User.status == status)

    raw_label = (request.args.get("label") or "").strip()
    if raw_label:
        label = normalize_labels([raw_label])[0]
        #: An empty ``IN ()`` is invalid SQL, so use an impossible id when
        #: nobody carries the requested tag.
        query = query.where(User.id << (by_label.get(label) or [-1]))

    #: 页码模式给后台的页码器用（可以直接跳页）；不带 ``page`` 时仍走游标，
    #: 脚本与老的调用方不受影响。
    if request.args.get("page"):
        page, page_size = page_params(default_size=15)
        data = paginate_page(
            query,
            User,
            _serializer,
            page=page,
            page_size=page_size,
        )
    else:
        data = paginate(
            query,
            User,
            _serializer,
            limit=_limit(),
            cursor=request.args.get("cursor"),
        )
    _attach_image_counts(data["items"])
    #: 待审核数量给后台角标用，省掉前端一次额外请求。
    data["counts"] = {
        "total": User.select().count(),
        "pending": User.select().where(User.status == STATUS_PENDING).count(),
    }
    #: 标签候选给筛选下拉和批量编辑弹窗用，免得管理员只能看到当前页的标签。
    data["labels"] = labels
    return ok(data)


@bp.patch("/users/<int:user_id>")
@admin_required
def update_user(user_id: int):
    user = User.get_or_none(User.id == user_id)
    if user is None:
        raise ApiError("user not found", ErrorCode.NOT_FOUND, 404)

    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        raise ApiError("payload must be a JSON object", ErrorCode.PARAM_ERROR)

    fields = []
    previous_status = user.status
    reason = ""
    reviewed = False
    if "status" in data:
        status = data.get("status")
        #: bool 是 int 的子类（True == 1），必须先排除。
        if isinstance(status, bool) or not isinstance(status, int):
            raise ApiError("invalid status", ErrorCode.PARAM_ERROR)
        if status not in STATUSES:
            raise ApiError("invalid status", ErrorCode.PARAM_ERROR)
        if user.id == g.user.id:
            raise ApiError(
                "cannot change your own status", ErrorCode.FORBIDDEN, 403
            )
        user.status = status
        fields.append(User.status)
        #: 拒绝理由只对「已拒绝」有意义，换成别的状态就清掉，免得页面上留着旧原因。
        if status == STATUS_REJECTED:
            reason = str(data.get("reason") or "").strip()[:200]
            user.status_reason = reason
        else:
            user.status_reason = None
        fields.append(User.status_reason)
        if status != STATUS_NORMAL:
            #: 禁用/拒绝后立刻让该用户已登录的会话失效。
            user.session_version = int(user.session_version or 0) + 1
            fields.append(User.session_version)
        #: 只有「待审核 → 通过/拒绝」才是审核决定，启用/禁用不发审核邮件。
        reviewed = previous_status == STATUS_PENDING and status in (
            STATUS_NORMAL,
            STATUS_REJECTED,
        )

    if "is_admin" in data:
        is_admin = data.get("is_admin")
        if not isinstance(is_admin, bool):
            raise ApiError("invalid is_admin", ErrorCode.PARAM_ERROR)
        if user.id == g.user.id and not is_admin:
            raise ApiError(
                "cannot revoke your own admin permission",
                ErrorCode.FORBIDDEN,
                403,
            )
        user.is_admin = is_admin
        fields.append(User.is_admin)

    if "labels" in data:
        user.labels = normalize_labels(data.get("labels"))
        fields.append(User.labels)

    #: 上传封顶：null 清除上限（不限），正整数才生效；bool 是 int 子类，先排除。
    for key, field in (
        ("upload_quota_bytes", User.upload_quota_bytes),
        ("upload_quota_count", User.upload_quota_count),
    ):
        if key not in data:
            continue
        value = data.get(key)
        if value is None:
            setattr(user, key, None)
        else:
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ApiError("invalid %s" % key, ErrorCode.PARAM_ERROR)
            setattr(user, key, value)
        fields.append(field)

    if not fields:
        raise ApiError("nothing to update", ErrorCode.PARAM_ERROR)

    user.updated_at = now()
    fields.append(User.updated_at)
    user.save(only=fields)

    if reviewed:
        #: 投递失败由 send_mail 内部吞掉并记日志，审核结果照常返回。
        notify_review(user, user.status, reason)
    return ok({"user": _serializer(user)})


@bp.post("/users/labels")
@admin_required
def update_labels():
    """Add, remove or replace tags on several accounts in one transaction."""
    data = request.get_json(silent=True) or {}
    if not isinstance(data, dict):
        raise ApiError("payload must be a JSON object", ErrorCode.PARAM_ERROR)

    raw_ids = data.get("ids")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise ApiError("ids must be a non-empty list", ErrorCode.PARAM_ERROR)
    ids: list[int] = []
    for raw in raw_ids:
        #: bool is an int subclass, so exclude it before the type check.
        if isinstance(raw, bool) or not isinstance(raw, int):
            raise ApiError("invalid user id", ErrorCode.PARAM_ERROR)
        if raw not in ids:
            ids.append(raw)
    if len(ids) > MAX_BATCH_USERS:
        raise ApiError("too many users in one batch", ErrorCode.PARAM_ERROR)

    mode = data.get("mode") or "add"
    if mode not in LABEL_MODES:
        raise ApiError("invalid mode", ErrorCode.PARAM_ERROR)
    labels = normalize_labels(data.get("labels") or [])

    updated = 0
    with db.atomic():
        for user in User.select().where(User.id << ids):
            #: Legacy v1 rows may carry tags outside today's slug rules; keep
            #: them on add/remove instead of re-validating the whole list.
            current = [item for item in (user.labels or []) if isinstance(item, str)]
            if mode == "replace":
                merged = list(labels)
            elif mode == "add":
                merged = current + [item for item in labels if item not in current]
            else:
                merged = [item for item in current if item not in labels]
            if len(merged) > MAX_USER_LABELS:
                raise ApiError("too many labels", ErrorCode.PARAM_ERROR)
            if merged == current:
                continue
            user.labels = merged
            user.updated_at = now()
            user.save(only=[User.labels, User.updated_at])
            updated += 1
    return ok({"updated": updated, "labels": _label_index()[0]})


@bp.delete("/users/<int:user_id>")
@admin_required
def delete_user(user_id: int):
    user = User.get_or_none(User.id == user_id)
    if user is None:
        raise ApiError("user not found", ErrorCode.NOT_FOUND, 404)
    #: 删掉自己会立刻失去登录凭据，也容易把站点删成没人管的状态。
    if user.id == g.user.id:
        raise ApiError("cannot delete your own account", ErrorCode.FORBIDDEN, 403)

    purge_user(user)
    return ok({"deleted": True})
