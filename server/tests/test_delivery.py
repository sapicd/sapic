# -*- coding: utf-8 -*-
import io
from email.message import Message

from sapic.libs.settings import set_setting
from sapic.libs.storage import thumb_suffix
from sapic.models import Image, StorageBackend


def use_direct_links(app):
    """Opt into the ``link_mode=direct`` behaviour the legacy assertions cover."""
    with app.app_context():
        set_setting("link_mode", "direct")


def use_redirect_mode(app):
    """``link_mode=raw-jump``: /raw redirects public images, relays private ones."""
    with app.app_context():
        set_setting("link_mode", "raw-jump")


def use_proxy_mode(app):
    """``link_mode=raw-proxy``: every read stays behind sapic."""
    with app.app_context():
        set_setting("link_mode", "raw-proxy")


def register_and_login(client):
    client.post(
        "/api/v2/auth/register",
        json={"username": "alice", "password": "secret123"},
    )
    response = client.post(
        "/api/v2/auth/login",
        json={"username": "alice", "password": "secret123"},
    )
    return response.get_json()["data"]["csrf"]


def upload(client, csrf, filename="photo.png"):
    return client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"bytes"), filename)},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )


def use_remote_backend(app, sha, url, private=False):
    """Point an image at a remote backend, optionally making it private."""
    with app.app_context():
        image = Image.get(Image.sha == sha)
        backend = StorageBackend.create(
            name="remote-%d" % image.id,
            hook_name="up2github",
            config={},
            scope="global",
            visibility="public",
            priority=1,
            enabled=True,
        )
        Image.update(
            backend_id=backend.id,
            object_key="photo.png",
            object_url=url,
            visibility="private" if private else image.visibility,
        ).where(Image.id == image.id).execute()


class FakeRemote:
    """Minimal stand-in for the ``urllib`` response used when relaying."""

    def __init__(self, payload=b"remote-bytes"):
        self._buffer = io.BytesIO(payload)
        self.status = 200
        self.headers = Message()
        self.headers["Content-Type"] = "image/png"
        self.headers["Content-Length"] = str(len(payload))
        self.closed = False

    def read(self, size=-1):
        return self._buffer.read(size)

    def close(self):
        self.closed = True


def test_public_image_links_to_the_backend_domain(app, client, tmp_path):
    use_direct_links(app)
    csrf = register_and_login(client)
    with app.app_context():
        backend = StorageBackend.create(
            name="cdn",
            hook_name="up2local",
            config={
                "root": str(tmp_path / "cdn"),
                "domain": "https://cdn.example.com",
            },
            scope="global",
            visibility="public",
            priority=1,
            enabled=True,
        )
        #: 单后端模型不再按 priority 自动择优，必须显式指定默认上传存储。
        set_setting("upload_backend_id", backend.id)

    image = upload(client, csrf).get_json()["data"]["image"]
    assert image["src"].startswith("https://cdn.example.com/")
    #: 存储 key 带唯一后缀，展示用的 filename 仍是原名。
    assert "/photo-" in image["src"]
    assert image["src"].endswith(".png")
    assert image["filename"] == "photo.png"

    detail = client.get("/api/v2/images/%s" % image["sha"]).get_json()["data"]
    assert detail["image"]["src"] == image["src"]

    listing = client.get("/api/v2/images").get_json()["data"]["items"]
    assert listing[0]["src"] == image["src"]


def test_configured_base_url_wins_over_the_request_host(app, client):
    """``sapic_external_base_url`` (CDN / fixed public host) still takes over."""
    app.config["EXTERNAL_BASE_URL"] = "https://img.example.com/"
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]

    detail = client.get("/api/v2/images/%s" % sha).get_json()["data"]
    assert detail["image"]["src"] == "https://img.example.com/raw/%s" % sha


def test_public_image_with_remote_backend_redirects(app, client):
    use_direct_links(app)
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/photo.png"
    use_remote_backend(app, sha, url)

    detail = client.get("/api/v2/images/%s" % sha).get_json()["data"]
    assert detail["image"]["src"] == url

    response = client.get("/raw/%s" % sha)
    assert response.status_code == 302
    assert response.headers["Location"] == url


def test_private_image_stays_behind_the_sapic_endpoint(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    with app.app_context():
        image = Image.get(Image.sha == sha)
        image.visibility = "private"
        image.save(only=[Image.visibility])

    detail = client.get("/api/v2/images/%s" % sha).get_json()["data"]
    assert detail["image"]["src"] == "http://localhost/raw/%s" % sha

    assert app.test_client().get("/raw/%s" % sha).status_code == 403

    response = client.get("/raw/%s" % sha)
    assert response.status_code == 200
    cache = response.headers["Cache-Control"]
    assert "private" in cache
    assert "immutable" in cache
    assert "max-age=604800" in cache


def test_private_remote_backend_is_relayed_not_redirected(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/photo.png"
    use_remote_backend(app, sha, url, private=True)

    remote = FakeRemote()
    seen = {}

    def fake_open(target, headers=None, allow_private=False):
        seen["url"] = target
        seen["headers"] = headers or {}
        seen["allow_private"] = allow_private
        return remote

    monkeypatch.setattr("sapic.views.public.open_remote", fake_open)

    response = client.get("/raw/%s" % sha, headers={"Range": "bytes=0-4"})
    assert response.status_code == 200
    assert response.data == b"remote-bytes"
    assert seen["url"] == url
    assert seen["headers"].get("Range") == "bytes=0-4"
    #: 后端地址由服务端产生，允许指向内网（自建 MinIO），不是用户输入。
    assert seen["allow_private"] is True
    assert response.headers["Accept-Ranges"] == "bytes"
    assert "private" in response.headers["Cache-Control"]
    assert remote.closed is True


def test_local_backend_is_served_with_public_cache(app, client):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]

    response = client.get("/raw/%s" % sha)
    assert response.status_code == 200
    assert response.data == b"bytes"
    cache = response.headers["Cache-Control"]
    assert "public" in cache
    assert "immutable" in cache
    assert "max-age=604800" in cache


def add_thumb_backend(
    app, tmp_path, suffix="?imageView2/2/w/400", video_suffix=""
):
    """Make a backend with a CDN domain and suffix the default upload target."""
    with app.app_context():
        config = {
            "root": str(tmp_path / "cdn"),
            "domain": "https://cdn.example.com",
            "thumb_suffix": suffix,
        }
        if video_suffix:
            config["video_thumb_suffix"] = video_suffix
        backend = StorageBackend.create(
            name="cdn-thumb",
            hook_name="up2local",
            config=config,
            scope="global",
            visibility="public",
            priority=1,
            enabled=True,
        )
        set_setting("upload_backend_id", backend.id)


def test_listing_serves_thumbnails_from_the_backend_suffix(app, client, tmp_path):
    use_direct_links(app)
    add_thumb_backend(app, tmp_path)
    csrf = register_and_login(client)

    image = upload(client, csrf).get_json()["data"]["image"]
    #: 上传响应与详情页只给原图，分享代码更不能出现缩略图。
    assert image["thumb"] is None
    assert image["tpl"]["URL"] == image["src"]

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["thumb"] == listing["src"] + "?imageView2/2/w/400"
    assert listing["tpl"]["URL"] == listing["src"]

    detail = client.get("/api/v2/images/%s" % image["sha"]).get_json()["data"]
    assert detail["image"]["thumb"] is None
    assert detail["image"]["src"] == image["src"]


def add_remote_backend(app, sha, url, thumb_suffix="", video_thumb_suffix=""):
    """Point an image at a public remote driver that declares a thumb suffix."""
    with app.app_context():
        image = Image.get(Image.sha == sha)
        config = {}
        if thumb_suffix:
            config["thumb_suffix"] = thumb_suffix
        if video_thumb_suffix:
            config["video_thumb_suffix"] = video_thumb_suffix
        backend = StorageBackend.create(
            name="remote-thumb",
            hook_name="up2github",
            config=config,
            scope="global",
            visibility="public",
            priority=1,
            enabled=True,
        )
        Image.update(
            backend_id=backend.id,
            object_key="photo.png",
            object_url=url,
        ).where(Image.id == image.id).execute()


def test_full_proxy_mode_relays_public_images(app, client, monkeypatch):
    """显式切到 raw-proxy：公开图也由 sapic 代理，存储直链不会交给浏览器。"""
    use_proxy_mode(app)
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/photo.png"
    add_remote_backend(app, sha, url, "?imageView2/2/w/400")

    image = client.get("/api/v2/images/%s" % sha).get_json()["data"]["image"]
    assert image["src"] == "http://localhost/raw/%s" % sha

    seen = []

    def fake_open(target, headers=None, allow_private=False):
        seen.append(target)
        return FakeRemote()

    monkeypatch.setattr("sapic.views.public.open_remote", fake_open)

    plain = client.get("/raw/%s" % sha)
    assert plain.status_code == 200
    assert plain.data == b"remote-bytes"
    assert "Location" not in plain.headers
    assert "private" in plain.headers["Cache-Control"]
    assert seen == [url]

    thumb = client.get("/raw/%s?thumb=1" % sha)
    assert thumb.status_code == 200
    assert thumb.data == b"remote-bytes"
    assert "Location" not in thumb.headers
    assert seen[-1] == url + "?imageView2/2/w/400"


def test_raw_jump_mode_publishes_one_address_and_keeps_the_thumbnail(app, client):
    """raw-jump 模式：src 仍统一 /raw，公开图与缩略图都 302 到存储。"""
    use_redirect_mode(app)
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/photo.png"
    add_remote_backend(app, sha, url, "?imageView2/2/w/400")

    image = client.get("/api/v2/images/%s" % sha).get_json()["data"]["image"]
    assert image["src"] == "http://localhost/raw/%s" % sha
    assert image["thumb"] is None

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"] == "http://localhost/raw/%s" % sha
    assert listing["thumb"] == "http://localhost/raw/%s?thumb=1" % sha

    plain = client.get("/raw/%s" % sha)
    assert plain.status_code == 302
    assert plain.headers["Location"] == url
    #: 302 不能被缓存：后端状态与防盗链判定每次都要重新执行。
    assert plain.headers["Cache-Control"] == "no-store"

    thumb = client.get("/raw/%s?thumb=1" % sha)
    assert thumb.status_code == 302
    assert thumb.headers["Location"] == url + "?imageView2/2/w/400"


def test_thumbnail_is_skipped_without_a_direct_link(app, client):
    """No domain means ``src`` points at ``/raw/<sha>``: a suffix there would 404."""
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"] == "http://localhost/raw/%s" % sha
    assert listing["thumb"] is None


def test_video_listing_uses_the_video_thumb_suffix(app, client, tmp_path):
    use_direct_links(app)
    add_thumb_backend(app, tmp_path, video_suffix="?vframe/jpg/offset/1/w/400")
    csrf = register_and_login(client)

    image = upload(client, csrf, filename="clip.mp4").get_json()["data"]["image"]
    assert image["is_video"] is True
    #: 上传响应与详情页只给原图，视频封面只在列表输出。
    assert image["thumb"] is None

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"].endswith(".mp4")
    assert listing["thumb"] == listing["src"] + "?vframe/jpg/offset/1/w/400"
    assert listing["tpl"]["URL"] == listing["src"]


def test_raw_jump_mode_resolves_the_video_thumb_suffix(app, client):
    use_redirect_mode(app)
    csrf = register_and_login(client)
    sha = upload(client, csrf, filename="clip.mp4").get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/clip.mp4"
    add_remote_backend(
        app, sha, url, video_thumb_suffix="?vframe/jpg/offset/1/w/400"
    )

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"] == "http://localhost/raw/%s" % sha
    assert listing["thumb"] == "http://localhost/raw/%s?thumb=1" % sha

    thumb = client.get("/raw/%s?thumb=1" % sha)
    assert thumb.status_code == 302
    assert thumb.headers["Location"] == url + "?vframe/jpg/offset/1/w/400"


def test_private_and_video_images_have_no_thumbnail(app, client, tmp_path):
    use_direct_links(app)
    add_thumb_backend(app, tmp_path)
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]

    with app.app_context():
        image = Image.get(Image.sha == sha)
        image.visibility = "private"
        image.save(only=[Image.visibility])

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    assert listing["src"] == "http://localhost/raw/%s" % sha
    assert listing["thumb"] is None

    with app.app_context():
        image = Image.get(Image.sha == sha)
        image.visibility = None
        image.is_video = True
        image.save(only=[Image.visibility, Image.is_video])

    listing = client.get("/api/v2/images").get_json()["data"]["items"][0]
    #: 后端只配了图片后缀：视频仍回退原视频，不会拼图片缩略图参数。
    assert listing["thumb"] is None
    assert listing["src"].startswith("https://cdn.example.com/")


def test_download_forces_relay_and_keeps_original_filename(app, client, monkeypatch):
    """下载原图不 302 到存储直链，并忽略 thumb 参数。"""
    use_redirect_mode(app)
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    url = "https://raw.githubusercontent.com/u/r/main/photo.png"
    add_remote_backend(app, sha, url, "?imageView2/2/w/400")

    seen = []

    def fake_open(target, headers=None, allow_private=False):
        seen.append(target)
        return FakeRemote()

    monkeypatch.setattr("sapic.views.public.open_remote", fake_open)

    response = client.get("/raw/%s?download=1&thumb=1" % sha)
    assert response.status_code == 200
    assert "Location" not in response.headers
    assert response.headers["Content-Disposition"] == (
        "attachment; filename*=UTF-8''photo.png"
    )
    assert seen == [url]


def test_thumb_suffix_normalises_the_query_marker():
    assert thumb_suffix({"config": {"thumb_suffix": "?imageView2/2/w/400"}}) == (
        "?imageView2/2/w/400"
    )
    #: 又拍云自带前缀，不需要补分隔符。
    assert thumb_suffix({"config": {"thumb_suffix": "!/fw/400"}}) == "!/fw/400"
    #: 裸查询串自动补 ``?``，管理员不必记住分隔符。
    assert thumb_suffix({"config": {"thumb_suffix": "x-oss-process=image/resize,w_400"}}) == (
        "?x-oss-process=image/resize,w_400"
    )
    #: 视频只读 video_thumb_suffix，图片后缀不会套到视频上。
    assert thumb_suffix(
        {"config": {"video_thumb_suffix": "?vframe/jpg/offset/1/w/400"}},
        True,
    ) == "?vframe/jpg/offset/1/w/400"
    assert thumb_suffix(
        {"config": {"thumb_suffix": "?imageView2/2/w/400"}}, True
    ) == ""
    #: 空白与引号会破坏 <img src>，一律忽略。
    assert thumb_suffix({"config": {"thumb_suffix": "?w=1 2"}}) == ""
    assert thumb_suffix({"config": {"video_thumb_suffix": "?w=1 2"}}, True) == ""
    assert thumb_suffix({"config": {}}) == ""
    assert thumb_suffix({}) == ""
