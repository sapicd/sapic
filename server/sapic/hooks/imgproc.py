# -*- coding: utf-8 -*-
"""imgproc — built-in image post-processor (compression, resize, watermark, …).

Processor contract (kept from v1): ``upimg_stream_processor(stream, suffix,
config=None)`` returns ``{"code": 0, "data": {"stream": <bytes>}, "suffix":
suffix}``; any other result is ignored by :func:`sapic.libs.images.
process_stream`, so a broken or unwanted conversion can never break an upload.

Capabilities (each has its own toggle):
- Compression: re-encode at a lower quality (default 100 = pass through).
- WebP: convert output to WebP for smaller files.
- Resize: scale down images that exceed max width/height.
- Watermark: text or image stamp at a corner, in the centre or tiled, with
  configurable opacity and size. A watermark that cannot be drawn (missing
  logo, font without CJK glyphs) returns the picture untouched instead of
  failing the upload.
GIF images are never re-encoded: Pillow only keeps the frame it loaded, so any
conversion or resize would silently destroy the animation.
Disabled by default.
"""

from __future__ import annotations

import logging
from io import BytesIO

try:
    from PIL import Image, ImageDraw, ImageFont
except ImportError:  # pragma: no cover - optional dependency
    Image = None
    ImageDraw = None
    ImageFont = None

try:
    from pillow_heif import register_heif_opener
except ImportError:  # pragma: no cover - optional dependency
    register_heif_opener = None

if register_heif_opener is not None:
    #: HEIC/HEIF/AVIF 解码支持：系统相册导出的图片常被改名成 .jpg/.png 上传，
    #: 不注册插件时 Pillow 会直接报 UnidentifiedImageError，导致转换被跳过。
    register_heif_opener()

__version__ = "0.4.0"
__author__ = "blunt"
__description__ = "图片内置处理器（压缩、转换格式、限制尺寸、水印）"
__catalog__ = "processor"
__state__ = "disabled"

SUFFIXES = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".tiff",
    ".tif",
    ".heic",
    ".heif",
    ".avif",
)
#: GIF 的两种签名：动图不能重新编码，判断按文件头而不是后缀（改名很常见）。
GIF_MAGICS = (b"GIF87a", b"GIF89a")
DEFAULT_QUALITY = 100
MIN_QUALITY = 1
MAX_QUALITY = 100
DEFAULT_TO_WEBP = True
DEFAULT_MAX_WIDTH = 4096
DEFAULT_MAX_HEIGHT = 4096
MIN_DIM = 1
MAX_DIM = 16384
NUMBER_FIELD_STYLE = "max-width: 140px"

logger = logging.getLogger(__name__)

#: Watermark defaults: 35% white text/image, height ~8% of the short edge.
DEFAULT_WATERMARK_OPACITY = 35
DEFAULT_WATERMARK_SCALE = 8
#: 小于这个短边的图片不加水印（水印会盖住画面，也没有可读性）。
WATERMARK_MIN_SIZE = 64
#: 水印与图片边缘的距离（px）。
WATERMARK_MARGIN = 16
WATERMARK_POSITIONS = (
    "bottom-right",
    "bottom-left",
    "top-right",
    "top-left",
    "center",
    "tile",
)
#: 未配置字体时按顺序探测，覆盖常见的容器镜像与 macOS 开发机。
#: 一个都找不到时回退 Pillow 内置位图字体（只适合英文水印）。
DEFAULT_FONT_PATHS = (
    "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
    "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    "/System/Library/Fonts/PingFang.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/Library/Fonts/Arial Unicode.ttf",
)

#: Format decisions when *not* converting to WebP.
_FORMAT_MAP = {
    ".jpg": ("JPEG", ".jpg"),
    ".jpeg": ("JPEG", ".jpeg"),
    ".png": ("PNG", ".png"),
    ".webp": ("WEBP", ".webp"),
    ".bmp": ("PNG", ".png"),
    ".tiff": ("PNG", ".png"),
    ".tif": ("PNG", ".png"),
    ".heic": ("HEIF", ".heic"),
    ".heif": ("HEIF", ".heif"),
    ".avif": ("AVIF", ".avif"),
}


def hook_manifest():
    return {
        "title": "图片处理",
        "title_key": "hooks.imgproc.title",
        "description_key": "hooks.imgproc.description",
        "catalog": "processor",
        "config_schema": [
            {
                "key": "quality",
                "type": "number",
                "label": "压缩质量",
                "label_key": "hooks.imgproc.fields.quality.label",
                "default": DEFAULT_QUALITY,
                "min": MIN_QUALITY,
                "max": MAX_QUALITY,
                "style": NUMBER_FIELD_STYLE,
                "help": "1-100，100=不压缩（直通原图），数值越小体积越小但越模糊",
                "help_key": "hooks.imgproc.fields.quality.hint",
            },
            {
                "key": "to_webp",
                "type": "switch",
                "label": "转为 WebP",
                "label_key": "hooks.imgproc.fields.to_webp.label",
                "default": DEFAULT_TO_WEBP,
                "help": "开启后转为 WebP 格式（体积更小）；关闭则保持原始格式",
                "help_key": "hooks.imgproc.fields.to_webp.hint",
            },
            {
                "key": "resize",
                "type": "switch",
                "label": "限制尺寸",
                "label_key": "hooks.imgproc.fields.resize.label",
                "default": False,
                "help": "开启后，超过最大宽高的图片将被等比缩小",
                "help_key": "hooks.imgproc.fields.resize.hint",
            },
            {
                "key": "max_width",
                "type": "number",
                "label": "最大宽度 (px)",
                "label_key": "hooks.imgproc.fields.max_width.label",
                "default": DEFAULT_MAX_WIDTH,
                "min": MIN_DIM,
                "max": MAX_DIM,
                "style": NUMBER_FIELD_STYLE,
                "depends_on": {"key": "resize", "value": True},
                "help": "超过此宽度的图片将被等比缩小",
                "help_key": "hooks.imgproc.fields.max_width.hint",
            },
            {
                "key": "max_height",
                "type": "number",
                "label": "最大高度 (px)",
                "label_key": "hooks.imgproc.fields.max_height.label",
                "default": DEFAULT_MAX_HEIGHT,
                "min": MIN_DIM,
                "max": MAX_DIM,
                "style": NUMBER_FIELD_STYLE,
                "depends_on": {"key": "resize", "value": True},
                "help": "超过此高度的图片将被等比缩小",
                "help_key": "hooks.imgproc.fields.max_height.hint",
            },
            {
                "key": "watermark",
                "type": "switch",
                "label": "添加水印",
                "label_key": "hooks.imgproc.fields.watermark.label",
                "default": False,
                "help": "在图片上叠加文字或图片水印；动图与短边小于 64px 的图片会跳过",
                "help_key": "hooks.imgproc.fields.watermark.hint",
            },
            {
                "key": "watermark_type",
                "type": "select",
                "label": "水印类型",
                "label_key": "hooks.imgproc.fields.watermark_type.label",
                "default": "text",
                "options": [
                    {"value": "text", "label": "文字"},
                    {"value": "image", "label": "图片"},
                ],
                "depends_on": {"key": "watermark", "value": True},
                "help": "文字使用「水印文字」，图片使用服务器上的水印文件",
                "help_key": "hooks.imgproc.fields.watermark_type.hint",
            },
            {
                "key": "watermark_text",
                "type": "input",
                "label": "水印文字",
                "label_key": "hooks.imgproc.fields.watermark_text.label",
                "default": "",
                "placeholder": "例如 © example.com",
                "placeholder_key": "hooks.imgproc.fields.watermark_text.placeholder",
                "depends_on": {"key": "watermark", "value": True},
                "help": "文字水印需要支持中文的字体；留空「水印字体」时自动探测系统字体",
                "help_key": "hooks.imgproc.fields.watermark_text.hint",
            },
            {
                "key": "watermark_image",
                "type": "input",
                "label": "水印图片（本地路径）",
                "label_key": "hooks.imgproc.fields.watermark_image.label",
                "default": "",
                "placeholder": "例如 /srv/sapic/logo.png",
                "placeholder_key": "hooks.imgproc.fields.watermark_image.placeholder",
                "depends_on": {"key": "watermark", "value": True},
                "help": "服务器上的 PNG/JPG 绝对路径，高度按「水印大小」等比缩放；读不到时跳过水印",
                "help_key": "hooks.imgproc.fields.watermark_image.hint",
            },
            {
                "key": "watermark_position",
                "type": "select",
                "label": "水印位置",
                "label_key": "hooks.imgproc.fields.watermark_position.label",
                "default": "bottom-right",
                "options": [
                    {"value": "bottom-right", "label": "右下角"},
                    {"value": "bottom-left", "label": "左下角"},
                    {"value": "top-right", "label": "右上角"},
                    {"value": "top-left", "label": "左上角"},
                    {"value": "center", "label": "居中"},
                    {"value": "tile", "label": "平铺"},
                ],
                "depends_on": {"key": "watermark", "value": True},
                "help": "平铺会把水印铺满整张图，适合防盗图",
                "help_key": "hooks.imgproc.fields.watermark_position.hint",
            },
            {
                "key": "watermark_opacity",
                "type": "number",
                "label": "水印不透明度 (%)",
                "label_key": "hooks.imgproc.fields.watermark_opacity.label",
                "default": DEFAULT_WATERMARK_OPACITY,
                "min": 0,
                "max": 100,
                "style": NUMBER_FIELD_STYLE,
                "depends_on": {"key": "watermark", "value": True},
                "help": "0=完全透明（等于不加），100=完全不透明",
                "help_key": "hooks.imgproc.fields.watermark_opacity.hint",
            },
            {
                "key": "watermark_scale",
                "type": "number",
                "label": "水印大小 (%)",
                "label_key": "hooks.imgproc.fields.watermark_scale.label",
                "default": DEFAULT_WATERMARK_SCALE,
                "min": 1,
                "max": 50,
                "style": NUMBER_FIELD_STYLE,
                "depends_on": {"key": "watermark", "value": True},
                "help": "水印高度占图片短边的百分比，默认 8",
                "help_key": "hooks.imgproc.fields.watermark_scale.hint",
            },
            {
                "key": "watermark_font",
                "type": "input",
                "label": "水印字体（本地路径）",
                "label_key": "hooks.imgproc.fields.watermark_font.label",
                "default": "",
                "placeholder": "留空自动探测",
                "placeholder_key": "hooks.imgproc.fields.watermark_font.placeholder",
                "depends_on": {"key": "watermark", "value": True},
                "help": "中文水印必须指向 .ttf/.ttc；找不到可用字体时水印会被跳过，不影响上传",
                "help_key": "hooks.imgproc.fields.watermark_font.hint",
            },
        ],
    }


def _quality(config=None) -> int:
    """Clamp the configured quality; unusable values fall back to the default."""
    try:
        value = int((config or {}).get("quality"))
    except (TypeError, ValueError):
        return DEFAULT_QUALITY
    if value <= 0:
        return DEFAULT_QUALITY
    if value > MAX_QUALITY:
        return MAX_QUALITY
    return max(MIN_QUALITY, value)


def _bool_from_config(config, key: str, default: bool = False) -> bool:
    """Read a boolean config value, tolerating string representations."""
    value = (config or {}).get(key)
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def _to_webp(config=None) -> bool:
    """Whether to convert output to WebP format."""
    return _bool_from_config(config, "to_webp", DEFAULT_TO_WEBP)


def _resize_enabled(config=None) -> bool:
    """Whether to limit output dimensions."""
    return _bool_from_config(config, "resize", False)


def _max_dimensions(config=None):
    """Return (max_width, max_height), clamped to reasonable bounds."""
    cfg = config or {}
    try:
        w = int(cfg.get("max_width", DEFAULT_MAX_WIDTH))
        h = int(cfg.get("max_height", DEFAULT_MAX_HEIGHT))
    except (TypeError, ValueError):
        return DEFAULT_MAX_WIDTH, DEFAULT_MAX_HEIGHT
    return max(MIN_DIM, min(w, MAX_DIM)), max(MIN_DIM, min(h, MAX_DIM))


def _output_format(suffix: str, to_webp: bool, has_alpha: bool):
    """Return (PIL_format, out_suffix) for the given settings."""
    if to_webp:
        return "WEBP", ".webp"
    #: JPEG cannot carry transparency – fall back to PNG for RGBA images.
    if has_alpha:
        return "PNG", ".png"
    return _FORMAT_MAP.get(str(suffix).lower(), ("PNG", ".png"))


def _has_alpha(picture) -> bool:
    """Palette images hide transparency in ``info`` instead of the mode."""
    return picture.mode in ("RGBA", "LA") or (
        picture.mode == "P" and "transparency" in picture.info
    )


def _watermark_enabled(config=None) -> bool:
    """Whether the watermark toggle is on."""
    return _bool_from_config(config, "watermark", False)


def _clamp_int(config, key: str, default: int, low: int, high: int) -> int:
    """Read an integer config value and clamp it into ``[low, high]``."""
    try:
        value = int((config or {}).get(key))
    except (TypeError, ValueError):
        return default
    return min(high, max(low, value))


def _watermark_type(config=None) -> str:
    value = str((config or {}).get("watermark_type") or "text").strip().lower()
    return value if value in ("text", "image") else "text"


def _watermark_position(config=None) -> str:
    value = str((config or {}).get("watermark_position") or "bottom-right")
    value = value.strip().lower()
    return value if value in WATERMARK_POSITIONS else "bottom-right"


def _load_font(size: int, config=None):
    """A TrueType font for the text watermark, else Pillow's bitmap default."""
    configured = str((config or {}).get("watermark_font") or "").strip()
    candidates = (configured,) if configured else DEFAULT_FONT_PATHS
    for path in candidates:
        try:
            return ImageFont.truetype(path, size)
        except (OSError, ValueError):
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        #: Pillow < 10.1 has no size argument on the default font.
        return ImageFont.load_default()


def _anchor(size, mark_size, position: str, margin: int):
    """Top-left corner of a watermark of ``mark_size`` on a ``size`` canvas."""
    width, height = size
    mark_w, mark_h = mark_size
    right = max(margin, width - mark_w - margin)
    bottom = max(margin, height - mark_h - margin)
    if position == "top-left":
        return margin, margin
    if position == "top-right":
        return right, margin
    if position == "bottom-left":
        return margin, bottom
    if position == "center":
        return max(0, (width - mark_w) // 2), max(0, (height - mark_h) // 2)
    return right, bottom


def _draw_text(layer, text: str, font, position: str, alpha: int) -> None:
    """Draw white text (with a dark stroke) onto the transparent layer."""
    draw = ImageDraw.Draw(layer)
    fill = (255, 255, 255, alpha)
    stroke = (0, 0, 0, max(1, alpha // 2))
    width, height = layer.size
    box = draw.textbbox((0, 0), text, font=font, stroke_width=1)
    mark_w, mark_h = box[2] - box[0], box[3] - box[1]

    if position == "tile":
        #: 间距按文字自身尺寸取倍数，密度足够防盗图，又不至于糊成一片。
        step_x = max(1, mark_w) * 2
        step_y = max(1, mark_h) * 3
        for y in range(0, height, step_y):
            for x in range(0, width, step_x):
                draw.text(
                    (x, y),
                    text,
                    font=font,
                    fill=fill,
                    stroke_width=1,
                    stroke_fill=stroke,
                )
        return

    x, y = _anchor((width, height), (mark_w, mark_h), position, WATERMARK_MARGIN)
    draw.text(
        (x - box[0], y - box[1]),
        text,
        font=font,
        fill=fill,
        stroke_width=1,
        stroke_fill=stroke,
    )


def _load_logo(config, short_edge: int):
    """The scaled, tinted logo, or ``None`` when the file cannot be used."""
    path = str((config or {}).get("watermark_image") or "").strip()
    if not path:
        return None
    try:
        with Image.open(path) as source:
            logo = source.convert("RGBA").copy()
    except Exception:
        logger.warning("imgproc: watermark image unreadable, skipping")
        return None

    scale = _clamp_int(config, "watermark_scale", DEFAULT_WATERMARK_SCALE, 1, 50)
    target_w = max(8, int(short_edge * scale / 100))
    if logo.width > target_w:
        ratio = target_w / logo.width
        logo = logo.resize((target_w, max(1, int(logo.height * ratio))), Image.LANCZOS)

    opacity = _clamp_int(config, "watermark_opacity", DEFAULT_WATERMARK_OPACITY, 0, 100)
    alpha = opacity * 255 // 100
    logo.putalpha(logo.getchannel("A").point(lambda value: value * alpha // 255))
    return logo


def _paste_logo(layer, logo, position: str) -> None:
    width, height = layer.size
    if position == "tile":
        step_x = logo.width + WATERMARK_MARGIN * 2
        step_y = logo.height + WATERMARK_MARGIN * 2
        for y in range(WATERMARK_MARGIN, height, step_y):
            for x in range(WATERMARK_MARGIN, width, step_x):
                layer.alpha_composite(logo, (x, y))
        return
    x, y = _anchor((width, height), logo.size, position, WATERMARK_MARGIN)
    layer.alpha_composite(logo, (max(0, x), max(0, y)))


def _apply_watermark(picture, config=None):
    """Draw the configured watermark and return a new picture.

    Any failure (missing logo, a font without the needed glyphs, an unsupported
    mode) returns the input untouched: a watermark must never break an upload.
    """
    short_edge = min(picture.size)
    if short_edge < WATERMARK_MIN_SIZE:
        return picture

    opacity = _clamp_int(config, "watermark_opacity", DEFAULT_WATERMARK_OPACITY, 0, 100)
    alpha = opacity * 255 // 100
    if alpha <= 0:
        return picture

    position = _watermark_position(config)
    layer = Image.new("RGBA", picture.size, (0, 0, 0, 0))
    try:
        if _watermark_type(config) == "image":
            logo = _load_logo(config, short_edge)
            if logo is None:
                return picture
            _paste_logo(layer, logo, position)
        else:
            text = str((config or {}).get("watermark_text") or "").strip()
            if not text:
                return picture
            scale = _clamp_int(config, "watermark_scale", DEFAULT_WATERMARK_SCALE, 1, 50)
            font = _load_font(max(12, int(short_edge * scale / 100)), config)
            _draw_text(layer, text, font, position, alpha)
        return Image.alpha_composite(picture.convert("RGBA"), layer)
    except Exception:
        logger.warning("imgproc: watermark skipped", exc_info=True)
        return picture


def upimg_stream_processor(stream, suffix, config=None, **kwargs):
    #: GIF 整类原样放行：Pillow 只加载第一帧，压缩、缩放、水印与转 WebP 都会让
    #: 动图变静图。按文件头判断，后缀是 .png 的「改名 GIF」同样跳过。
    if stream and stream[:6] in GIF_MAGICS:
        return {"code": 0, "data": {"stream": stream}, "suffix": suffix}

    quality = _quality(config)
    convert_webp = _to_webp(config)
    do_resize = _resize_enabled(config)
    do_watermark = _watermark_enabled(config)

    #: nothing to do — pass through unchanged.
    if quality >= MAX_QUALITY and not convert_webp and not do_resize and not do_watermark:
        return {"code": 0, "data": {"stream": stream}, "suffix": suffix}

    if Image is None:
        return {"code": 1, "message": "Please install Pillow module"}
    if not stream or str(suffix).lower() not in SUFFIXES:
        return {"code": 1, "message": "not a supported image format"}

    buffer = BytesIO()
    try:
        with Image.open(BytesIO(stream)) as picture:
            alpha = _has_alpha(picture)
            target = picture.convert("RGBA" if alpha else "RGB")

            #: Resize before encoding — thumbnail keeps aspect ratio.
            if do_resize:
                max_w, max_h = _max_dimensions(config)
                if target.width > max_w or target.height > max_h:
                    target.thumbnail((max_w, max_h), Image.LANCZOS)

            fmt, out_suffix = _output_format(suffix, convert_webp, alpha)
            #: 水印放在缩放之后，比例与最终交付的尺寸一致。
            if do_watermark:
                target = _apply_watermark(target, config)
                #: JPEG 不吃 alpha，复合后的 RGBA 必须转回 RGB 才能编码。
                if fmt == "JPEG" and target.mode == "RGBA":
                    target = target.convert("RGB")

            save_kwargs = {"format": fmt, "optimize": True}
            if fmt in ("JPEG", "WEBP", "HEIF", "AVIF"):
                save_kwargs["quality"] = quality
            target.save(buffer, **save_kwargs)
    except Exception as exc:
        logger.warning("imgproc: failed to process %s image: %s", suffix, exc)
        return {"code": 1, "message": str(exc)}
    return {"code": 0, "data": {"stream": buffer.getvalue()}, "suffix": out_suffix}