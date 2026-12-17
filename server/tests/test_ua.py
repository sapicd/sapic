# -*- coding: utf-8 -*-
"""User-Agent parsing for human-readable session device labels."""

from sapic.libs.ua import parse_user_agent


def test_desktop_chrome_windows():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    )
    assert parsed == {
        "type": "desktop",
        "os": "Windows",
        "os_version": "10/11",
        "browser": "Chrome",
        "browser_version": "131",
        "model": "",
    }


def test_macos_safari():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Safari/605.1.15"
    )
    assert parsed["type"] == "desktop"
    assert parsed["os"] == "macOS"
    assert parsed["os_version"] == "10.15.7"
    assert parsed["browser"] == "Safari"
    assert parsed["browser_version"] == "17.5"


def test_iphone_safari():
    parsed = parse_user_agent(
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    )
    assert parsed["type"] == "mobile"
    assert parsed["os"] == "iOS"
    assert parsed["os_version"] == "17.5"
    assert parsed["browser"] == "Safari"
    assert parsed["browser_version"] == "17.5"


def test_ipad_is_tablet():
    parsed = parse_user_agent(
        "Mozilla/5.0 (iPad; CPU OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
        "(KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1"
    )
    assert parsed["type"] == "tablet"
    assert parsed["os"] == "iOS"
    assert parsed["browser"] == "Safari"


def test_android_chrome_with_model():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Mobile Safari/537.36"
    )
    assert parsed["type"] == "mobile"
    assert parsed["os"] == "Android"
    assert parsed["os_version"] == "14"
    assert parsed["browser"] == "Chrome"
    assert parsed["browser_version"] == "131"
    assert parsed["model"] == "Pixel 8"


def test_android_tablet_without_mobile_token():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Linux; Android 13; SM-T870) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    )
    assert parsed["type"] == "tablet"
    assert parsed["model"] == "SM-T870"
    assert parsed["browser"] == "Chrome"
    assert parsed["browser_version"] == "120"


def test_edge_before_chrome():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36 Edg/131.0.0.0"
    )
    assert parsed["browser"] == "Edge"
    assert parsed["browser_version"] == "131"


def test_firefox_android_skips_rv_token():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Android 17; Mobile; rv:160.0) Gecko/160.0 Firefox/160.0"
    )
    assert parsed["type"] == "mobile"
    assert parsed["os"] == "Android"
    assert parsed["os_version"] == "17"
    assert parsed["browser"] == "Firefox"
    assert parsed["browser_version"] == "160"
    assert parsed["model"] == ""


def test_macos_version_with_dots():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10.15; rv:132.0) Gecko/20100101 Firefox/132.0"
    )
    assert parsed["os"] == "macOS"
    assert parsed["os_version"] == "10.15"
    assert parsed["browser"] == "Firefox"


def test_firefox_on_ubuntu():
    parsed = parse_user_agent(
        "Mozilla/5.0 (X11; Ubuntu; Linux x86_64; rv:132.0) Gecko/20100101 Firefox/132.0"
    )
    assert parsed["type"] == "desktop"
    assert parsed["os"] == "Ubuntu"
    assert parsed["browser"] == "Firefox"
    assert parsed["browser_version"] == "132"


def test_wechat_in_app_browser():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Linux; Android 12; 2201117TG Build/SKQ1.211006.001; wv) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/116.0.0.0 "
        "Mobile Safari/537.36 MicroMessenger/8.0.47.2560"
    )
    assert parsed["type"] == "mobile"
    assert parsed["os"] == "Android"
    assert parsed["browser"] == "WeChat"
    assert parsed["browser_version"] == "8.0"
    assert parsed["model"] == "2201117TG"


def test_crawlers_and_scripts():
    yisou = parse_user_agent(
        "Mozilla/5.0 (compatible; YisouSpider/5.0; +http://www.yisou.com/)"
    )
    assert yisou["type"] == "bot"
    assert yisou["browser"] == "YisouSpider"
    assert yisou["browser_version"] == "5.0"

    google = parse_user_agent(
        "Mozilla/5.0 (compatible; Googlebot/2.1; +http://www.google.com/bot.html)"
    )
    assert google["type"] == "bot"
    assert google["browser"] == "Googlebot"
    assert google["browser_version"] == "2.1"

    curl = parse_user_agent("curl/8.5.0")
    assert curl["type"] == "bot"
    assert curl["browser"] == "curl"
    assert curl["browser_version"] == "8.5.0"


def test_cubot_model_is_not_treated_as_bot():
    parsed = parse_user_agent(
        "Mozilla/5.0 (Linux; Android 10; CUBOT X30) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Mobile Safari/537.36"
    )
    assert parsed["type"] == "mobile"
    assert parsed["browser"] == "Chrome"
    assert parsed["model"] == "CUBOT X30"


def test_empty_user_agent():
    assert parse_user_agent("") == {
        "type": "unknown",
        "os": "",
        "os_version": "",
        "browser": "",
        "browser_version": "",
        "model": "",
    }
    assert parse_user_agent(None)["type"] == "unknown"
