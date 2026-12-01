# -*- coding: utf-8 -*-
"""sapic.libs.access

IP and User-Agent based access control, applied site-wide to every request
via ``before_request``.

- IP allow/deny (``ip_access_mode`` / ``ip_access_list``)
- User-Agent filtering (``ua_control_enabled`` / ``ua_allow_empty`` /
  ``ua_block_keywords``)

``request.remote_addr`` is what gets classified, so behind a reverse proxy the
deployment needs ``sapic_proxyfix=1`` (``X-Forwarded-For``) for this to see the
real client instead of the proxy address.
"""

from __future__ import annotations

import ipaddress
import re

from flask import request

from ..basis.errors import ApiError, ErrorCode
from .settings import get_setting

#: ``off`` (no rule) / ``allow`` (only the listed addresses) / ``deny`` (all but).
MODES = ("off", "allow", "deny")
#: Hard cap on the list size: it is evaluated on every image request.
MAX_ENTRIES = 500

_SPLIT_RE = re.compile(r"[,\s]+")


def clean_mode(value) -> str:
    """Validate the admin supplied mode; unknown values are a client error."""
    text = str(value or "").strip().lower() or "off"
    if text not in MODES:
        raise ApiError("invalid ip mode: %s" % text, ErrorCode.PARAM_ERROR)
    return text


def validate_ip_list(value) -> str:
    """Normalize ``value`` into a comma separated list of networks.

    Raises ``ApiError`` for anything unparsable so a broken rule is rejected on
    save rather than silently dropping entries at request time.
    """
    text = str(value or "").strip()
    if not text:
        return ""
    entries = [item for item in _SPLIT_RE.split(text) if item]
    if len(entries) > MAX_ENTRIES:
        raise ApiError(
            "too many ip entries (max %d)" % MAX_ENTRIES, ErrorCode.PARAM_ERROR
        )
    networks: list[str] = []
    for entry in entries:
        try:
            network = ipaddress.ip_network(entry, strict=False)
        except ValueError as exc:
            raise ApiError("invalid ip: %s" % entry, ErrorCode.PARAM_ERROR) from exc
        canonical = str(network)
        if canonical not in networks:
            networks.append(canonical)
    return ",".join(networks)


def parse_ip_list(value) -> tuple:
    """Lenient read of the stored list; unusable entries are skipped."""
    networks = []
    for entry in _SPLIT_RE.split(str(value or "")):
        if not entry:
            continue
        try:
            networks.append(ipaddress.ip_network(entry, strict=False))
        except ValueError:
            continue
        if len(networks) >= MAX_ENTRIES:
            break
    return tuple(networks)


def _address(value):
    """``ip_address`` of a request address; ``None`` when it is not an address."""
    text = str(value or "").strip()
    if not text:
        return None
    #: 部分反代会在 IPv6 后带 ``%eth0`` 作用域，ipaddress 不接受。
    text = text.split("%", 1)[0]
    try:
        return ipaddress.ip_address(text)
    except ValueError:
        return None


def _is_site_ip_allowed(client_ip: str | None = None) -> bool:
    """Whether the client IP may access the site at all.

    Loopback addresses (127.0.0.0/8, ::1) always pass so a misconfiguration
    can never lock the admin out. Same safety defaults otherwise: a broken
    list (empty, unparsable address, unknown mode) passes.
    """
    mode = str(get_setting("ip_access_mode") or "off").strip().lower()
    if mode not in ("allow", "deny"):
        return True
    networks = parse_ip_list(get_setting("ip_access_list"))
    if not networks:
        return True

    address = _address(request.remote_addr if client_ip is None else client_ip)
    if address is None:
        return True
    if address.is_loopback:
        return True
    inside = any(
        address.version == network.version and address in network
        for network in networks
    )
    return inside if mode == "allow" else not inside


def _is_ua_allowed() -> bool:
    """Whether the current request's User-Agent passes the filter.

    Returns ``True`` when UA control is disabled or the UA is acceptable.
    """
    if not get_setting("ua_control_enabled"):
        return True

    ua = (request.headers.get("User-Agent") or "").strip()

    if not ua:
        return bool(get_setting("ua_allow_empty"))

    block_keywords = str(get_setting("ua_block_keywords") or "").strip()
    if not block_keywords:
        return True

    ua_lower = ua.lower()
    for keyword in _SPLIT_RE.split(block_keywords):
        if keyword and keyword.lower() in ua_lower:
            return False

    return True


def check_site_access() -> str | None:
    """Run all site-wide access checks for the current request.

    Returns ``None`` when access is allowed, or a short reason string (for
    logging) when blocked. The caller should abort with 403.
    """
    if not _is_site_ip_allowed():
        return "IP not in access list"

    if not _is_ua_allowed():
        return "User-Agent blocked"

    return None
