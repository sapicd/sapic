# -*- coding: utf-8 -*-
"""Native upload endpoint (logged-in or anonymous)."""

from __future__ import annotations

from flask import Blueprint, request

from ..basis.errors import ApiError, ErrorCode
from ..libs.albums import can_write, token_album
from ..libs.auth import (
    SCOPE_UPLOAD,
    current_token_row,
    current_user,
    require_scope,
)
from ..libs.images import (
    anonymous_upload_allowed,
    check_upload_limits,
    check_upload_quota,
    create_image,
    download_image,
    fetch_limit_mb,
    fetch_proxy_allowed,
    resolve_expire_seconds,
    serialize_image,
    uploads_enabled,
)
from ..libs.users import UPLOAD_BLOCKED_STATUSES
from ..models import Album
from ..utils.web import ok

bp = Blueprint("uploads", __name__)


@bp.post("/upload")
def upload():
    #: 站点冻结期间一律拒绝新增，凭据是否合法、是否匿名都不影响这个判断。
    if not uploads_enabled():
        raise ApiError("upload is disabled", ErrorCode.FORBIDDEN, 403)

    #: 上传接口允许匿名，没有 login_required 兜底，令牌的 scope 在这里单独校验。
    require_scope(SCOPE_UPLOAD)
    user = current_user()
    if user is None:
        if not anonymous_upload_allowed():
            raise ApiError(
                "anonymous upload is disabled", ErrorCode.FORBIDDEN, 403
            )
    elif user.status in UPLOAD_BLOCKED_STATUSES:
        raise ApiError("account cannot upload", ErrorCode.FORBIDDEN, 403)

    file = request.files.get("file")
    if file is not None and not file.filename:
        file = None
    remote_url = (request.form.get("url") or "").strip()
    if file is None and not remote_url:
        raise ApiError("file or url is required", ErrorCode.PARAM_ERROR)

    if file is not None:
        filename = file.filename
        mime = file.mimetype or ""
        stream = file.stream.read()
    else:
        #: URL 上传由服务端抓取：下载前还不知道类型，先按两类里较大的上限截断，
        #: 拿到真实文件名后再走 check_upload_limits 按类型判定。
        #: 抓取代理默认只给管理员；管理员可在站点设置里把使用权限开放给指定
        #: 用户标签。匿名上传永远直连：没有账号可授权，代理自行解析地址会绕开
        #: 本站的地址校验。
        stream, filename, mime = download_image(
            remote_url,
            fetch_limit_mb() * 1024 * 1024,
            allow_proxy=fetch_proxy_allowed(user),
        )

    if not stream:
        raise ApiError("empty file", ErrorCode.PARAM_ERROR)
    check_upload_limits(filename, len(stream))
    check_upload_quota(user, len(stream))

    album = None
    album_id = request.form.get("album_id")
    if album_id:
        if user is None:
            raise ApiError("album requires login", ErrorCode.FORBIDDEN, 403)
        try:
            album_id = int(album_id)
        except (TypeError, ValueError) as exc:
            raise ApiError("invalid album_id", ErrorCode.PARAM_ERROR) from exc
        album = Album.get_or_none(Album.id == album_id)
        #: 相册所有者和被授予 write 的共享成员都可以往里上传。
        if album is None or not can_write(user, album):
            raise ApiError("album not found", ErrorCode.NOT_FOUND, 404)
    else:
        #: 显式 album_id 优先；没传时用令牌绑定的相册（PicGo 这类客户端不会带参数），
        #: 令牌没有绑定或相册已失效时，create_image 仍会兜底到默认相册。
        album = token_album(user, current_token_row())

    #: ``expire`` 是秒数（与 v1 一致），空值按站点默认有效期，0 表示永久。
    expire = resolve_expire_seconds(request.form.get("expire"))

    image = create_image(
        owner=user,
        filename=filename,
        stream=stream,
        mime=mime,
        album=album,
        title=request.form.get("title") or "",
        expire=expire,
    )
    #: 未指定 album_id 时 create_image 会兜底到默认/系统相册，这里补上同一份
    #: 相册对象，上传响应才和详情/列表接口的 ``album`` 字段保持一致。
    return ok(
        {"image": serialize_image(image, album if album is not None else image.album)},
        status=201,
    )
