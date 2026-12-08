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
Disabled by default.
"""

from __future__ import annotations

from io import BytesIO

try:
    from PIL import Image
except ImportError:  # pragma: no cover - optional dependency
    Image = None

__version__ = "0.3.0"
__author__ = "blunt"
__description__ = "图片内置处理器（压缩、转换格式等）"
__catalog__ = "processor"
__state__ = "disabled"

SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif")
DEFAULT_QUALITY = 100
MIN_QUALITY = 1
MAX_QUALITY = 100
DEFAULT_TO_WEBP = True
DEFAULT_MAX_WIDTH = 4096
DEFAULT_MAX_HEIGHT = 4096
MIN_DIM = 1
MAX_DIM = 16384
NUMBER_FIELD_STYLE = "max-width: 140px"

#: Format decisions when *not* converting to WebP.
_FORMAT_MAP = {
    ".jpg": ("JPEG", ".jpg"),
    ".jpeg": ("JPEG", ".jpeg"),
    ".png": ("PNG", ".png"),
    ".webp": ("WEBP", ".webp"),
    ".bmp": ("PNG", ".png"),
    ".tiff": ("PNG", ".png"),
    ".tif": ("PNG", ".png"),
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


def upimg_stream_processor(stream, suffix, config=None, **kwargs):
    quality = _quality(config)
    convert_webp = _to_webp(config)
    do_resize = _resize_enabled(config)

    #: nothing to do — pass through unchanged.
    if quality >= MAX_QUALITY and not convert_webp and not do_resize:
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
            save_kwargs = {"format": fmt, "optimize": True}
            if fmt in ("JPEG", "WEBP"):
                save_kwargs["quality"] = quality
            target.save(buffer, **save_kwargs)
    except Exception as exc:
        return {"code": 1, "message": str(exc)}
    return {"code": 0, "data": {"stream": buffer.getvalue()}, "suffix": out_suffix}