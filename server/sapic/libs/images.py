# -*- coding: utf-8 -*-
"""Image lifecycle: create, publish, query, delete."""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
from contextlib import closing
from datetime import datetime
from hashlib import sha1, sha256
from http.client import HTTPConnection, HTTPException, HTTPSConnection
from mimetypes import guess_type
from os.path import splitext
from posixpath import basename as posix_basename
from time import monotonic
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse
from urllib.request import (
    HTTPHandler,
    HTTPRedirectHandler,
    HTTPSHandler,
    ProxyHandler,
    Request,
    build_opener,
)
from uuid import uuid4

from flask import current_app, has_request_context, url_for
from peewee import JOIN, SQL, fn
from werkzeug.utils import secure_filename

from ..basis.db import db
from ..basis.errors import ApiError, ErrorCode
from ..models import Album, AlbumShare, Image, StorageBackend
from ..models.album import VISIBILITY_PUBLIC
from ..models.base import now
from ..models.image import (
    REVIEW_BLOCK,
    STATUS_DELETED,
    STATUS_ENABLED,
    live_condition,
    not_expired,
)
from ..models.storage import STATE_OK
from ..utils.common import effective_labels, parse_proxy_url
from .albums import resolve_album, share_for
from .cache import invalidate_raw
from .hook import get_hook_manager
from .rawcache import invalidate as invalidate_raw_cache
from .media import image_size, strip_metadata
from .settings import LINK_MODE_DIRECT, UPLOAD_FILENAME_MODES, get_setting, link_mode
from .storage import (
    backend_row,
    delete_object,
    driver_backend,
    replica_link,
    resolve_upload_backend,
    save_object,
    thumb_suffix,
)

logger = logging.getLogger(__name__)

#: 有效期按天配置：``0`` 表示不启用该规则（默认永久 / 不限制上限）。
EXPIRE_DEFAULT_KEY = "image_expire_default_days"
EXPIRE_MAX_KEY = "image_expire_max_days"
DAY_SECONDS = 86400

#: 到期清理节流：每个进程最多每 5 分钟扫一次，单次最多删 200 张。
SWEEP_INTERVAL = 300
SWEEP_BATCH = 200
#: 上次清理的 monotonic 时刻；``None`` 表示本进程还没扫过（首个请求必扫）。
#: 别改回 ``0.0`` 这类哨兵：``monotonic()`` 在刚启动的机器上可能小于节流窗口。
_last_sweep: float | None = None

IMAGE_EXTS = {
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".webp",
    ".bmp",
    ".ico",
    ".svg",
    ".heic",
    ".heif",
    ".avif",
}
VIDEO_EXTS = {".mp4", ".webm", ".mov", ".m4v", ".avi"}

#: Tag limits; keep them small, tags are labels rather than a taxonomy.
MAX_TAGS = 10
MAX_TAG_LENGTH = 32


def normalize_tags(values) -> list[str]:
    """Clean a tag list: strip, drop blanks, de-duplicate (case-insensitive)."""
    if values is None:
        return []
    if isinstance(values, str):
        values = values.split(",")
    if not isinstance(values, (list, tuple)):
        raise ApiError("tags must be a list", ErrorCode.PARAM_ERROR)

    tags: list[str] = []
    seen: set[str] = set()
    for item in values:
        name = str(item or "").strip()
        if not name:
            continue
        if len(name) > MAX_TAG_LENGTH:
            raise ApiError(
                "tag must be at most %d characters" % MAX_TAG_LENGTH,
                ErrorCode.PARAM_ERROR,
            )
        key = name.lower()
        if key in seen:
            continue
        seen.add(key)
        tags.append(name)
    if len(tags) > MAX_TAGS:
        raise ApiError("at most %d tags" % MAX_TAGS, ErrorCode.PARAM_ERROR)
    return tags


def make_sha(filename: str) -> str:
    """Keep the v1 ``sha1.<timestamp>.<hash>`` shape."""
    timestamp = now()
    digest = sha1(
        ("%s:%s:%s" % (filename, timestamp, uuid4().hex)).encode("utf-8")
    ).hexdigest()
    return "sha1.%s.%s" % (timestamp, digest)


def upload_path_for(owner) -> str:
    today = datetime.now()
    username = getattr(owner, "username", None) or "anonymous"
    return "%s/%04d/%02d/%02d" % (
        username,
        today.year,
        today.month,
        today.day,
    )


def object_name_for(filename: str, stream: bytes, sha: str) -> str:
    """Build the stored object name of a new upload.

    ``Image.filename`` keeps the user-facing original name (share templates,
    downloads); only the object key changes, so switching modes never rewrites
    existing replicas or published links.
    """
    stem, suffix = splitext(filename)
    mode = str(get_setting("upload_filename_mode") or "").strip().lower()
    if mode not in UPLOAD_FILENAME_MODES:
        mode = "original"
    if mode == "hash":
        #: Hash the bytes that actually land in storage: metadata stripping and
        #: stream hooks may have changed them, and drivers report the same digest.
        stem = sha256(stream).hexdigest()[:32]
    elif mode == "timestamp":
        stem = "%s-%s" % (datetime.now().strftime("%Y%m%d%H%M%S"), uuid4().hex[:8])
    else:
        #: Same user, same day, same name: a short random suffix keeps the two
        #: objects from overwriting each other.
        stem = "%s-%s" % (stem, sha.rsplit(".", 1)[-1][:12])
    return "%s%s" % (stem, suffix)


def public_url(sha: str) -> str:
    """Absolute ``/raw/<sha>`` link.

    ``EXTERNAL_BASE_URL`` (CDN / fixed public host) wins; without it the current
    request supplies scheme and host, so API clients such as PicGo get a URL
    they can use as-is instead of a bare path. Only a background context with
    neither can fall back to the relative path.
    """
    path = url_for("public.image", sha=sha)
    base = (current_app.config.get("EXTERNAL_BASE_URL") or "").strip().rstrip("/")
    if base:
        return base + path
    if has_request_context():
        return url_for("public.image", sha=sha, _external=True)
    return path


def tag_condition(tag: str):
    """Match one element of the JSON tag array exactly.

    Tags live in a TEXT column, so a quoted substring match is the portable
    way to do this; ``JSONTextField.db_value`` would re-encode a plain
    ``contains`` pattern, hence the raw SQL fragment.
    """
    pattern = "%" + json.dumps(tag, ensure_ascii=False) + "%"
    return SQL("tags LIKE ?", (pattern,))


def _public_replica_link(image: Image) -> str | None:
    """Direct link of the image, only when its single backend is world-readable.

    ``replica_link`` fills in ``domain/<object_key>`` for rows written before
    the backend had a domain. A local or private backend has no anonymous link,
    so the image stays behind ``/raw``.
    """
    return replica_link(image)


def raw_link_mode() -> bool:
    """Whether published addresses go through ``/raw/<sha>``.

    Both ``raw-proxy`` (full proxy) and ``raw-jump`` (public redirect) keep the
    published address on sapic, so hotlink / IP / rate-limit rules still apply.
    Only ``direct`` hands the storage link straight to the browser for public
    images, leaving sapic (and its rules) out of the data path.
    """
    return link_mode() != LINK_MODE_DIRECT


def image_src(image: Image, album: Album | None = None) -> str:
    """Direct link for public images in ``direct`` mode, else ``/raw/<sha>``.

    ``raw-proxy`` and ``raw-jump`` both publish ``/raw/<sha>`` for every image;
    the difference is what that endpoint does once the request arrives. Private
    images — and every image on a ``private`` backend — stay behind
    ``/raw/<sha>`` in all three modes so the visibility check keeps applying.
    """
    if album is None:
        album = image.album
    visibility = image.visibility or (
        album.visibility if album is not None else VISIBILITY_PUBLIC
    )
    if visibility == VISIBILITY_PUBLIC and not raw_link_mode():
        #: 外链登记的图片字节不在 sapic，公开图直接指向源站。
        if image.source_url:
            return image.source_url
        link = _public_replica_link(image)
        if link:
            return link
    return public_url(image.sha)


def image_thumb(
    image: Image,
    album: Album | None = None,
    src: str | None = None,
) -> str | None:
    """List thumbnail: the image's backend link plus its processing suffix.

    A private bucket or local storage has no suffix to append, so it gets
    ``None`` and the list falls back to the original image. Videos use the
    backend's ``video_thumb_suffix`` (frame snapshot) and fall back the same way
    when it is unset. In ``raw-proxy`` / ``raw-jump`` mode the suffix cannot live
    on the published address (``/raw`` is sapic's own route), so ``?thumb=1`` is
    used and ``/raw`` appends the suffix to the storage URL before redirecting or
    relaying it.
    """
    link = _public_replica_link(image)
    if not link:
        return None
    backend = backend_row(image)
    suffix = thumb_suffix(backend, bool(image.is_video))
    if not suffix:
        return None
    if raw_link_mode():
        stable = public_url(image.sha)
        if src is not None and src != stable:
            return None
        return stable + "?thumb=1"
    if src is not None and src != link:
        return None
    return "%s%s" % (link, suffix)


def share_templates(
    src: str, filename: str = "", title: str = "", is_video: bool = False
) -> dict:
    """Copy-paste snippets, mirroring v1's ``gen_url_tpl`` output.

    The keys (``URL`` / ``HTML`` / ``Markdown`` / ``rST``) are part of the v1
    contract, so an old template or script keeps working. Video Markdown/rST
    use a ``<figure><iframe>`` like v1 did, because Markdown has no video syntax.
    """
    if is_video:
        frame = (
            "<figure><iframe src='%s' frameborder=0 "
            "allow='allowfullscreen'></iframe></figure>" % src
        )
        return {
            "URL": src,
            "HTML": "<video src='%s' title='%s' controls></video>" % (src, title),
            "rST": ".. raw:: html\n\n\t%s" % frame,
            "Markdown": frame,
        }
    return {
        "URL": src,
        "HTML": "<img src='%s' title='%s' alt='%s'>" % (src, title, filename),
        "rST": ".. image:: %s" % src,
        "Markdown": "![%s](%s)" % (filename, src),
    }


def serialize_image(
    image: Image,
    album: Album | None = None,
    with_thumb: bool = False,
) -> dict:
    src = image_src(image, album)
    return {
        "sha": image.sha,
        "filename": image.filename,
        "title": image.title,
        "size": image.size,
        "mime": image.mime,
        "is_video": bool(image.is_video),
        #: 上传时从文件头解析，外链登记与不可解析的载荷为 NULL。
        "width": image.width,
        "height": image.height,
        "visibility": image.visibility,
        #: NULL means "follow the album"; the effective value is for display.
        "plaza": image.plaza,
        "plaza_effective": effective_plaza(image, album),
        "tags": list(image.tags or []),
        "album_id": image.album_id,
        "album": (
            {
                "id": album.id,
                "name": album.name,
                "visibility": album.visibility,
                #: 系统相册（owner 为 NULL）的名称只是展示文案，前端按此标记翻译。
                "is_system": album.owner_id is None,
            }
            if album is not None
            else None
        ),
        "created_at": image.created_at,
        "expire_at": image.expire_at,
        #: 外链登记（未下载）的图片，UI 据此打标并提示删除不影响源站。
        "external": bool(image.source_url),
        "src": src,
        #: 列表页的缩略图直链：只有公开直链且后端配了处理后缀时才有值。
        #: ``src`` / ``tpl`` 始终是原图，分享出去的链接不能被缩小。
        "thumb": image_thumb(image, album, src=src) if with_thumb else None,
        #: 详情页的「分享代码」区块；模板里的地址就是上面的 src。
        "tpl": share_templates(
            src,
            filename=image.filename,
            title=image.title or "",
            is_video=bool(image.is_video),
        ),
    }


def album_serializer():
    """Serializer for image lists, plus a batch prefetch for its relations.

    Pass ``prefetch`` to :func:`sapic.utils.web.paginate` so a page costs a
    constant number of queries instead of two per row.
    """
    albums: dict[int, Album | None] = {}

    def prefetch(rows: list[Image]) -> None:
        if not rows:
            return
        for album_id in {row.album_id for row in rows if row.album_id}:
            albums[album_id] = Album.get_or_none(Album.id == album_id)

    def serialize(image: Image) -> dict:
        if image.album_id and image.album_id not in albums:
            albums[image.album_id] = Album.get_or_none(Album.id == image.album_id)
        #: 列表页与广场共用这个序列化器，缩略图只在这里输出；详情页与上传
        #: 响应走 ``serialize_image`` 的默认参数，只给原图。
        return serialize_image(image, albums.get(image.album_id), with_thumb=True)

    return serialize, prefetch


#: Remote fetches are http(s) only, hop-validated and size/time bounded, so the
#: endpoint cannot be used as a proxy into the intranet.
REMOTE_TIMEOUT = 10
REMOTE_MAX_REDIRECTS = 3
REMOTE_CHUNK_SIZE = 64 * 1024
REMOTE_USER_AGENT = "sapic/url-fetch"

#: 站点设置：URL 上传的服务端抓取直连失败后改走的代理（单个 http(s) 地址）。
UPLOAD_FETCH_PROXY_KEY = "upload_fetch_proxy"
#: 站点设置：除管理员外，允许使用上述代理的用户标签。
UPLOAD_FETCH_PROXY_LABELS_KEY = "upload_fetch_proxy_labels"

#: Content-Type 兜底：URL 里没有可用后缀时按响应头补一个，供后缀白名单校验。
MIME_EXTS = {
    "image/jpeg": ".jpg",
    "image/png": ".png",
    "image/gif": ".gif",
    "image/webp": ".webp",
    "image/bmp": ".bmp",
    "image/svg+xml": ".svg",
    "image/x-icon": ".ico",
    "image/vnd.microsoft.icon": ".ico",
    "image/heic": ".heic",
    "image/heif": ".heif",
    "image/avif": ".avif",
    "video/mp4": ".mp4",
    "video/webm": ".webm",
    "video/quicktime": ".mov",
    "video/x-m4v": ".m4v",
    "video/x-msvideo": ".avi",
}

#: HEIC/HEIF/AVIF 在部分 Python 与系统 mimetypes 里缺失，按后缀兜底。
EXTRA_MIMES = {
    ".heic": "image/heic",
    ".heif": "image/heif",
    ".avif": "image/avif",
}


class _NoRedirect(HTTPRedirectHandler):
    """Surface 3xx as ``HTTPError`` so every redirect hop gets validated."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _is_private_address(
    address: ipaddress.IPv4Address | ipaddress.IPv6Address,
) -> bool:
    """Whether an address belongs to a range we never let a user URL reach."""
    if isinstance(address, ipaddress.IPv6Address) and address.ipv4_mapped:
        address = address.ipv4_mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    )


def _checked_addresses(hostname: str) -> list[str] | None:
    """Resolve once and return the addresses a connection may dial.

    Every answer the resolver gives is checked, and the returned addresses are
    the ones the caller **must** connect to. Checking the name and then letting
    the transport resolve it again is a time-of-check/time-of-use gap: a domain
    that answers a public IP first and an internal one second (DNS rebinding)
    would pass the check and still reach the internal host. So there is no
    second lookup anywhere below this function.

    ``None`` means "cannot resolve here", which is exactly the case a proxy is
    configured for, so the caller may retry through it.
    """
    try:
        infos = socket.getaddrinfo(hostname, None, type=socket.SOCK_STREAM)
    except OSError:
        return None
    addresses: list[str] = []
    for info in infos:
        raw = info[4][0]
        if raw not in addresses:
            addresses.append(raw)
    for raw in addresses:
        try:
            address = ipaddress.ip_address(raw)
        except ValueError:
            raise ApiError("url host is not allowed", ErrorCode.FORBIDDEN, 403)
        if _is_private_address(address):
            raise ApiError("url host is not allowed", ErrorCode.FORBIDDEN, 403)
    return addresses or None


def _pinned_dial(addresses: list[str]):
    """``http.client`` connect hook that only dials pre-checked addresses.

    ``http.client`` passes the ``(host, port)`` it is about to dial; only the
    host is replaced, so the ``Host`` header and the TLS SNI (and therefore the
    certificate check) keep the name the URL asked for. One address failing to
    connect falls through to the next, all of which passed the check.
    """

    def dial(pair, timeout=None, source_address=None):
        error: OSError | None = None
        for address in addresses:
            try:
                return socket.create_connection(
                    (address, pair[1]), timeout, source_address
                )
            except OSError as exc:
                error = exc
        raise error or OSError("no address to connect")

    return dial


class _PinnedHTTPConnection(HTTPConnection):
    """Plain HTTP connection dialing a checked address instead of the name."""

    def __init__(self, host, addresses: list[str], **kwargs):
        super().__init__(host, **kwargs)
        self._create_connection = _pinned_dial(addresses)


class _PinnedHTTPSConnection(HTTPSConnection):
    """Same pinning over TLS: SNI and certificate checks still use the name."""

    def __init__(self, host, addresses: list[str], **kwargs):
        super().__init__(host, **kwargs)
        self._create_connection = _pinned_dial(addresses)


class _PinnedHTTPHandler(HTTPHandler):
    """``HTTPHandler`` whose connections are pinned to checked addresses."""

    def __init__(self, addresses: list[str]):
        super().__init__()
        self._addresses = addresses

    def http_open(self, req):
        return self.do_open(self._connection, req)

    def _connection(self, host, **kwargs):
        return _PinnedHTTPConnection(host, self._addresses, **kwargs)


class _PinnedHTTPSHandler(HTTPSHandler):
    """``HTTPSHandler`` with the same pinning."""

    def __init__(self, addresses: list[str]):
        super().__init__()
        self._addresses = addresses

    def https_open(self, req):
        #: 与标准库保持一致：``check_hostname`` 在 ``__init__`` 里已经落到
        #: context 上，这里只传 context（``HTTPSHandler`` 并没有同名属性）。
        return self.do_open(self._connection, req, context=self._context)

    def _connection(self, host, **kwargs):
        return _PinnedHTTPSConnection(host, self._addresses, **kwargs)


def _opener(proxy: str, addresses: list[str] | None = None):
    """Build the opener for one hop.

    ``addresses`` pins a direct connection to the addresses ``_checked_addresses``
    already approved. The ``ProxyHandler`` is always installed, with an empty
    mapping when no proxy is configured: that keeps a stray ``http_proxy``
    environment variable from silently routing (and re-resolving) the request
    past the check.
    """
    proxies = {"http": proxy, "https": proxy} if proxy else {}
    handlers: list = [_NoRedirect(), ProxyHandler(proxies)]
    if addresses:
        handlers.extend([_PinnedHTTPHandler(addresses), _PinnedHTTPSHandler(addresses)])
    return build_opener(*handlers)


def _is_ip_literal(hostname: str) -> bool:
    """Whether the URL names a host by address instead of by name.

    User supplied URLs must use a domain name: an address literal skips DNS
    entirely (so there is nothing to check and nothing to pin) and turns the
    feature into a port scanner for any address the server can route to.
    """
    try:
        ipaddress.ip_address(hostname.strip("[]"))
    except ValueError:
        return False
    return True


def fetch_proxy() -> str:
    """Proxy used when a direct fetch fails; empty means no proxy configured.

    A malformed value is only logged: settings are validated on write, so a bad
    value here means someone edited the table directly, and uploads must keep
    working (direct) instead of failing on every URL fetch.
    """
    raw = str(get_setting(UPLOAD_FETCH_PROXY_KEY, "") or "")
    try:
        return parse_proxy_url(raw)
    except ValueError as exc:
        logger.warning("ignore invalid %s: %s", UPLOAD_FETCH_PROXY_KEY, exc)
        return ""


def fetch_proxy_allowed(user) -> bool:
    """Whether this account may fall back to the outbound download proxy.

    Administrators always can; other signed-in accounts need one of the tags in
    ``upload_fetch_proxy_labels``. Untagged accounts match the reserved
    ``default`` tag, so new registrations can be granted too. Anonymous uploads
    stay direct — there is no account to authorise. The proxy resolves and
    connects on its own, so this is an explicit grant rather than a default
    for every user.
    """
    if user is None:
        return False
    if user.is_admin:
        return True
    allowed = get_setting(UPLOAD_FETCH_PROXY_LABELS_KEY) or []
    if not isinstance(allowed, (list, tuple)) or not allowed:
        return False
    labels = effective_labels(getattr(user, "labels", None))
    return any(
        isinstance(item, str) and item.strip().lower() in labels
        for item in allowed
    )


class _Unreachable(Exception):
    """An attempt another transport may still get through.

    Besides transport errors (DNS, connect, TLS, timeout) this also covers an
    HTTP error status and an unusable payload: a blocked or intercepted host
    often answers with 403 from an edge node, or with a 200 that carries an HTML
    interstitial instead of the image. The configured proxy is the escape hatch
    for exactly those cases, so they must reach the fallback instead of failing
    the upload. Policy errors (private address, bad scheme, redirect loop) stay
    ``ApiError``: no transport is allowed to fetch them.
    """

    def __init__(self, reason: str, detail: str = ""):
        super().__init__(detail or reason)
        #: Short machine-readable cause, surfaced in the API error message.
        self.reason = reason


def _open_once(
    url: str,
    timeout: int,
    headers: dict | None,
    allow_private: bool,
    proxy: str,
):
    """Get one URL over one transport (``proxy`` empty = direct).

    A user supplied URL is fetched in one shot: no redirects, no address
    literals. A redirect is a second request to an address the caller never
    named, and following it (directly or through the proxy) would sidestep the
    address check, so a 3xx is reported as a parameter error instead. Internal
    backend read URLs (``allow_private``, produced by sapic itself) still follow
    redirects hop by hop, since they are not attacker controlled.
    """
    hops = REMOTE_MAX_REDIRECTS if allow_private else 0
    target = url
    for hop in range(hops + 1):
        parsed = urlparse(target)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ApiError("only http(s) url is supported", ErrorCode.PARAM_ERROR)
        addresses: list[str] = []
        if not allow_private:
            if _is_ip_literal(parsed.hostname):
                raise ApiError(
                    "url host must be a domain name", ErrorCode.PARAM_ERROR
                )
            if not proxy:
                #: 解析一次就把地址定死（见 ``_checked_addresses``）；走代理时
                #: 由代理解析与连接，本地 DNS 结论不可信。
                resolved = _checked_addresses(parsed.hostname)
                if resolved is None:
                    #: 本地解析不了（外网域名常见）就交给代理兜底；没配代理时
                    #: 这一跳会对上层表现为「抓取失败」。
                    raise _Unreachable("cannot resolve %s" % parsed.hostname)
                addresses = resolved
        request_headers = {
            "User-Agent": REMOTE_USER_AGENT,
            "Accept": "image/*,video/*",
        }
        request_headers.update(headers or {})
        try:
            return _opener(proxy, addresses).open(
                Request(target, headers=request_headers), timeout=timeout
            )
        except HTTPError as exc:
            location = exc.headers.get("Location")
            code = exc.code
            exc.close()
            if code in (301, 302, 303, 307, 308) and location:
                if hop >= hops:
                    raise ApiError(
                        "url redirects are not followed", ErrorCode.PARAM_ERROR
                    ) from exc
                target = urljoin(target, location)
                continue
            #: 4xx/5xx 也可能是「这一跳被挡了」（反爬、地区限制），换代理再试。
            raise _Unreachable("http %s" % code) from exc
        except (URLError, OSError, ValueError) as exc:
            raise _Unreachable("network error", str(exc)) from exc
    raise ApiError("too many redirects", ErrorCode.PARAM_ERROR)


def _with_proxy_fallback(
    attempt, allow_private: bool = False, allow_proxy: bool = False
):
    """Run ``attempt(proxy)`` directly first, then once through the proxy.

    The proxy is a fallback, not a default route: a reachable source never pays
    for the detour. ``_Unreachable`` means "this transport produced nothing
    usable"; anything else (bad scheme, bad address, oversize payload) is a
    final answer and is never retried. Internal backend URLs
    (``allow_private``) stay on the direct path only.

    ``allow_proxy`` defaults to ``False`` so a caller that forgets it cannot
    hand a user supplied URL to the outbound proxy, which resolves and connects
    on its own and therefore sees none of the address checks below.
    """
    proxy = "" if allow_private or not allow_proxy else fetch_proxy()
    try:
        return attempt("")
    except _Unreachable as exc:
        if not proxy:
            raise ApiError(
                "remote fetch failed: %s" % exc.reason, ErrorCode.PARAM_ERROR
            ) from exc
        logger.info("direct url fetch failed (%s), retrying via proxy", exc.reason)
    try:
        return attempt(proxy)
    except _Unreachable as exc:
        raise ApiError(
            "remote fetch failed: %s" % exc.reason, ErrorCode.PARAM_ERROR
        ) from exc


def open_remote(
    url: str,
    timeout: int = REMOTE_TIMEOUT,
    headers: dict | None = None,
    allow_private: bool = False,
    allow_proxy: bool = False,
):
    """Open an http(s) URL for streaming.

    ``allow_private`` is for addresses the server produced itself (a storage
    backend read URL): a self-hosted MinIO on ``10.x`` has to work there. Never
    pass it for user supplied URLs — that is the SSRF guard.

    A user supplied URL is fetched directly; ``allow_proxy`` opts into the
    configured proxy as a fallback when the direct attempt produced nothing
    usable (network error or HTTP error status). The upload view grants it to
    administrators and to explicitly authorised user tags only, because a
    proxied fetch is resolved and connected by the proxy and so is outside
    every check this module makes.
    """

    def attempt(proxy_url: str):
        return _open_once(url, timeout, headers, allow_private, proxy_url)

    return _with_proxy_fallback(attempt, allow_private, allow_proxy)


def _read_media(
    url: str, max_bytes: int, timeout: int, proxy: str
) -> tuple[bytes, str, str]:
    """Download and validate one payload over one transport.

    A body that breaks off mid-transfer is reported as ``_Unreachable`` too: the
    direct path often gets a valid ``200`` header and then has the connection
    reset, and that is exactly the case where the proxy has to take over.
    """
    response = _open_once(url, timeout, None, False, proxy)
    parsed = urlparse(response.geturl() or url)
    mime = (response.headers.get_content_type() or "").lower()
    if not mime.startswith(("image/", "video/")):
        response.close()
        #: 被墙/反爬时常见 200 + text/html 的拦截页，这种响应「拿得到但用不了」。
        raise _Unreachable("unexpected content type %s" % (mime or "unknown"))

    length = response.headers.get("Content-Length")
    if length and length.isdigit() and int(length) > max_bytes:
        response.close()
        raise ApiError("file exceeds the size limit", ErrorCode.PARAM_ERROR, 413)

    chunks: list[bytes] = []
    total = 0
    with closing(response):
        try:
            while True:
                chunk = response.read(REMOTE_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise ApiError(
                        "file exceeds the size limit", ErrorCode.PARAM_ERROR, 413
                    )
                chunks.append(chunk)
        except (OSError, HTTPException) as exc:
            raise _Unreachable("network error", str(exc)) from exc

    name = unquote(parsed.path.rsplit("/", 1)[-1]) or "remote"
    suffix = splitext(name)[-1].lower()
    if suffix not in IMAGE_EXTS and suffix not in VIDEO_EXTS:
        name = "%s%s" % (splitext(name)[0] or "remote", MIME_EXTS.get(mime, ""))
    return b"".join(chunks), name, mime


def download_image(
    url: str, max_bytes: int, timeout: int = REMOTE_TIMEOUT, allow_proxy: bool = False
) -> tuple[bytes, str, str]:
    """Fetch a remote payload as ``(stream, filename, mime)``.

    This is the user-facing path: name only (no address literals), no redirects,
    and the outbound proxy only when ``allow_proxy`` says the caller is allowed
    to use it (administrators and explicitly authorised user tags).
    """

    def attempt(proxy_url: str):
        return _read_media(url, max_bytes, timeout, proxy_url)

    return _with_proxy_fallback(attempt, allow_proxy=allow_proxy)


def process_stream(
    stream: bytes, filename: str, mime: str = ""
) -> tuple[bytes, str, str]:
    """Run the ``upimg_stream_processor`` hooks on non-video payloads.

    Mirrors v1: a successful hook may replace the bytes and the suffix (e.g.
    ``imgproc``), so the stored name and the mime follow the payload that is
    actually written. Video payloads are never processed.
    """
    suffix = splitext(filename)[-1].lower()
    if suffix in VIDEO_EXTS:
        return stream, filename, mime

    processed = stream
    #: 处理器按钩子各自的配置运行（如 imgproc 的 quality）。
    for result in get_hook_manager().call(
        "upimg_stream_processor",
        stream=processed,
        suffix=suffix,
        with_config=True,
    ):
        data = result.get("data")
        if result.get("code") != 0 or not isinstance(data, dict):
            continue
        payload = data.get("stream")
        if not payload:
            continue
        processed = payload
        new_suffix = str(result.get("suffix") or "").lower()
        if new_suffix and new_suffix != suffix:
            filename = "%s%s" % (filename[: -len(suffix)], new_suffix)
            suffix = new_suffix
            mime = (
                guess_type(filename)[0]
                or EXTRA_MIMES.get(suffix, "")
                or mime
            )
    return processed, filename, mime


def expire_limit_seconds() -> int:
    """Site-wide cap for requested lifetimes; ``0`` means unlimited."""
    try:
        days = int(get_setting(EXPIRE_MAX_KEY, 0) or 0)
    except (TypeError, ValueError):
        return 0
    return days * DAY_SECONDS if days > 0 else 0


def expire_default_seconds() -> int:
    """Lifetime applied when the client does not ask for one."""
    try:
        days = int(get_setting(EXPIRE_DEFAULT_KEY, 0) or 0)
    except (TypeError, ValueError):
        days = 0
    seconds = days * DAY_SECONDS if days > 0 else 0
    limit = expire_limit_seconds()
    if not seconds:
        #: 上限本身已禁止永久图片时，未指定就按上限处理，否则规则形同虚设。
        return limit
    return min(seconds, limit) if limit else seconds


def resolve_expire_seconds(raw) -> int:
    """Validate the ``expire`` upload parameter (seconds, ``0``/empty = default).

    Returns the lifetime in seconds; ``0`` means the image never expires.
    """
    if raw in (None, "", 0, "0"):
        return expire_default_seconds()
    try:
        seconds = int(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError("invalid expire", ErrorCode.PARAM_ERROR) from exc
    if seconds <= 0:
        raise ApiError("invalid expire", ErrorCode.PARAM_ERROR)
    limit = expire_limit_seconds()
    if limit and seconds > limit:
        raise ApiError(
            "expire exceeds the site limit of %d days" % (limit // DAY_SECONDS),
            ErrorCode.PARAM_ERROR,
        )
    return seconds


def resolve_expire_at(raw) -> int | None:
    """Validate an absolute ``expire_at`` for PATCH; ``None`` clears it."""
    if raw in (None, "", 0, "0"):
        return None
    try:
        timestamp = int(raw)
    except (TypeError, ValueError) as exc:
        raise ApiError("invalid expire_at", ErrorCode.PARAM_ERROR) from exc
    moment = now()
    #: 过去的时间等于「立即删除」，让调用方用 DELETE 表达这个意图。
    if timestamp <= moment:
        raise ApiError("expire_at must be in the future", ErrorCode.PARAM_ERROR)
    limit = expire_limit_seconds()
    if limit and timestamp > moment + limit:
        raise ApiError(
            "expire_at exceeds the site limit of %d days" % (limit // DAY_SECONDS),
            ErrorCode.PARAM_ERROR,
        )
    return timestamp


def uploads_enabled() -> bool:
    """Site-wide kill switch for *new* uploads.

    Only the upload view consults this: reading, editing, deleting existing
    images and the background replicas / purge jobs must keep working while the
    site is frozen, so do not move this check into ``create_image`` or
    ``save_object``.
    """
    return bool(get_setting("upload_enabled", True))


def anonymous_upload_allowed() -> bool:
    """Anonymous uploads are on when the site setting says so."""
    return bool(get_setting("allow_anonymous_upload", False))


def allowed_suffixes() -> set[str]:
    """Site-level extension whitelist; empty means "no extra restriction"."""
    raw = str(get_setting("upload_allowed_ext", "") or "")
    return {
        "." + item.strip().lower().lstrip(".")
        for item in raw.split(",")
        if item.strip()
    }


def size_limit_mb(filename: str) -> int:
    """Per-type single file limit: videos and images have separate budgets."""
    video = splitext(filename)[-1].lower() in VIDEO_EXTS
    key = "upload_video_max_size" if video else "upload_image_max_size"
    default = 20 if video else 10
    try:
        return int(get_setting(key, default) or default)
    except (TypeError, ValueError):
        return default


def fetch_limit_mb() -> int:
    """Cap for a URL fetch, where the media type is unknown until downloaded."""
    return max(size_limit_mb("probe.mp4"), size_limit_mb("probe.png"))


def check_upload_limits(filename: str, size: int) -> None:
    """Enforce the site settings that apply to every upload."""
    suffix = splitext(filename)[-1].lower()
    allowed = allowed_suffixes()
    if allowed and suffix not in allowed:
        raise ApiError("file type is not allowed", ErrorCode.PARAM_ERROR)
    if suffix in VIDEO_EXTS and not get_setting("allow_video", True):
        raise ApiError("video upload is disabled", ErrorCode.FORBIDDEN, 403)

    limit_mb = size_limit_mb(filename)
    if size > limit_mb * 1024 * 1024:
        raise ApiError("file exceeds %d MB" % limit_mb, ErrorCode.PARAM_ERROR, 413)


def _user_usage(owner) -> tuple[int, int]:
    """Live bytes and image count currently held by ``owner``."""
    live = (Image.owner == owner) & live_condition()
    used_bytes = Image.select(fn.COALESCE(fn.SUM(Image.size), 0)).where(live).scalar()
    used_count = Image.select(fn.COUNT(Image.id)).where(live).scalar()
    return int(used_bytes or 0), int(used_count or 0)


def _tag_quota_caps(owner) -> tuple[int | None, int | None]:
    """Tightest per-tag caps applying to ``owner``, one value per dimension.

    The account's effective tags are matched against the ``label_upload_quota_map``
    setting; a tag with several caps contributes its own value and the smallest
    (strictest) one wins. ``None`` means that dimension is not capped by any tag.
    """
    mapping = get_setting("label_upload_quota_map") or {}
    if not isinstance(mapping, dict) or not mapping:
        return None, None
    labels = effective_labels(getattr(owner, "labels", None))
    byte_cap: int | None = None
    count_cap: int | None = None
    for label, spec in mapping.items():
        if not isinstance(spec, dict) or label not in labels:
            continue
        for kind in ("bytes", "count"):
            raw = spec.get(kind)
            if not isinstance(raw, int) or isinstance(raw, bool) or raw <= 0:
                continue
            if kind == "bytes":
                byte_cap = raw if byte_cap is None else min(byte_cap, raw)
            else:
                count_cap = raw if count_cap is None else min(count_cap, raw)
    return byte_cap, count_cap


def _tightest(a, b):
    """The stricter of two optional limits; ``None`` is treated as no limit."""
    if a is None:
        return b
    if b is None:
        return a
    return min(a, b)


def check_upload_quota(owner, size: int) -> None:
    """Reject an upload that would push ``owner`` past a configured cap.

    Caps are cumulative: the bytes/count already in the account plus the
    incoming image must stay within the tightest applicable limit. Two sources
    combine — a per-user cap on the ``users`` row and per-tag caps from the
    ``label_upload_quota_map`` setting — and each dimension takes the smaller
    (stricter) limit. Anonymous uploads have neither, so they are exempt.

    ``size`` is the incoming payload's byte length before post-processing, which
    overestimates the stored size and therefore errs on the safe side.
    """
    if owner is None:
        return
    used_bytes, used_count = _user_usage(owner)
    tag_bytes, tag_count = _tag_quota_caps(owner)
    byte_cap = _tightest(owner.upload_quota_bytes, tag_bytes)
    count_cap = _tightest(owner.upload_quota_count, tag_count)
    if byte_cap is not None and used_bytes + size > byte_cap:
        raise ApiError("upload quota exceeded", ErrorCode.FORBIDDEN, 403)
    if count_cap is not None and used_count + 1 > count_cap:
        raise ApiError("upload quota exceeded", ErrorCode.FORBIDDEN, 403)


def create_image(
    owner,
    filename: str,
    stream: bytes,
    mime: str = "",
    album: Album | None = None,
    title: str = "",
    expire: int = 0,
    upload_path: str | None = None,
) -> Image:
    """Persist an object and its metadata on the primary backend."""
    #: secure_filename 会剥掉中文等非 ASCII 字符（"截图.png" -> "png"），
    #: 主体与后缀分开清洗，避免后缀被一起吞掉导致类型判定失败。
    name, ext = splitext(filename or "")
    stem = secure_filename(name)
    if not stem:
        #: 名字整段被清空时用时间戳+随机串兜底，避免所有中文名都撞成同一个 key。
        stem = "%s%s" % (
            datetime.now().strftime("%Y%m%d%H%M%S"),
            uuid4().hex[:6],
        )
    ext = secure_filename(ext.lstrip(".")).lower()
    filename = f"{stem}.{ext}" if ext else stem
    suffix = f".{ext}" if ext else ""
    if suffix not in IMAGE_EXTS and suffix not in VIDEO_EXTS:
        raise ApiError("unsupported file type", ErrorCode.PARAM_ERROR)
    #: SVG 能在同源执行脚本：默认白名单不含它，只有管理员显式加回
    #: ``upload_allowed_ext`` 才允许落盘（头像等其它入口也走这里）。
    if suffix == ".svg" and suffix not in allowed_suffixes():
        raise ApiError("file type is not allowed", ErrorCode.PARAM_ERROR)
    if not stream:
        raise ApiError("empty file", ErrorCode.PARAM_ERROR)

    #: 先剥掉 EXIF/XMP 再处理：落盘的字节里不留拍摄时间、相机与 GPS。
    stream = strip_metadata(stream, suffix)
    stream, filename, mime = process_stream(stream, filename, mime)
    suffix = splitext(filename)[-1].lower()
    if not stream:
        raise ApiError("empty file", ErrorCode.PARAM_ERROR)
    #: 尺寸取「实际落盘」的字节：imgproc 之类的处理器可能换掉格式。
    dimensions = image_size(stream, suffix)
    if suffix in EXTRA_MIMES:
        mime = EXTRA_MIMES[suffix]
    elif not mime:
        mime = guess_type(filename)[0] or ""

    sha = make_sha(filename)
    object_name = object_name_for(filename, stream, sha)
    upload_path = upload_path or upload_path_for(owner)
    #: 单后端：标签命中优先，否则管理员指定的兜底后端；两者都不可用即 503。
    backend = resolve_upload_backend(owner)

    result = save_object(backend, sha, object_name, stream, upload_path)
    if result.get("code") != 0:
        #: 驱动的异常可能带本机路径或桶名，只进日志；响应给通用消息。
        logger.warning(
            "storage save failed for %s: %s",
            object_name,
            result.get("message") or result.get("msg") or "unknown error",
        )
        raise ApiError("storage save failed", ErrorCode.SERVICE_UNAVAILABLE, 503)

    #: 权限以相册为维度，任何图片都必须有归属相册。
    album = album if album is not None else resolve_album(owner)

    expire_at = now() + expire if expire and expire > 0 else None
    try:
        with db.atomic():
            image = Image.create(
                sha=sha,
                owner=owner,
                album=album,
                filename=filename,
                title=(title or "")[:255],
                mime=(mime or "")[:64],
                is_video=suffix in VIDEO_EXTS,
                width=dimensions[0] if dimensions else None,
                height=dimensions[1] if dimensions else None,
                status=STATUS_ENABLED,
                visibility=None,
                backend_id=backend["id"],
                object_key=result.get("path") or "",
                object_url=result.get("src"),
                size=result.get("size") or len(stream),
                etag=result.get("etag"),
                store_state=STATE_OK,
                created_at=now(),
                updated_at=now(),
                expire_at=expire_at,
            )
    except Exception:
        #: Best-effort compensation to avoid orphaned objects.
        runtime = driver_backend(backend)
        get_hook_manager().call(
            "upimg_delete",
            include=[backend["hook_name"]],
            sha=sha,
            upload_path="",
            filename=filename,
            basedir=(runtime.get("config") or {}).get("root", ""),
            save_result=result,
            backend=runtime,
        )
        raise
    return image


#: Imported links must be absolute https: a plain-http origin would let a
#: visitor's browser (and the relay) talk to something we refuse to fetch.
EXTERNAL_SCHEMES = ("https",)

#: Imported link length cap; long enough for signed CDN URLs.
EXTERNAL_MAX_LENGTH = 1024


def validate_external_url(url: str) -> str:
    """Check a link *before* it is registered, without fetching it.

    The bytes stay at the origin, so nothing is downloaded here, but the record
    outlives the request: a public image later 302s visitors to the origin and a
    private one is relayed by ``/raw/<sha>``. Refusing plain http, address
    literals and names that resolve into the intranet keeps the stored URL from
    aiming at something this server must never talk to. The relay checks again
    at fetch time (and pins the address it dialled), so this is a cheap first
    gate rather than the only one; a name the server cannot resolve right now is
    accepted, because the origin may sit behind a DNS split we cannot see.

    Returns the stripped URL; raises :class:`ApiError` when it is not usable.
    """
    url = (url or "").strip()
    if len(url) > EXTERNAL_MAX_LENGTH:
        raise ApiError("url is too long", ErrorCode.PARAM_ERROR)
    parsed = urlparse(url)
    if parsed.scheme.lower() not in EXTERNAL_SCHEMES or not parsed.netloc:
        raise ApiError("url must be an absolute https link", ErrorCode.PARAM_ERROR)
    try:
        parsed.port
    except ValueError as exc:
        raise ApiError("url has an invalid port", ErrorCode.PARAM_ERROR) from exc
    if "@" in parsed.netloc:
        #: 带凭据的地址会被浏览器 302 与日志一起带走，也没有正当用途。
        raise ApiError("url must not carry credentials", ErrorCode.PARAM_ERROR)
    host = parsed.hostname or ""
    if not host:
        raise ApiError("url must be an absolute https link", ErrorCode.PARAM_ERROR)
    if _is_ip_literal(host):
        raise ApiError("url host must be a domain name", ErrorCode.PARAM_ERROR)
    #: 解析一次做内网校验：正常解析就复用结论，解析不了（含离线环境）放行，
    #: 真正的连接由 ``/raw`` 转发时的 ``_open_once`` 再校验一遍。
    _checked_addresses(host)
    return url


def create_external_image(
    owner,
    url: str,
    filename: str = "",
    title: str = "",
    album: Album | None = None,
) -> Image:
    """Register an external link without downloading the file.

    The bytes stay at the origin: public images link straight to the source and
    private ones are relayed through ``/raw/<sha>``. No replica row is written,
    so deleting the record never touches the source.
    """
    url = validate_external_url(url)
    parsed = urlparse(url)

    name = secure_filename(filename or posix_basename(parsed.path))
    if not name:
        name = "external"
    suffix = splitext(name)[-1].lower()
    mime = (
        EXTRA_MIMES.get(suffix)
        or guess_type(name)[0]
        or guess_type(parsed.path)[0]
        or ""
    )
    #: 登记外链和本地上传同一口径：站点白名单之外的格式（默认含 SVG）不收录。
    allowed = allowed_suffixes()
    if allowed and suffix and suffix not in allowed:
        raise ApiError("file type is not allowed", ErrorCode.PARAM_ERROR)

    if owner is not None and Image.get_or_none(
        (Image.owner == owner)
        & (Image.source_url == url)
        & (Image.status == STATUS_ENABLED)
        & not_expired()
    ):
        raise ApiError("link already imported", ErrorCode.CONFLICT, 409)

    return Image.create(
        sha=make_sha(name),
        owner=owner,
        album=album if album is not None else resolve_album(owner),
        filename=name[:255],
        title=(title or "")[:255],
        size=0,
        mime=(mime or "")[:64],
        is_video=suffix in VIDEO_EXTS,
        status=STATUS_ENABLED,
        visibility=None,
        source_url=url,
        created_at=now(),
        updated_at=now(),
    )


def effective_visibility(image: Image) -> str:
    """Single-image visibility wins; otherwise the album decides."""
    if image.visibility:
        return image.visibility
    if image.album is not None:
        return image.album.visibility
    return VISIBILITY_PUBLIC


def can_view(user, image: Image) -> bool:
    if user is not None and (user.is_admin or image.owner_id == user.id):
        return True

    #: 审核拦截（先发后审）对其他人立即隐藏；本人与管理员仍看得到，才能处理。
    if image.review_state == REVIEW_BLOCK:
        return False
    visibility = effective_visibility(image)
    if visibility == VISIBILITY_PUBLIC:
        return True
    #: ``shared`` 只来自相册，授权记录按相册发放，单图不会单独共享。
    if visibility == "shared" and image.album is not None:
        return share_for(user, image.album) is not None
    return False


def effective_plaza(image: Image, album: Album | None = None) -> bool:
    """Single-image flag wins; otherwise the album's plaza switch decides."""
    if image.plaza is not None:
        return bool(image.plaza)
    if album is None:
        album = image.album
    return bool(album.plaza) if album is not None else False


def public_visibility_condition():
    """Effective visibility is public (image override or album)."""
    return (Image.visibility == VISIBILITY_PUBLIC) | (
        Image.visibility.is_null()
        & ((Image.album.is_null()) | (Album.visibility == VISIBILITY_PUBLIC))
    )


def public_condition():
    """Effective visibility is public (image override or album) and not blocked."""
    return public_visibility_condition() & (
        #: ``NULL != 'block'`` 在三种数据库里都不成立，必须显式带上 NULL 分支。
        Image.review_state.is_null() | (Image.review_state != REVIEW_BLOCK)
    )


def visible_query(user, all_images: bool = False):
    """Images listed for ``user``: their own plus the albums shared with them.

    Public visibility is deliberately absent: ``GET /api/v2/images`` is the
    personal library, so another user's public album must not leak into it.
    Public exposure is the plaza's job and requires an explicit publish.

    An admin can opt into the whole instance with ``all_images`` (the gallery's
    "show every image" switch), but it is never the default: the moderation view
    must be an explicit click, not what the page opens with. Even there only
    *public* images are listed -- the switch must not turn into a way to browse
    other people's private albums.
    """
    query = (
        Image.select(Image)
        .join(Album, JOIN.LEFT_OUTER, on=(Image.album == Album.id))
        .where(live_condition())
    )

    if user is None:
        #: 接口本身已要求登录，这里只是防御性兜底：匿名没有图库。
        return query.where(False)
    if all_images and user.is_admin:
        #: 全站视图只放大到「公开」这一层，私有/共享相册里的图必须留在库里。
        return query.where(public_condition())
    shared_albums = AlbumShare.select(AlbumShare.album).where(
        (AlbumShare.grantee == user)
        & (AlbumShare.expires_at.is_null() | (AlbumShare.expires_at > now()))
    )
    return query.where(
        (Image.owner == user) | (Image.album.in_(shared_albums))
    )


def plaza_query():
    """Public images the owner published to the plaza.

    Publishing is an exposure switch, not a permission: flagged images keep
    their own visibility, so non-public ones stay out of the listing.
    """
    return (
        Image.select(Image)
        .join(Album, JOIN.LEFT_OUTER, on=(Image.album == Album.id))
        .where(
            live_condition()
            & public_condition()
            & (
                (Image.plaza.is_null(False) & Image.plaza)
                | (Image.plaza.is_null() & Album.plaza)
            )
        )
    )


def album_image_count(album: Album) -> int:
    return (
        Image.select(fn.COUNT(Image.id))
        .where((Image.album == album) & live_condition())
        .scalar()
        or 0
    )


def user_image_counts(user_ids: list[int]) -> dict[int, int]:
    """Live image count per owner, for a batch of user ids in one query.

    Owners without any live image are absent from the mapping, so callers
    should default missing keys to zero.
    """
    ids = [int(uid) for uid in user_ids]
    if not ids:
        return {}
    rows = (
        Image.select(Image.owner.alias("owner_id"), fn.COUNT(Image.id).alias("total"))
        .where(Image.owner.in_(ids) & live_condition())
        .group_by(Image.owner)
    )
    return {row.owner_id: row.total for row in rows}


def delete_image(image: Image) -> None:
    """Soft delete metadata, then remove the single stored object."""
    #: 先失效 /raw 的解析缓存：删除后不能再有 30 秒的 302 窗口。
    invalidate_raw(image.sha)
    #: 私有图的本机字节缓存同样立刻删掉，不能等 TTL 自然过期。
    invalidate_raw_cache(image.sha)
    image.status = STATUS_DELETED
    image.deleted_at = now()
    image.updated_at = now()
    image.save(only=[Image.status, Image.deleted_at, Image.updated_at])

    if image.store_state == STATE_OK and not image.source_url:
        delete_object(image)


def expired_query():
    """Enabled images whose ``expire_at`` has been reached."""
    return Image.select(Image).where(
        (Image.status == STATUS_ENABLED)
        & Image.expire_at.is_null(False)
        & (Image.expire_at <= now())
    )


def purge_image(image: Image) -> None:
    """Delete an expired image for good: files first, then the row.

    Expiry means "gone", not "hidden", so the metadata is dropped instead of
    being soft deleted: the sha is never reused, and keeping dead rows only
    makes the sweeper's ``WHERE`` slower.
    """
    delete_image(image)
    image.delete_instance()


def purge_expired(limit: int = SWEEP_BATCH) -> int:
    """Hard delete up to ``limit`` expired images, returning how many went."""
    removed = 0
    for image in list(expired_query().order_by(Image.expire_at).limit(limit)):
        purge_image(image)
        removed += 1
    return removed


def purge_user_images(user_id: int, limit: int = 100) -> int:
    """Hard delete up to ``limit`` live images owned by ``user_id``.

    Bounded on purpose: this runs inside a scheduler job, so a demo account
    with a huge history is drained over several ticks instead of blocking the
    leader for one long pass.
    """
    rows = list(
        Image.select()
        .where((Image.owner == user_id) & (Image.status != STATUS_DELETED))
        .limit(limit)
    )
    for image in rows:
        purge_image(image)
    return len(rows)


def sweep_expired(interval: int = SWEEP_INTERVAL, limit: int = SWEEP_BATCH) -> int:
    """Opportunistic cleanup so expiry works without a cron job.

    Called from a ``before_request`` hook, hence the per-process throttle: at
    most one small batch every ``interval`` seconds. Failures are logged and
    swallowed, a broken storage driver must never break a request.
    """
    global _last_sweep
    moment = monotonic()
    if _last_sweep is not None and moment - _last_sweep < interval:
        return 0
    #: 先记时间戳：清理本身报错也不会让每个请求都重试一次。
    _last_sweep = moment
    try:
        return purge_expired(limit)
    except Exception:  # pragma: no cover - defensive
        logger.exception("failed to purge expired images")
        return 0
