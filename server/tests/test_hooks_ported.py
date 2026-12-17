# -*- coding: utf-8 -*-
"""The v1 drivers ported to the v2 hook contract."""

from io import BytesIO

import pytest

from sapic.libs import images

DRIVERS = ("up2github", "up2gitee", "up2qiniu", "up2upyun")


class FakeResponse:
    def __init__(self, status_code=200, payload=None):
        self.status_code = status_code
        self._payload = payload or {}

    def json(self):
        return self._payload


class FakeRequests:
    """Records calls and replies with the queued responses."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def _reply(self, method, url, kwargs):
        self.calls.append((method, url, kwargs))
        if self.responses:
            return self.responses.pop(0)
        return FakeResponse(200, {})

    def put(self, url, **kwargs):
        return self._reply("put", url, kwargs)

    def post(self, url, **kwargs):
        return self._reply("post", url, kwargs)

    def get(self, url, **kwargs):
        return self._reply("get", url, kwargs)

    def delete(self, url, **kwargs):
        return self._reply("delete", url, kwargs)


class StubManager:
    def __init__(self, results):
        self.results = results

    def call(self, funcname, **kwargs):
        assert funcname == "upimg_stream_processor"
        return list(self.results)


def module_of(app, name):
    return app.extensions["hooks"].get(name).module


def test_ported_hooks_are_loaded(app):
    manager = app.extensions["hooks"]
    for name in DRIVERS:
        hook = manager.get(name)
        assert hook.meta["__catalog__"] == "upload"
        assert hook.meta["__state__"] == "disabled"

    processor = manager.get("imgproc")
    assert processor.meta["__catalog__"] == "processor"
    assert processor.enabled is False


def test_drivers_declare_an_admin_form(app):
    for name in DRIVERS:
        manifest = app.extensions["hooks"].manifest(name)
        keys = [field["key"] for field in manifest["config_schema"]]
        assert "basedir" in keys
        assert [action["name"] for action in manifest["actions"]] == ["ping"]
        assert manifest["slots"] == [
            {"name": "admin.hook_setting", "mode": "declarative"}
        ]


def test_driver_slot_fills_defaults_from_saved_config(app):
    module = module_of(app, "up2github")
    nodes = module.slot_admin_hook_setting(
        context={
            "backend": {
                "config": {"token": "t", "repo": "a/b", "basedir": "img"},
                "in_use": True,
            }
        }
    )

    children = nodes[0]["children"]
    assert children[0]["type"] == "alert"
    fields = {child["key"]: child for child in children if "key" in child}
    assert fields["repo"]["default"] == "a/b"
    assert fields["basedir"]["default"] == "img"
    button = next(child for child in children if child["type"] == "button")
    assert button["action"] == "ping"


def test_github_save_returns_the_object_key(app, monkeypatch):
    module = module_of(app, "up2github")
    fake = FakeRequests(FakeResponse(201, {"content": {"size": 5, "sha": "blob"}}))
    monkeypatch.setattr(module, "requests", fake)

    result = module.upimg_save(
        "photo.png",
        b"bytes",
        "alice/2026",
        backend={"config": {"token": "t", "repo": "a/b", "basedir": "/img/"}},
    )

    assert result["code"] == 0
    assert result["path"] == "img/alice/2026/photo.png"
    assert result["size"] == 5
    assert result["etag"] == "blob"
    #: 没有加速域名时用 jsDelivr 兜底。
    assert result["src"] == (
        "https://cdn.jsdelivr.net/gh/a/b/img/alice/2026/photo.png"
    )
    method, url, kwargs = fake.calls[0]
    assert method == "put"
    assert url.endswith("/repos/a/b/contents/img/alice/2026/photo.png")
    assert kwargs["headers"]["Authorization"] == "token t"


def test_github_save_prefers_the_acceleration_domain(app, monkeypatch):
    module = module_of(app, "up2github")
    fake = FakeRequests(FakeResponse(201, {"content": {"size": 5, "sha": "blob"}}))
    monkeypatch.setattr(module, "requests", fake)

    result = module.upimg_save(
        "photo.png",
        b"bytes",
        "alice/2026",
        backend={
            "config": {
                "token": "t",
                "repo": "a/b",
                "domain": "https://static.example.com/",
            }
        },
    )

    assert result["code"] == 0
    assert result["src"] == "https://static.example.com/alice/2026/photo.png"


def test_github_save_rejects_incomplete_config(app, monkeypatch):
    module = module_of(app, "up2github")
    monkeypatch.setattr(module, "requests", FakeRequests())
    result = module.upimg_save(
        "a.png", b"x", backend={"config": {"repo": "a/b"}}
    )
    assert result["code"] == 1
    assert "parameter error" in result["message"]


def test_github_delete_reuses_the_stored_etag(app, monkeypatch):
    module = module_of(app, "up2github")
    fake = FakeRequests(FakeResponse(200, {}))
    monkeypatch.setattr(module, "requests", fake)

    result = module.upimg_delete(
        "sha1.1.x",
        "",
        "photo.png",
        "",
        {"path": "img/photo.png", "etag": "blob"},
        backend={"config": {"token": "t", "repo": "a/b", "branch": "dev"}},
    )

    assert result["code"] == 0
    method, url, kwargs = fake.calls[0]
    assert method == "delete"
    assert kwargs["json"]["sha"] == "blob"
    assert kwargs["json"]["branch"] == "dev"


def test_gitee_save_sends_the_token_as_a_parameter(app, monkeypatch):
    module = module_of(app, "up2gitee")
    fake = FakeRequests(FakeResponse(201, {"content": {"size": 3, "sha": "xyz"}}))
    monkeypatch.setattr(module, "requests", fake)

    result = module.upimg_save(
        "a.png", b"abc", "", backend={"config": {"token": "tk", "repo": "a/b"}}
    )

    assert result["code"] == 0
    assert result["path"] == "a.png"
    assert fake.calls[0][2]["data"]["access_token"] == "tk"


@pytest.mark.parametrize(
    "name, vendor, attr",
    (("up2qiniu", "qiniu", "Auth"), ("up2upyun", "upyun", "UpYun")),
)
def test_sdk_drivers_report_a_missing_dependency(app, name, vendor, attr, monkeypatch):
    """两个 SDK 现在随 base.txt 安装，这里模拟第三方环境缺包时的降级提示。"""
    module = module_of(app, name)
    monkeypatch.setattr(module, attr, None, raising=False)

    result = module.upimg_save("a.png", b"x", backend={"config": {}})
    assert result["code"] == 1
    assert result["message"] == "Please install %s module" % vendor


def test_disabled_processor_is_never_called(app):
    results = app.extensions["hooks"].call(
        "upimg_stream_processor", stream=b"x", suffix=".png"
    )
    assert results == []


def test_process_stream_rewrites_name_and_mime(monkeypatch):
    stub = StubManager(
        [{"code": 0, "data": {"stream": b"webp"}, "suffix": ".webp"}]
    )
    monkeypatch.setattr(images, "get_hook_manager", lambda: stub)

    stream, filename, mime = images.process_stream(b"jpeg", "photo.png", "image/png")

    assert stream == b"webp"
    assert filename == "photo.webp"
    assert mime == "image/webp"


def test_process_stream_ignores_failed_hooks(monkeypatch):
    #: 用老字段 msg：第三方处理器可能还没改，核心只判 code，不该受影响。
    stub = StubManager([{"code": 1, "msg": "boom"}])
    monkeypatch.setattr(images, "get_hook_manager", lambda: stub)

    assert images.process_stream(b"jpeg", "photo.png", "image/png") == (
        b"jpeg",
        "photo.png",
        "image/png",
    )


def test_process_stream_skips_videos(monkeypatch):
    monkeypatch.setattr(images, "get_hook_manager", lambda: StubManager([]))

    assert images.process_stream(b"video", "clip.mp4", "video/mp4") == (
        b"video",
        "clip.mp4",
        "video/mp4",
    )


def test_imgproc_skips_gif(app):
    """GIFs pass through untouched, even when the suffix lies about the format."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    frames = [module.Image.new("RGB", (2, 2), color) for color in ("red", "blue")]
    frames[0].save(source, "GIF", save_all=True, append_images=frames[1:])
    payload = source.getvalue()

    result = module.upimg_stream_processor(payload, ".gif", {"quality": 50})
    assert result["code"] == 0
    assert result["suffix"] == ".gif"
    assert result["data"]["stream"] == payload

    #: 后缀改成 .png 也不处理：判断看文件头，不看后缀。
    renamed = module.upimg_stream_processor(payload, ".png", {"quality": 50})
    assert renamed["code"] == 0
    assert renamed["suffix"] == ".png"
    assert renamed["data"]["stream"] == payload


def test_imgproc_converts_a_png(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (2, 2), "red").save(source, "PNG")
    #: default quality=100 passes through; lower quality triggers WebP re-encode.
    result = module.upimg_stream_processor(source.getvalue(), ".png", {"quality": 75})

    assert result["code"] == 0
    assert result["suffix"] == ".webp"
    assert result["data"]["stream"][:4] == b"RIFF"


def test_imgproc_converts_mislabeled_heif(app):
    """相册导出的 HEIC/HEIF 常被改名成 .png/.jpg 上传，按内容解码后转 WebP。"""
    module = module_of(app, "imgproc")
    if module.Image is None or module.register_heif_opener is None:
        pytest.skip("Pillow / pillow-heif is not installed")

    source = BytesIO()
    module.Image.new("RGB", (2, 2), "red").save(source, "HEIF")
    result = module.upimg_stream_processor(
        source.getvalue(), ".png", {"to_webp": True, "quality": 75}
    )

    assert result["code"] == 0
    assert result["suffix"] == ".webp"
    assert result["data"]["stream"][:4] == b"RIFF"


def test_imgproc_converts_heic_and_avif_suffixes(app):
    module = module_of(app, "imgproc")
    if module.Image is None or module.register_heif_opener is None:
        pytest.skip("Pillow / pillow-heif is not installed")

    for suffix, fmt in ((".heic", "HEIF"), (".avif", "AVIF")):
        source = BytesIO()
        module.Image.new("RGB", (2, 2), "red").save(source, fmt)
        payload = source.getvalue()

        result = module.upimg_stream_processor(
            payload, suffix, {"to_webp": True, "quality": 75}
        )
        assert result["code"] == 0
        assert result["suffix"] == ".webp"
        assert result["data"]["stream"][:4] == b"RIFF"

        #: to_webp 关闭且 quality<100 时按原格式重新编码。
        kept = module.upimg_stream_processor(
            payload, suffix, {"to_webp": False, "quality": 50}
        )
        assert kept["code"] == 0
        assert kept["suffix"] == suffix


def test_imgproc_passthrough_at_default_quality(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (2, 2), "red").save(source, "PNG")
    #: quality=100 + to_webp=False → pass through unchanged.
    result = module.upimg_stream_processor(
        source.getvalue(), ".png", {"to_webp": False}
    )

    assert result["code"] == 0
    assert result["suffix"] == ".png"
    assert result["data"]["stream"] == source.getvalue()


def test_imgproc_keeps_transparency(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGBA", (2, 2), (255, 0, 0, 0)).save(source, "PNG")
    result = module.upimg_stream_processor(source.getvalue(), ".png", {"quality": 75})

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as converted:
        assert converted.mode == "RGBA"
        assert converted.getpixel((0, 0))[3] == 0


def test_imgproc_quality_is_configurable(app):
    module = module_of(app, "imgproc")

    assert module._quality({"quality": 40}) == 40
    assert module._quality({"quality": 500}) == module.MAX_QUALITY
    assert module._quality({"quality": 0}) == module.DEFAULT_QUALITY
    assert module._quality({"quality": None}) == module.DEFAULT_QUALITY
    assert module._quality({}) == module.DEFAULT_QUALITY
    assert module.DEFAULT_QUALITY == 100


def test_imgproc_keep_original_format(app):
    """to_webp=False + quality<100 keeps JPEG as JPEG."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (2, 2), "blue").save(source, "JPEG")
    result = module.upimg_stream_processor(
        source.getvalue(), ".jpg", {"to_webp": False, "quality": 50}
    )

    assert result["code"] == 0
    assert result["suffix"] in (".jpg", ".jpeg")
    with module.Image.open(BytesIO(result["data"]["stream"])) as img:
        assert img.format == "JPEG"


def test_imgproc_alpha_forces_png(app):
    """RGBA images keep PNG even when to_webp=False (JPEG can't do alpha)."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGBA", (2, 2), (255, 0, 0, 128)).save(source, "PNG")
    result = module.upimg_stream_processor(
        source.getvalue(), ".png", {"to_webp": False, "quality": 50}
    )

    assert result["code"] == 0
    assert result["suffix"] == ".png"
    with module.Image.open(BytesIO(result["data"]["stream"])) as img:
        assert img.mode == "RGBA"


def test_imgproc_resize_scales_down(app):
    """Resize shrinks an oversized image proportionally."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (800, 600), "green").save(source, "JPEG")
    result = module.upimg_stream_processor(
        source.getvalue(), ".jpg",
        {"resize": True, "max_width": 400, "max_height": 400, "quality": 100, "to_webp": False},
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as img:
        #: thumbnail keeps aspect ratio: 800×600 → 400×300
        assert img.width == 400
        assert img.height == 300


def test_imgproc_resize_noop_when_small(app):
    """Resize does nothing when the image is already within limits."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (100, 80), "green").save(source, "JPEG")
    result = module.upimg_stream_processor(
        source.getvalue(), ".jpg",
        {"resize": True, "max_width": 400, "max_height": 400, "quality": 100, "to_webp": False},
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as img:
        assert img.width == 100
        assert img.height == 80


def test_imgproc_all_off_passthrough(app):
    """All switches off + quality=100 → original bytes pass through."""
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (2, 2), "red").save(source, "PNG")
    result = module.upimg_stream_processor(
        source.getvalue(), ".png",
        {"to_webp": False, "resize": False},
    )

    assert result["code"] == 0
    assert result["suffix"] == ".png"
    assert result["data"]["stream"] == source.getvalue()


def test_imgproc_max_dimensions(app):
    module = module_of(app, "imgproc")

    assert module._max_dimensions({"max_width": 800, "max_height": 600}) == (800, 600)
    assert module._max_dimensions({}) == (module.DEFAULT_MAX_WIDTH, module.DEFAULT_MAX_HEIGHT)
    assert module._max_dimensions({"max_width": 99999, "max_height": 0}) == (module.MAX_DIM, module.MIN_DIM)


def _plain_png(module, size, color="white"):
    source = BytesIO()
    module.Image.new("RGB", size, color).save(source, "PNG")
    return source.getvalue()


def _colors_on_a_white_canvas(picture):
    """How many distinct colours a (mostly white) picture has."""
    return picture.convert("RGB").getcolors(maxcolors=1000000)


def test_imgproc_text_watermark_renders(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {"to_webp": False, "watermark": True, "watermark_text": "TEST"},
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        assert len(_colors_on_a_white_canvas(out)) > 1


def test_imgproc_watermark_position_is_respected(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {
            "to_webp": False,
            "watermark": True,
            "watermark_text": "TEST",
            "watermark_position": "bottom-right",
        },
    )

    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        picture = out.convert("RGB")
        assert len(picture.crop((0, 0, 40, 40)).getcolors(maxcolors=1000000)) == 1
        assert len(picture.crop((140, 100, 200, 160)).getcolors(maxcolors=1000000)) > 1


def test_imgproc_tile_watermark_covers_the_canvas(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {
            "to_webp": False,
            "watermark": True,
            "watermark_text": "X",
            "watermark_position": "tile",
        },
    )

    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        picture = out.convert("RGB")
        assert len(picture.crop((0, 0, 40, 40)).getcolors(maxcolors=1000000)) > 1
        assert len(picture.crop((140, 100, 200, 160)).getcolors(maxcolors=1000000)) > 1


def test_imgproc_image_watermark_from_a_local_file(app, tmp_path):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    logo = tmp_path / "logo.png"
    module.Image.new("RGBA", (40, 20), (255, 0, 0, 255)).save(logo, "PNG")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {
            "to_webp": False,
            "watermark": True,
            "watermark_type": "image",
            "watermark_image": str(logo),
            "watermark_scale": 30,
            "watermark_opacity": 100,
        },
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        picture = out.convert("RGB")
    bottom = picture.crop((100, 100, 200, 160))
    reds = [color for _, color in bottom.getcolors(maxcolors=1000000) if color[0] > color[2] + 20]
    assert reds


def test_imgproc_image_watermark_missing_file_is_skipped(app, tmp_path):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {
            "to_webp": False,
            "watermark": True,
            "watermark_type": "image",
            "watermark_image": str(tmp_path / "missing.png"),
        },
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        assert len(_colors_on_a_white_canvas(out)) == 1


def test_imgproc_watermark_skips_tiny_images(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (40, 40)),
        ".png",
        {"to_webp": False, "watermark": True, "watermark_text": "TEST"},
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        assert len(_colors_on_a_white_canvas(out)) == 1


def test_imgproc_watermark_without_text_leaves_pixels_alone(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    result = module.upimg_stream_processor(
        _plain_png(module, (200, 160)),
        ".png",
        {"to_webp": False, "watermark": True, "watermark_text": "   "},
    )

    assert result["code"] == 0
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        assert len(_colors_on_a_white_canvas(out)) == 1


def test_imgproc_watermark_keeps_jpeg_encodable(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = BytesIO()
    module.Image.new("RGB", (400, 300), "blue").save(source, "JPEG")

    result = module.upimg_stream_processor(
        source.getvalue(),
        ".jpg",
        {"to_webp": False, "quality": 90, "watermark": True, "watermark_text": "TEST"},
    )

    assert result["code"] == 0
    assert result["suffix"] in (".jpg", ".jpeg")
    with module.Image.open(BytesIO(result["data"]["stream"])) as out:
        assert out.format == "JPEG"
        assert out.mode == "RGB"


def test_imgproc_watermark_font_falls_back(app):
    module = module_of(app, "imgproc")
    if module.ImageFont is None:
        pytest.skip("Pillow is not installed")

    font = module._load_font(20, {"watermark_font": "/nonexistent/font.ttf"})
    assert font is not None


def test_imgproc_watermark_is_off_by_default(app):
    module = module_of(app, "imgproc")
    if module.Image is None:
        pytest.skip("Pillow is not installed")

    source = _plain_png(module, (200, 160))
    result = module.upimg_stream_processor(source, ".png", {"to_webp": False})

    assert result["data"]["stream"] == source
