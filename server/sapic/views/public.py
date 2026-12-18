# -*- coding: utf-8 -*-
"""Public image delivery: ``/raw/<sha>``.

``link_mode`` decides how bytes leave sapic:

* ``direct`` (default): public images publish the storage link itself; ``/raw``
  remains the authed entry for private images and for anyone still hitting it.
* ``raw-proxy``: every published address is ``/raw/<sha>`` and sapic proxies
  **all** bytes, public images included. No storage address reaches the
  browser, so hotlink / IP / rate rules cover every read.
* ``raw-jump``: published addresses stay on ``/raw/<sha>``, but public images
  get a 302 to their storage link while private ones are relayed.

Local objects are streamed from disk, public buckets are redirected or
relayed, and ``private`` backends get a server-signed temporary address
(``upimg_url``) that sapic relays so the origin URL never reaches the browser.

Every read is authenticated first: ``can_view`` lets anonymous and unrelated
visitors see public images only, while private ones require the owner or an
admin. Clients that cannot send an ``Authorization`` header (``<img>`` tags,
Markdown) may attach a PAT as ``?token=<pat>``; it needs the ``read`` scope.
Responses to token-in-URL requests are ``no-store`` and ``no-referrer``.
"""

from __future__ import annotations

import json
import logging
from os.path import splitext
from pathlib import Path
from urllib.parse import quote

from flask import (
    Blueprint,
    Response,
    redirect,
    request,
    send_file,
    stream_with_context,
)

from ..basis.common import as_bool
from ..basis.errors import ApiError, ErrorCode
from ..libs import rawcache
from ..libs.auth import SCOPE_READ, current_user, require_scope
from ..libs.cache import RAW_KEY, get_cache
from ..libs.hotlink import HOTLINK_BLOCK, HOTLINK_PASS, hotlink_verdict
from ..libs.images import (
    REMOTE_CHUNK_SIZE,
    can_view,
    effective_visibility,
    open_remote,
)
from ..libs.settings import LINK_MODE_RAW_PROXY, link_mode
from ..libs.stats import bump_proxied
from ..libs.storage import (
    backend_row,
    local_path,
    object_url,
    public_src,
    thumb_suffix,
)
from ..models import Image
from ..models.album import VISIBILITY_PUBLIC
from ..models.image import live_condition

logger = logging.getLogger(__name__)

bp = Blueprint("public", __name__)


@bp.after_request
def _guard_query_token(response):
    """A PAT in the URL must not outlive the token or reach a third party.

    ``/raw`` otherwise caches objects for 7 days; caching a credential-bearing
    URL would keep the bytes readable after the token is revoked. ``no-referrer``
    keeps the next request from carrying that URL in its ``Referer``.
    """
    if request.args.get("token"):
        response.headers["Cache-Control"] = "no-store"
        response.headers["Referrer-Policy"] = "no-referrer"
    return response


#: Objects behind a sha URL never change; private ones may only live in the
#: browser cache, never in a shared one. Capped at 7 days: deletions and
#: permission changes must not stay visible in an existing browser for a year.
CACHE_SECONDS = 7 * 24 * 3600
#: How long a resolved public target (local path / redirect) may be reused.
#: Short on purpose: disabling a backend or deleting a file must take effect
#: quickly even though invalidations also happen on write.
TARGET_TTL = 30


def _cached(response, public: bool, protected: bool = False,
            max_age: int | None = None, immutable: bool = True):
    cache = response.cache_control
    cache.max_age = max_age if max_age is not None else CACHE_SECONDS
    cache.immutable = immutable
    if protected:
        #: 防盗链判定依赖 Referer，共享缓存必须按它分区，否则一次命中就绕过校验。
        cache.private = True
        response.vary.add("Referer")
    elif public:
        cache.public = True
    else:
        cache.private = True
    return response


def _denied():
    """Access rejection: ``/raw`` normally caches for 7 days, a 403 never does."""
    response = Response(status=403, content_type="text/plain; charset=utf-8")
    response.headers["Cache-Control"] = "no-store"
    return response


def _redirect(url: str):
    """Temporary redirect to a bucket link, never stored by any cache.

    The target depends on the current replica list and on the hotlink decision,
    so caching the ``302`` would freeze a decision that must be re-evaluated on
    the next request (and would let a blocked referer keep the old target).
    """
    response = redirect(url, code=302)
    response.headers["Cache-Control"] = "no-store"
    return response


def _is_svg(row) -> bool:
    """Whether these bytes are SVG, the one image format that runs scripts."""
    if (row.mime or "").lower() == "image/svg+xml":
        return True
    return splitext(row.filename or "")[-1].lower() == ".svg"


def _as_download(response):
    """Serve a scriptable payload as a download, never inline on this origin.

    Browsers execute ``<script>`` inside a same-origin SVG document, so an
    upload that predates the default whitelist change (or a site that put
    ``svg`` back) must not be rendered here. ``nosniff`` keeps the browser from
    guessing its way back to an image type.
    """
    response.headers["Content-Type"] = "application/octet-stream"
    response.headers["Content-Disposition"] = "attachment"
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _attachment(response, filename: str):
    """Save the original bytes with the uploaded filename (``?download=1``)."""
    name = (filename or "download").replace("\\", "_").replace("/", "_")
    name = name.replace("\r", "").replace("\n", "")
    response.headers["Content-Disposition"] = (
        "attachment; filename*=UTF-8''%s" % quote(name, safe="")
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    return response


def _served(response, svg: bool):
    return _as_download(response) if svg else response


def _metered(response):
    """Count body bytes sapic actually relays to the client.

    Only 2xx bodies are counted: a 302 redirect hands the bytes to the browser
    (or storage/CDN) directly, and a 304 not-modified sends nothing. The count
    is recorded when the body finishes streaming (or the client disconnects),
    which is accurate for range requests and partial transfers alike. Wrapping
    the body disables the ``sendfile`` fast path for local files, the price of
    an accurate count rather than a file-size estimate.
    """
    if response is None or response.status_code // 100 != 2:
        return response
    body = response.response
    if body is None:
        return response
    try:
        iterable = iter(body)
    except TypeError:
        return response

    def counted():
        total = 0
        try:
            for chunk in iterable:
                total += len(chunk)
                yield chunk
        finally:
            if total:
                bump_proxied(total)

    response.response = counted()
    return response


def _body(response):
    """Relay a remote body chunk by chunk and close it when done."""
    try:
        while True:
            chunk = response.read(REMOTE_CHUNK_SIZE)
            if not chunk:
                break
            yield chunk
    finally:
        response.close()


def _media_type(remote_type: str, fallback: str, media_only: bool) -> str:
    """Pick the ``Content-Type`` a relayed body is served with.

    ``media_only`` is for bytes nobody vetted (an imported external link):
    whatever the origin claims, only image/video types may be rendered, so a
    ``text/html`` (or a mislabelled) answer cannot become script/html on this
    origin. Storage relays keep the origin type, since we stored those bytes.
    """
    fallback = (fallback or "").lower()
    if not media_only:
        return remote_type or fallback or "application/octet-stream"
    if remote_type.startswith(("image/", "video/")):
        return remote_type
    if fallback.startswith(("image/", "video/")):
        return fallback
    return "application/octet-stream"


def _proxy(
    url: str,
    mime: str,
    headers: dict | None = None,
    allow_private: bool = False,
    media_only: bool = False,
):
    request_headers = dict(headers or {})
    if request.headers.get("Range"):
        request_headers["Range"] = request.headers["Range"]
    remote = open_remote(
        url, headers=request_headers, allow_private=allow_private
    )
    response = Response(
        stream_with_context(_body(remote)),
        status=remote.status,
        content_type=_media_type(
            (remote.headers.get_content_type() or "").lower(), mime, media_only
        ),
    )
    for header in ("Content-Length", "Content-Range"):
        value = remote.headers.get(header)
        if value:
            response.headers[header] = value
    if media_only:
        #: 类型已被改写，别让浏览器再嗅探回去。
        response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Accept-Ranges"] = "bytes"
    return response


def _relay(url: str, mime: str, headers: dict | None = None):
    """Relay a backend object; ``None`` when the origin refuses it."""
    try:
        return _proxy(url, mime, headers, allow_private=True)
    except ApiError:
        #: 不打 URL：私有桶的读地址是带签名的临时地址。
        logger.warning("storage relay failed")
        return None


def _targets(row, redirect: bool, thumb: bool):
    """Yield what to serve for the image's single backend.

    Local objects are streamed directly; public buckets get a 302 only when
    ``redirect`` is set (``raw-jump`` / ``direct`` for a public image), otherwise
    the same URL is relayed so ``raw-proxy`` never exposes it. Private buckets
    are always relayed via a driver-signed read address.
    """
    backend = backend_row(row)
    if backend is None:
        return
    path = local_path(row)
    if path is not None:
        yield {"kind": "local", "path": str(path)}
        return
    direct = public_src(row)
    if direct is not None:
        if thumb:
            direct = direct + thumb_suffix(backend, bool(row.is_video))
        yield {"kind": "redirect" if redirect else "relay", "url": direct}
        return
    signed = object_url(row)
    if signed is not None:
        yield {
            "kind": "relay",
            "url": signed["url"],
            "headers": signed["headers"],
        }


def _serve_target(target: dict, row, svg: bool, public: bool, protected: bool,
                  cache_ctx: dict | None = None):
    kind = target.get("kind")
    if kind == "local":
        path = target.get("path") or ""
        if not path or not Path(path).is_file():
            return None
        return _metered(
            _cached(_served(send_file(path, conditional=True), svg), public, protected)
        )
    if kind == "redirect":
        return _redirect(target["url"])
    if kind == "relay":
        cacheable = bool(cache_ctx and cache_ctx.get("eligible"))
        if cacheable:
            hit = rawcache.lookup(
                row,
                cache_ctx.get("backend"),
                cache_ctx.get("thumb", False),
            )
            if hit is not None:
                path, content_type = hit
                mimetype = (
                    content_type
                    or row.mime
                    or "application/octet-stream"
                ).split(";")[0].strip()
                cached = _served(
                    send_file(path, mimetype=mimetype, conditional=True), svg
                )
                return _metered(
                    _cached(
                        cached, public=False, protected=protected,
                        immutable=False, max_age=3600,
                    )
                )
        response = _relay(target["url"], row.mime, target.get("headers"))
        if response is None:
            return None
        content_type = response.headers.get("Content-Type") or ""
        response = _served(response, svg)
        if cacheable and cache_ctx.get("store"):
            response = rawcache.attach(
                response,
                row,
                cache_ctx.get("backend"),
                cache_ctx.get("thumb", False),
                content_type,
            )
        #: relay 响应不能标记 immutable：link_mode 切换会改变同一 URL 的响应类型
        #:（200 代理 → 302 跳转），max_age 缩短为 1 小时让变更尽快生效。
        return _metered(
            _cached(response, public=False,
                    protected=protected, immutable=False, max_age=3600)
        )
    return None


def _cached_target(key: str) -> dict | None:
    """A previously resolved target, when it is still usable.

    Cached entries are only ``local`` and ``redirect``: both are decided without
    touching a bucket, and a stale local path is detected by the file check in
    :func:`_serve_target`.
    """
    raw = get_cache().get(key)
    if not raw:
        return None
    try:
        target = json.loads(raw)
    except ValueError:
        get_cache().delete(key)
        return None
    return target if isinstance(target, dict) else None


@bp.get("/raw/<sha>")
def image(sha: str):
    #: IP 访问控制在全局 before_request 已执行，不再在这里重复判断。
    #: 读图属于 read：Bearer 与 ?token= 的 PAT 都必须带这个 scope，会话不受限。
    require_scope(SCOPE_READ)

    #: 过期图片在清理任务跑之前也必须 404，不能继续对外输出。
    row = Image.get_or_none((Image.sha == sha) & live_condition())
    if row is None:
        raise ApiError("image not found", ErrorCode.NOT_FOUND, 404)
    #: 三种 link_mode 都先过可见性：私有图只认所有者/管理员（或被共享者），
    #: 其他人一律 403；PAT 解析出的用户与会话用户走同一条判定。
    if not can_view(current_user(), row):
        raise ApiError("permission denied", ErrorCode.FORBIDDEN, 403)

    public = effective_visibility(row) == VISIBILITY_PUBLIC
    #: 原图下载：强制由本站转发，才能带上 Content-Disposition 与原始文件名。
    download = as_bool(request.args.get("download"))
    #: 列表页缩略图：参数跟在 /raw 上，源地址由后端后缀决定；下载永远取原图。
    thumb = as_bool(request.args.get("thumb")) and not download
    #: raw-proxy 一律代理；raw-jump / direct 只对公开图放行 302。
    redirect = public and link_mode() != LINK_MODE_RAW_PROXY and not download
    #: SVG 不能在本站源下当文档渲染，否则其中的脚本会以同源身份执行。
    svg = _is_svg(row)
    #: 防盗链只对公开图生效：私有图已经过 can_view，且跨站引用带不上会话 Cookie。
    verdict = hotlink_verdict(row, public)
    if verdict == HOTLINK_BLOCK:
        return _denied()
    protected = verdict == HOTLINK_PASS

    def finish(response):
        return _attachment(response, row.filename or sha) if download else response

    #: 私有/私有桶的 relay 字节可落本机磁盘缓存；外部 source_url 可被源站改写，不缓存。
    backend = backend_row(row)
    cache_ctx = {
        "eligible": not row.source_url and rawcache.eligible(row, public, backend),
        "backend": backend,
        "thumb": thumb,
        "store": request.method == "GET" and not request.headers.get("Range"),
    }

    #: 外链登记：跳转模式下公开图交给浏览器直连源站，其余由 sapic 转发。
    if row.source_url:
        if redirect:
            return _redirect(row.source_url)
        #: 源站字节没人校验过，只按图片/视频类型转发（见 ``_media_type``）。
        return finish(
            _metered(
                _cached(
                    _served(
                        _proxy(row.source_url, row.mime, media_only=True), svg
                    ),
                    public=False,
                    protected=protected,
                    immutable=False, max_age=3600,
                )
            )
        )

    cache_key = RAW_KEY % (sha, 1 if thumb else 0)
    #: 完全代理模式不复用、也不写入跳转决策，切换模式立即生效。
    target = _cached_target(cache_key) if public and redirect else None
    if target is not None:
        cached = _serve_target(target, row, svg, public, protected)
        if cached is not None:
            return finish(cached)
        #: 目标已不可用（本地文件被删、后端换过）：丢掉缓存重新解析一次。
        get_cache().delete(cache_key)

    for target in _targets(row, redirect, thumb):
        response = _serve_target(
            target, row, svg, public, protected, cache_ctx
        )
        if response is None:
            continue
        #: 只缓存不依赖远端请求的决策：relay 每次都要重新取签名地址。
        if public and redirect and target.get("kind") in ("local", "redirect"):
            get_cache().set(cache_key, json.dumps(target), TARGET_TTL)
        return finish(response)

    raise ApiError("image data is unavailable", ErrorCode.NOT_FOUND, 404)
