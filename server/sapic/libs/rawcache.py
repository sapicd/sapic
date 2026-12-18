# -*- coding: utf-8 -*-
"""sapic.libs.rawcache

Local disk byte cache for relayed private images served by ``/raw``.

Only complete image responses from a storage relay are cached: videos and
Range requests bypass the cache, and ``/raw`` still checks ``can_view`` before
touching it. Entries are content-addressed by the image's storage coordinates
so changing backend or object key can never serve an old payload.
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from flask import current_app, has_app_context

from ..basis.vars import DATA_DIR

logger = logging.getLogger(__name__)

#: Safe cache-key characters; sha1.<timestamp>.<digest> fits this range.
_KEY_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
#: Cache data and its tiny JSON sidecar (original Content-Type).
DATA_SUFFIX = ".bin"
META_SUFFIX = ".json"
#: Incomplete temp files older than this are swept during prune.
STALE_TEMP_SECONDS = 3600


def _config(name: str, default):
    if has_app_context():
        return current_app.config.get(name, default)
    return default


def _cache_root() -> Path:
    root = _config("RAW_CACHE_DIR", os.path.join(DATA_DIR, "cache", "raw"))
    return Path(root)


def enabled() -> bool:
    return bool(_config("RAW_CACHE_ENABLED", True))


def eligible(image, public: bool, backend) -> bool:
    """Whether this image may use the disk cache at all.

    Private images and relayed private-bucket images qualify; videos never do.
    External ``source_url`` objects are excluded by the caller (origin bytes
    can change without a new sha).
    """
    if not enabled() or getattr(image, "is_video", False):
        return False
    if not public:
        return True
    return getattr(backend, "visibility", "") == "private"


def _safe_sha(sha: str) -> str | None:
    return sha if sha and _KEY_RE.fullmatch(sha) else None


def _entry_id(image, backend, thumb: bool) -> str:
    raw = "%s|%s|%s|%d" % (
        getattr(image, "backend_id", "") or "",
        getattr(image, "object_key", "") or "",
        getattr(backend, "visibility", "") or "",
        1 if thumb else 0,
    )
    return sha256(raw.encode("utf-8")).hexdigest()[:32]


def _shard(sha: str) -> str:
    """Directory shard prefix: ``sha1...`` lands in ``sha/``."""
    return sha[:3]


def _paths(image, backend, thumb: bool) -> tuple[Path, Path] | None:
    sha = _safe_sha(getattr(image, "sha", "") or "")
    if sha is None:
        return None
    entry = _entry_id(image, backend, thumb)
    directory = _cache_root() / _shard(sha) / sha
    return (
        directory / (entry + DATA_SUFFIX),
        directory / (entry + META_SUFFIX),
    )


def _meta_for(data_path: Path) -> Path:
    return data_path.with_suffix(META_SUFFIX)


def _remove(path: Path, meta: Path | None = None) -> None:
    for item in (path, meta):
        if item is None:
            continue
        try:
            item.unlink(missing_ok=True)
        except OSError:
            logger.warning("failed to remove raw cache file %s", item)


def lookup(image, backend, thumb: bool = False) -> tuple[Path, str] | None:
    """Return ``(path, content_type)`` for a fresh cache entry, else ``None``."""
    paths = _paths(image, backend, thumb)
    if paths is None:
        return None
    data_path, meta_path = paths
    try:
        stat = data_path.stat()
    except OSError:
        return None
    ttl = int(_config("RAW_CACHE_TTL", 7 * 24 * 3600))
    if ttl > 0 and time.time() - stat.st_mtime > ttl:
        _remove(data_path, meta_path)
        return None
    if stat.st_size <= 0:
        _remove(data_path, meta_path)
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        _remove(data_path, meta_path)
        return None
    content_type = str(meta.get("content_type") or "") if isinstance(meta, dict) else ""
    return data_path, content_type


def _write_meta(tmp_path: Path, data_path: Path, meta_path: Path,
                content_type: str, size: int) -> None:
    meta_tmp = data_path.with_name(data_path.name + "." + uuid4().hex + ".meta.tmp")
    try:
        with open(meta_tmp, "w", encoding="utf-8") as fp:
            json.dump(
                {"content_type": content_type, "size": size}, fp,
                ensure_ascii=False,
            )
        data_path.parent.mkdir(parents=True, exist_ok=True)
        os.replace(tmp_path, data_path)
        try:
            os.replace(meta_tmp, meta_path)
        except OSError:
            _remove(data_path)
            raise
    finally:
        try:
            meta_tmp.unlink(missing_ok=True)
        except OSError:
            pass


def _prune(root: Path, max_bytes: int, ttl: int) -> None:
    """Drop expired entries and keep the cache directory under its byte cap."""
    if not root.is_dir():
        return
    now = time.time()
    entries: list[tuple[float, int, Path]] = []
    total = 0
    try:
        for directory, _dirs, files in os.walk(root):
            for name in files:
                path = Path(directory) / name
                if name.endswith(".tmp"):
                    try:
                        if now - path.stat().st_mtime > STALE_TEMP_SECONDS:
                            path.unlink(missing_ok=True)
                    except OSError:
                        pass
                    continue
                if not name.endswith(DATA_SUFFIX):
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                if ttl > 0 and now - stat.st_mtime > ttl:
                    _remove(path, _meta_for(path))
                    continue
                entries.append((stat.st_mtime, stat.st_size, path))
                total += stat.st_size
    except OSError:
        logger.warning("failed to scan raw cache directory", exc_info=True)
        return
    if total <= max_bytes:
        return
    entries.sort(key=lambda item: item[0])
    for _mtime, size, path in entries:
        if total <= max_bytes:
            break
        _remove(path, _meta_for(path))
        total -= size


def attach(response, image, backend, thumb: bool = False,
           content_type: str = ""):
    """Tee a 200 relay response into the cache while streaming it.

    Any failure (disk full, aborted client, oversized body) degrades back to
    pure relaying; the response itself is never turned into an error.
    """
    if response is None or response.status_code != 200:
        return response
    paths = _paths(image, backend, thumb)
    if paths is None:
        return response
    data_path, meta_path = paths
    max_bytes = int(_config("RAW_CACHE_FILE_BYTES", 30 * 1024 * 1024))
    #: Snapshot config before the generator runs: streaming may outlive the
    #: request/app context in some servers and test clients.
    root = _cache_root()
    max_total = int(_config("RAW_CACHE_BYTES", 1024 * 1024 * 1024))
    ttl = int(_config("RAW_CACHE_TTL", 7 * 24 * 3600))
    length = response.headers.get("Content-Length")
    if length:
        try:
            if int(length) > max_bytes:
                return response
        except (TypeError, ValueError):
            pass
    body = response.response
    if body is None:
        return response
    try:
        iterator = iter(body)
    except TypeError:
        return response
    if content_type == "":
        content_type = response.headers.get("Content-Type") or ""

    def generate():
        tmp_path: Path | None = None
        handle = None
        written = 0
        failed = False
        try:
            try:
                data_path.parent.mkdir(parents=True, exist_ok=True)
                tmp_path = data_path.with_name(
                    data_path.name + "." + uuid4().hex + ".tmp"
                )
                handle = open(tmp_path, "wb")
            except OSError:
                logger.warning("raw cache open failed; streaming only", exc_info=True)
                failed = True
                tmp_path = None
                handle = None
            for chunk in iterator:
                if not failed and chunk:
                    written += len(chunk)
                    if written > max_bytes:
                        failed = True
                        if handle is not None:
                            handle.close()
                            handle = None
                        if tmp_path is not None:
                            _remove(tmp_path)
                            tmp_path = None
                    else:
                        try:
                            handle.write(chunk)
                        except OSError:
                            logger.warning(
                                "raw cache write failed; streaming only",
                                exc_info=True,
                            )
                            failed = True
                            if handle is not None:
                                handle.close()
                                handle = None
                            if tmp_path is not None:
                                _remove(tmp_path)
                                tmp_path = None
                yield chunk
            if not failed and tmp_path is not None and written > 0:
                if handle is not None:
                    handle.close()
                    handle = None
                try:
                    _write_meta(
                        tmp_path, data_path, meta_path,
                        content_type, written,
                    )
                    tmp_path = None
                    _prune(root, max_total, ttl)
                except OSError:
                    logger.warning(
                        "raw cache finalize failed", exc_info=True
                    )
        finally:
            if handle is not None:
                try:
                    handle.close()
                except OSError:
                    pass
            if tmp_path is not None:
                _remove(tmp_path)
            close = getattr(iterator, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:
                    pass

    response.response = generate()
    return response


def invalidate(sha: str) -> None:
    """Delete every cached variant of one image (called on delete/purge)."""
    safe = _safe_sha(sha or "")
    if safe is None:
        return
    directory = _cache_root() / _shard(safe) / safe
    try:
        if directory.is_dir():
            for entry in directory.iterdir():
                _remove(entry)
            directory.rmdir()
            parent = directory.parent
            if parent.is_dir() and not any(parent.iterdir()):
                parent.rmdir()
    except OSError:
        logger.warning("failed to clear raw cache for %s", sha)
