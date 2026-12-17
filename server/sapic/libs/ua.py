# -*- coding: utf-8 -*-
"""sapic.libs.ua

Zero-dependency User-Agent parsing for the session device list.

The raw UA stays in ``user_sessions.user_agent`` as the source of truth; this
module turns it into a few human-readable fields on read, so parser fixes
apply to existing rows without a migration.
"""

from __future__ import annotations

import re

#: Ordered: more specific brands before generic ones (Edge wraps Chrome,
#: Chrome wraps Safari, in-app browsers wrap Chrome, ...).
_BROWSER_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Edge", re.compile(r"(?:Edg|EdgA|EdgiOS)/([\d.]+)")),
    ("Opera", re.compile(r"(?:OPR|Opera)/([\d.]+)")),
    ("Samsung Internet", re.compile(r"SamsungBrowser/([\d.]+)")),
    ("UC Browser", re.compile(r"(?:UCBrowser|UBrowser)/([\d.]+)")),
    ("QQ Browser", re.compile(r"(?:QQBrowser|MQQBrowser)/([\d.]+)")),
    ("WeChat", re.compile(r"MicroMessenger/([\d.]+)")),
    ("Firefox", re.compile(r"(?:Firefox|FxiOS)/([\d.]+)")),
    ("Chrome", re.compile(r"(?:HeadlessChrome|Chrome|CriOS|Chromium)/([\d.]+)")),
    ("Safari", re.compile(r"Version/([\d.]+).*Safari/")),
    ("Internet Explorer", re.compile(r"(?:MSIE |Trident/.*rv:)([\d.]+)")),
)

#: Known crawlers are checked before browsers: most of them masquerade as
#: ``Mozilla/5.0 ... Chrome/... Safari/...``.
_BOT_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Googlebot", re.compile(r"Googlebot(?:/([\d.]+))?", re.I)),
    ("Bingbot", re.compile(r"bingbot(?:/([\d.]+))?", re.I)),
    ("Baiduspider", re.compile(r"Baiduspider(?:/([\d.]+))?", re.I)),
    ("YisouSpider", re.compile(r"YisouSpider(?:/([\d.]+))?", re.I)),
    ("Sogou Spider", re.compile(r"Sogou web spider(?:/([\d.]+))?", re.I)),
    ("360Spider", re.compile(r"360Spider(?:/([\d.]+))?", re.I)),
    ("YandexBot", re.compile(r"YandexBot(?:/([\d.]+))?", re.I)),
    ("DuckDuckBot", re.compile(r"DuckDuckBot(?:/([\d.]+))?", re.I)),
    ("Applebot", re.compile(r"Applebot(?:/([\d.]+))?", re.I)),
    ("Bytespider", re.compile(r"Bytespider(?:/([\d.]+))?", re.I)),
    ("PetalBot", re.compile(r"PetalBot(?:/([\d.]+))?", re.I)),
    ("AhrefsBot", re.compile(r"AhrefsBot(?:/([\d.]+))?", re.I)),
    ("SemrushBot", re.compile(r"SemrushBot(?:/([\d.]+))?", re.I)),
    ("Facebook", re.compile(r"facebookexternalhit(?:/([\d.]+))?", re.I)),
    ("Twitterbot", re.compile(r"Twitterbot(?:/([\d.]+))?", re.I)),
    ("Slackbot", re.compile(r"Slackbot(?:/([\d.]+))?", re.I)),
    ("Discordbot", re.compile(r"Discordbot(?:/([\d.]+))?", re.I)),
)

#: Command-line / script clients; treated as bots in the UI. A leading
#: boundary keeps ``CUBOT`` phone models from matching ``bot``.
_TOOL_RULES: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("curl", re.compile(r"(?:^|[\s;(])curl/([\d.]+)", re.I)),
    ("Wget", re.compile(r"(?:^|[\s;(])Wget/([\d.]+)", re.I)),
    ("python-requests", re.compile(r"python-requests/([\d.]+)", re.I)),
    ("Python urllib", re.compile(r"Python-urllib/([\d.]+)", re.I)),
    ("Go HTTP client", re.compile(r"Go-http-client/([\d.]+)", re.I)),
    ("OkHttp", re.compile(r"okhttp/([\d.]+)", re.I)),
    ("Postman", re.compile(r"PostmanRuntime/([\d.]+)", re.I)),
    ("HTTPie", re.compile(r"HTTPie/([\d.]+)", re.I)),
    ("axios", re.compile(r"axios/([\d.]+)", re.I)),
    ("node-fetch", re.compile(r"node-fetch/([\d.]+)", re.I)),
    ("Scrapy", re.compile(r"Scrapy/([\d.]+)", re.I)),
    ("Apache HttpClient", re.compile(r"Apache-HttpClient/([\d.]+)", re.I)),
    ("Java", re.compile(r"(?:^|[\s;(])Java/([\d._]+)", re.I)),
)

#: Generic ``<Name>bot/1.2`` / ``<Name>spider/1.2`` crawler tokens not listed above.
_GENERIC_BOT_RE = re.compile(
    r"(?:^|[\s;(])([A-Za-z][A-Za-z0-9_.-]*(?:bot|spider|crawler|slurp))/([\d.]+)", re.I
)

#: ``Windows NT`` version → marketing name; Chrome on Windows 11 still reports 10.0.
_WINDOWS_VERSIONS = {
    "10.0": "10/11",
    "6.3": "8.1",
    "6.2": "8",
    "6.1": "7",
    "6.0": "Vista",
    "5.2": "XP",
    "5.1": "XP",
    "5.0": "2000",
}

_WINDOWS_RE = re.compile(r"Windows NT ([\d.]+)")
_WINDOWS_PHONE_RE = re.compile(r"Windows Phone(?: ([\d.]+))?")
_ANDROID_RE = re.compile(r"Android\s*([\d.]+)?", re.I)
_HARMONY_RE = re.compile(r"(?:HarmonyOS|OpenHarmony)\s*([\d.]+)?", re.I)
_IOS_RE = re.compile(r"(?:CPU (?:iPhone )?OS|iPhone OS) ([\d_.]+)")
_CROS_RE = re.compile(r"CrOS \S+ ([\d.]+)")
_MACOS_RE = re.compile(r"Mac OS X ([\d_.]+)")

#: Segments after ``Android <ver>;`` that are not device models.
_ANDROID_SKIP = {"k", "wv", "mobile", "tablet", "linux", "harmonyos", "openharmony"}
_LOCALE_RE = re.compile(r"^[a-z]{2}(?:[-_][a-z]{2})?$")

#: Desktop OS names for device type inference.
_DESKTOP_OS = {"Windows", "macOS", "Linux", "Ubuntu", "Debian", "Fedora", "ChromeOS"}


def _short_version(value: str) -> str:
    """Trim a browser version to its meaningful part: 131.0.0.0 -> 131, 17.5 -> 17.5."""
    parts = [part for part in str(value or "").split(".") if part.isdigit()]
    if not parts:
        return str(value or "")
    if len(parts) == 1 or all(part == "0" for part in parts[1:]):
        return parts[0]
    return ".".join(parts[:2])


def _parse_browser(ua: str) -> tuple[str, str, bool]:
    """Return ``(browser, version, is_bot)``."""
    for name, pattern in _BOT_RULES:
        match = pattern.search(ua)
        if match:
            return name, match.group(1) or "", True
    for name, pattern in _TOOL_RULES:
        match = pattern.search(ua)
        if match:
            return name, match.group(1) or "", True
    match = _GENERIC_BOT_RE.search(ua)
    if match:
        return match.group(1), match.group(2), True
    for name, pattern in _BROWSER_RULES:
        match = pattern.search(ua)
        if match:
            return name, _short_version(match.group(1)), False
    return "", "", False


def _parse_os(ua: str) -> tuple[str, str]:
    """Return ``(os, version)``."""
    match = _IOS_RE.search(ua)
    if match and re.search(r"iPhone|iPad|iPod", ua):
        return "iOS", match.group(1).replace("_", ".")
    match = _WINDOWS_PHONE_RE.search(ua)
    if match:
        return "Windows Phone", match.group(1) or ""
    match = _HARMONY_RE.search(ua)
    if match:
        return "HarmonyOS", match.group(1) or ""
    match = _ANDROID_RE.search(ua)
    if match:
        return "Android", match.group(1) or ""
    match = _WINDOWS_RE.search(ua)
    if match:
        raw = match.group(1)
        return "Windows", _WINDOWS_VERSIONS.get(raw, raw)
    match = _CROS_RE.search(ua)
    if match:
        return "ChromeOS", match.group(1)
    match = _MACOS_RE.search(ua)
    if match:
        return "macOS", match.group(1).replace("_", ".")
    if re.search(r"Ubuntu", ua, re.I):
        return "Ubuntu", ""
    if re.search(r"Debian", ua, re.I):
        return "Debian", ""
    if re.search(r"Fedora", ua, re.I):
        return "Fedora", ""
    if re.search(r"Linux|X11", ua, re.I):
        return "Linux", ""
    return "", ""


def _parse_type(ua: str, os_name: str, is_bot: bool) -> str:
    """Classify the device form factor."""
    if is_bot:
        return "bot"
    lower = ua.lower()
    if any(token in lower for token in ("ipad", "tablet", "kindle", "silk/", "playbook")):
        return "tablet"
    if any(
        token in lower
        for token in (
            "iphone",
            "ipod",
            "mobile",
            "windows phone",
            "blackberry",
            "opera mini",
            "iemobile",
        )
    ):
        return "mobile"
    if os_name in ("Android", "HarmonyOS"):
        #: Android without the "Mobile" token is the tablet form factor.
        return "tablet"
    if os_name in _DESKTOP_OS:
        return "desktop"
    return "unknown"


def _android_model(ua: str) -> str:
    """Device model from the ``(Linux; Android 14; Pixel 8)`` segment, when present."""
    match = re.search(r"Android[^)]*", ua, re.I)
    if match is None:
        return ""
    for segment in match.group(0).split(";")[1:]:
        text = segment.split(" Build/", 1)[0].strip()
        if not text:
            continue
        lower = text.lower()
        if lower in _ANDROID_SKIP or lower.startswith(("wv", "rv:")) or _LOCALE_RE.match(lower):
            continue
        if lower.startswith("harmonyos") or lower.startswith("openharmony"):
            continue
        return text[:60]
    return ""


def parse_user_agent(value: str | None) -> dict[str, str]:
    """Parse a raw User-Agent into display fields for the session list.

    Unknown pieces are empty strings; ``type`` is one of ``desktop`` /
    ``mobile`` / ``tablet`` / ``bot`` / ``unknown``.
    """
    ua = str(value or "").strip()
    if not ua:
        return {
            "type": "unknown",
            "os": "",
            "os_version": "",
            "browser": "",
            "browser_version": "",
            "model": "",
        }
    browser, browser_version, is_bot = _parse_browser(ua)
    os_name, os_version = _parse_os(ua)
    return {
        "type": _parse_type(ua, os_name, is_bot),
        "os": os_name,
        "os_version": os_version,
        "browser": browser,
        "browser_version": browser_version,
        "model": _android_model(ua) if os_name == "Android" else "",
    }
