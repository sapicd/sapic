# -*- coding: utf-8 -*-
"""Declarative UI vocabulary for hook front-ends.

Hooks describe their UI as JSON node trees; the frontend implements one
renderer. Every node type, key and value is whitelisted here so a hook can
never inject HTML or script: unknown types are dropped, unknown keys are
stripped, ``href`` values are scheme-checked, and ``action`` names must be
declared by the hook manifest. See :mod:`sapic.libs.hook` for how the tree is
produced and consumed.
"""

from __future__ import annotations

import json
import re

UI_VERSION = 1

MAX_TEXT = 2000
MAX_CHILDREN = 64
MAX_ROWS = 500
MAX_DEPTH = 8
#: Languages a hook may ship translations for; the frontend catalogue only has
#: these two, anything else is dropped.
SUPPORTED_LANGUAGES = ("zh", "en")
#: Cap on the serialized size of one hook's translations, bounding what an
#: untrusted third-party hook can push into the UI catalogue.
MAX_TRANSLATION_BYTES = 32 * 1024
#: Visible field names a hook may translate inside ``translations.<lang>.fields``.
TRANSLATION_FIELDS = (
    "label", "help", "placeholder", "legend", "title", "description",
    "text", "empty", "active_text", "inactive_text",
)

#: Named slots a hook may declare. Anything else is rejected by the server.
SLOTS = {
    "nav",
    "login.after_form",
    "profile",
    "user.setting",
    "admin.site_setting",
    "admin.hook_setting",
    "image.detail",
    "upload.after",
}

#: Only declarative rendering is supported. HTML/ESM modes are rejected and
#: downgraded to ``declarative`` so plugins cannot execute arbitrary front-end
#: code in the host application.
SLOT_MODES = {"declarative"}

#: Allowed icon prefixes. Hooks reference nominal icons; the frontend maps them
#: onto its own component library.
ICON_RE = re.compile(r"^(?:builtin|brand):[a-z0-9_\-]+$", re.IGNORECASE)

#: Optional i18n keys a hook may attach to its visible strings. The frontend
#: translates the key and falls back to the literal text when the catalogue has
#: no entry, so a hook can stay single-language and still be localisable.
KEY_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(?:\.[A-Za-z][A-Za-z0-9_]*)*$")
KEY_FIELDS = (
    "text_key",
    "title_key",
    "label_key",
    "description_key",
    "legend_key",
    "empty_key",
    "help_key",
    "placeholder_key",
)

#: Allowed node types and the keys each may carry.
_TYPE_KEYS = {
    # structural
    "fieldset": {"type", "legend", "legend_key", "status", "children", "when", "icon"},
    "group": {"type", "title", "title_key", "children", "when", "icon"},
    "row": {"type", "gap", "children", "when"},
    "col": {"type", "span", "children", "when"},
    "tabs": {"type", "children", "when"},
    "collapse": {"type", "children", "when"},
    "list": {"type", "empty", "empty_key", "children", "when"},
    "list_item": {"type", "title", "title_key", "description", "description_key",
                  "row_actions", "when"},
    # display
    "text": {"type", "text", "text_key", "muted", "when", "icon"},
    "alert": {"type", "level", "text", "text_key", "title", "title_key", "when"},
    "badge": {"type", "level", "text", "text_key", "when"},
    "image": {"type", "src", "alt", "fit", "width", "height", "preview", "href",
              "when"},
    "code": {"type", "text", "text_key", "when"},
    "divider": {"type", "label", "label_key", "when"},
    # input
    "input": {"type", "key", "label", "label_key", "default", "required", "help",
              "help_key", "readonly", "disabled", "placeholder", "placeholder_key",
              "maxlength", "prefix", "suffix", "when"},
    "number": {"type", "key", "label", "label_key", "default", "required", "help",
               "help_key", "disabled", "min", "max", "step", "when"},
    "password": {"type", "key", "label", "label_key", "default", "required", "help",
                 "help_key", "disabled", "placeholder", "placeholder_key", "when"},
    "textarea": {"type", "key", "label", "label_key", "default", "required", "help",
                  "help_key", "disabled", "placeholder", "placeholder_key",
                  "maxlength", "rows", "mono", "when"},
    "switch": {"type", "key", "label", "label_key", "default", "required", "disabled",
               "help", "help_key", "active_text", "inactive_text", "when"},
    "select": {"type", "key", "label", "label_key", "default", "required", "help",
               "help_key", "disabled", "placeholder", "placeholder_key", "multiple",
               "options", "source", "when"},
    "radio": {"type", "key", "label", "label_key", "default", "required", "disabled",
              "options", "when"},
    #: 文件选择：动作改为 multipart 提交，字节不会进入 values。
    "file": {"type", "key", "label", "label_key", "required", "multiple", "directory",
             "accept", "max_files", "max_bytes", "help", "help_key", "disabled",
             "placeholder", "placeholder_key", "when"},
    #: 贴边悬浮块：收起时是一行竖排文字，hover/聚焦再展开 ``children``
    #: （位置由前端固定，钩子只描述内容，不参与排版）。
    "dock": {"type", "text", "text_key", "icon", "children", "when"},
    # interactive
    "button": {"type", "text", "text_key", "action", "with_form", "confirm", "refresh",
               "icon", "variant", "size", "disabled", "disabled_reason", "when"},
    #: ``preview_src``：文案本身当触发点，点击在宿主光箱里看原图（不跳转、不铺图）。
    "link": {"type", "text", "text_key", "href", "target", "preview_src", "icon",
             "when"},
    "dropdown": {"type", "text", "text_key", "icon", "children", "when"},
    "dropdown_item": {"type", "text", "text_key", "action", "with_form", "confirm",
                      "danger", "disabled", "when"},
}

_CONTAINER_TYPES = {
    "fieldset", "group", "row", "col", "tabs", "collapse", "list", "dropdown",
    "dock",
}
_LEVELS = {"info", "notice", "success", "warn", "error"}
_VARIANTS = {"default", "primary", "success", "warn", "danger"}
_SIZES = {"small", "normal", "large"}
_LINK_SCHEMES = {"http", "https"}
_PLACEHOLDER = re.compile(r"\{(\w+)\}")

_STRING_KEYS = {
    "text", "label", "legend", "status", "title", "description", "help",
    "placeholder", "alt", "fit", "width", "height", "active_text",
    "inactive_text", "empty", "disabled_reason", "prefix", "suffix", "accept",
    "preview_src",
}
_NUM_KEYS = {"maxlength", "min", "max", "step", "rows", "gap", "span",
             "max_files", "max_bytes"}
#: ``target`` 不在其中：它取 ``blank``/``self`` 两个字符串，按布尔清洗会把
#: ``blank`` 变成 ``True``，前端再拿不到 ``_blank``（见 link 分支）。
_BOOL_KEYS = {
    "required", "readonly", "disabled", "multiple", "mono", "confirm",
    "with_form", "refresh", "danger", "muted", "directory",
    "preview",
}


def _text(value, limit=MAX_TEXT):
    if value is None:
        return None
    text = str(value)
    if limit and len(text) > limit:
        text = text[:limit]
    return text


def clean_key(value):
    """Return a whitelisted i18n key, ``None`` when it is not a dotted name."""
    if not isinstance(value, str):
        return None
    key = value.strip()
    if not key or len(key) > 64 or not KEY_RE.match(key):
        return None
    return key


def clean_translations(value):
    """Whitelisted ``translations`` map of a hook manifest.

    A hook ships its own localized strings here so third-party hooks stay
    localisable without the host pre-seeding a catalogue. Shape::

        {"en": {"title": str, "description": str, "fields": {key: {...}}}}

    Only ``zh``/``en`` are accepted; values are plain text and the whole map is
    size-capped. Anything malformed is dropped silently.
    """
    if not isinstance(value, dict):
        return {}
    result = {}
    for lang, catalog in value.items():
        if lang not in SUPPORTED_LANGUAGES or not isinstance(catalog, dict):
            continue
        entry = {}
        for name in ("title", "description"):
            text = _text(catalog.get(name))
            if text:
                entry[name] = text
        fields = catalog.get("fields")
        if isinstance(fields, dict):
            cleaned = {}
            for field_key, texts in fields.items():
                if not isinstance(field_key, str) or not field_key:
                    continue
                if not isinstance(texts, dict):
                    continue
                item = {}
                for name in TRANSLATION_FIELDS:
                    text = _text(texts.get(name))
                    if text:
                        item[name] = text
                #: select/radio 的选项文案按 value 翻译：{"qiniu": "Qiniu moderation", ...}
                options = texts.get("options")
                if isinstance(options, dict):
                    cleaned_options = {}
                    for opt_value, opt_label in options.items():
                        if not isinstance(opt_value, str) or not opt_value:
                            continue
                        text = _text(opt_label)
                        if text:
                            cleaned_options[_text(opt_value, 64)] = text
                    if cleaned_options:
                        item["options"] = cleaned_options
                if item:
                    cleaned[_text(field_key, 64)] = item
            if cleaned:
                entry["fields"] = cleaned
        if entry:
            result[lang] = entry
    try:
        if len(json.dumps(result, ensure_ascii=False).encode("utf-8")) > MAX_TRANSLATION_BYTES:
            return {}
    except (TypeError, ValueError):
        return {}
    return result


def _expand(text, context):
    if not context:
        return text

    def _sub(match):
        key = match.group(1)
        return str(context[key]) if key in context else match.group(0)

    return _PLACEHOLDER.sub(_sub, text)


def _clean_href(href, context):
    if not isinstance(href, str):
        return None
    if href.startswith("//"):
        #: protocol-relative URLs are treated as unsafe
        return None
    if not href.startswith("/"):
        scheme = href.split(":", 1)[0].lower()
        if scheme not in _LINK_SCHEMES:
            return None
    return _expand(href, context)


def _eval_when(when, values):
    if not isinstance(when, dict):
        return True
    field = when.get("field")
    op = when.get("op")
    expected = when.get("value")
    actual = values.get(field) if isinstance(values, dict) else None
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "in":
        return actual in (expected or [])
    if op == "not_in":
        return actual not in (expected or [])
    if op == "truthy":
        return bool(actual)
    if op == "falsy":
        return not actual
    return True


def _clean_options(options):
    if not isinstance(options, list):
        return []
    result = []
    seen = set()
    for option in options[:MAX_CHILDREN]:
        if not isinstance(option, dict):
            continue
        value = option.get("value")
        label = option.get("label", option.get("value"))
        if value is None or label is None:
            continue
        key = str(value)
        if key in seen:
            continue
        seen.add(key)
        result.append({"value": value, "label": _text(label)})
    return result


def _clean_row_actions(actions, declared):
    if not isinstance(actions, list):
        return []
    result = []
    for action in actions[:MAX_CHILDREN]:
        if not isinstance(action, dict):
            continue
        name = action.get("action")
        if not name or (declared is not None and name not in declared):
            continue
        item = {"action": _text(name, 64), "text": _text(action.get("text") or name)}
        if action.get("confirm"):
            item["confirm"] = True
        if action.get("danger"):
            item["danger"] = True
        result.append(item)
    return result


def clean_node(node, actions=None, values=None, context=None, depth=0):
    if not isinstance(node, dict):
        return None
    node = dict(node)
    ntype = node.get("type")
    if ntype not in _TYPE_KEYS:
        return None

    if node.get("when") is not None and not _eval_when(node["when"], values or {}):
        return None

    allowed = _TYPE_KEYS[ntype]
    out = {"type": ntype}

    for key in allowed:
        if key not in node:
            continue
        value = node[key]
        if key in _STRING_KEYS:
            value = _text(value)
            if value is None:
                continue
        elif key in _NUM_KEYS:
            try:
                value = int(value)
            except (TypeError, ValueError):
                continue
        elif key in _BOOL_KEYS:
            value = bool(value)
            if not value:
                continue
        else:
            #: handled explicitly below
            continue
        out[key] = value

    for field in KEY_FIELDS:
        if field in allowed and field in node:
            i18n_key = clean_key(node[field])
            if i18n_key:
                out[field] = i18n_key

    if "level" in node and "level" in allowed:
        out["level"] = node["level"] if node["level"] in _LEVELS else "info"
    if "variant" in node and "variant" in allowed:
        out["variant"] = node["variant"] if node["variant"] in _VARIANTS else "default"
    if "size" in node and "size" in allowed:
        out["size"] = node["size"] if node["size"] in _SIZES else "normal"
    if "icon" in node and "icon" in allowed and ICON_RE.match(str(node["icon"])):
        out["icon"] = str(node["icon"])
    if "key" in node and "key" in allowed and node["key"]:
        out["key"] = _text(node["key"], 64)
    if "default" in node and "default" in allowed:
        value = node["default"]
        if isinstance(value, str):
            value = _text(value)
        out["default"] = value
    if "options" in node and "options" in allowed:
        out["options"] = _clean_options(node["options"])
    if "row_actions" in node and "row_actions" in allowed:
        out["row_actions"] = _clean_row_actions(node["row_actions"], actions)

    if ntype == "image":
        #: ``src`` 与 ``href`` 同一套校验（站内路径或 http(s)、展开 context
        #: 占位符、拒绝 ``//host`` 与伪协议）；没有可用地址的图片节点没有意义。
        src = _clean_href(node.get("src"), context)
        if src is None:
            return None
        out["src"] = src
        #: 图片可点外跳（悬浮面板里的赞助图）；不给 ``href`` 就只是展示。
        href = _clean_href(node.get("href"), context)
        if href is not None:
            out["href"] = href

    if ntype == "link":
        href = _clean_href(node.get("href"), context)
        #: 点击看大图的文案可以没有 href：图片地址同样按链接规则校验，
        #: 两个地址都不可用时这个节点什么也做不了，直接丢掉。
        preview_src = _clean_href(node.get("preview_src"), context)
        if href is None and preview_src is None:
            return None
        if href is not None:
            out["href"] = href
        if preview_src is not None:
            out["preview_src"] = preview_src
        out["target"] = node.get("target") if node.get("target") in (
            "blank", "self") else "self"

    if ntype == "button":
        action = node.get("action")
        refresh = bool(node.get("refresh"))
        if action:
            if actions is not None and action not in actions:
                return None
            out["action"] = _text(action, 64)
        elif not refresh:
            return None
        if refresh:
            out["refresh"] = True

    if ntype == "dropdown_item":
        action = node.get("action")
        if not action or (actions is not None and action not in actions):
            return None
        out["action"] = _text(action, 64)

    if ntype in _CONTAINER_TYPES and "children" in node:
        children = node["children"]
        if not isinstance(children, list):
            children = []
        cleaned = []
        for child in children[:MAX_CHILDREN]:
            if depth + 1 <= MAX_DEPTH:
                sub = clean_node(child, actions, values, context, depth + 1)
                if sub is not None:
                    cleaned.append(sub)
        out["children"] = cleaned

    return out


def clean_tree(nodes, actions=None, values=None, context=None):
    if nodes is None:
        return []
    if isinstance(nodes, dict):
        nodes = [nodes]
    if not isinstance(nodes, list):
        return []
    result = []
    for node in nodes[:MAX_CHILDREN]:
        cleaned = clean_node(node, actions, values, context, depth=0)
        if cleaned is not None:
            result.append(cleaned)
    return result


def clean_fields(fields):
    if not isinstance(fields, list):
        return []
    result = []
    seen = set()
    for field in fields[:MAX_CHILDREN]:
        if not isinstance(field, dict):
            continue
        ftype = field.get("type")
        if ftype not in ("input", "number", "password", "textarea",
                         "switch", "select", "radio"):
            continue
        key = field.get("key")
        if not key or key in seen:
            continue
        seen.add(key)
        item = {"type": ftype, "key": _text(key, 64),
                "label": _text(field.get("label") or key)}
        if field.get("default") is not None:
            default = field["default"]
            #: 数字控件需要真数字，字符串会让前端的 el-input-number 失配。
            if ftype == "number" and isinstance(default, (int, float)):
                item["default"] = int(default)
            #: 开关需要真布尔，字符串会让前端 switch 和 _read_config_value 误判。
            elif ftype == "switch" and isinstance(default, bool):
                item["default"] = default
            else:
                item["default"] = _text(default, MAX_TEXT)
        if field.get("required"):
            item["required"] = True
        if field.get("help"):
            item["help"] = _text(field["help"])
        if field.get("placeholder"):
            item["placeholder"] = _text(field["placeholder"])
        for name in ("label_key", "help_key", "placeholder_key"):
            i18n_key = clean_key(field.get(name))
            if i18n_key:
                item[name] = i18n_key
        if field.get("format"):
            item["format"] = _text(field["format"], 32)
        if field.get("style"):
            item["style"] = _text(field["style"], 128)
        if field.get("depends_on") and isinstance(field["depends_on"], dict):
            dep = field["depends_on"]
            key = _text(dep.get("key"), 64)
            if key:
                item["depends_on"] = {"key": key, "value": dep.get("value")}
        if ftype in ("select", "radio") and field.get("options"):
            item["options"] = _clean_options(field["options"])
        if ftype == "select" and field.get("multiple"):
            item["multiple"] = True
        if field.get("source"):
            item["source"] = _text(field["source"], 64)
        if ftype == "number":
            for bound in ("min", "max", "step"):
                try:
                    item[bound] = int(field[bound])
                except (KeyError, TypeError, ValueError):
                    continue
        result.append(item)
    return result


def clean_actions(actions):
    if not isinstance(actions, list):
        return []
    result = []
    seen = set()
    for action in actions[:MAX_CHILDREN]:
        if not isinstance(action, dict):
            continue
        name = action.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        item = {"name": _text(name, 64),
                "label": _text(action.get("label") or name)}
        scope = _text(action.get("scope") or "", 32)
        #: 只认这两个值；拼错的一律丢弃，后端按管理员处理（见 views/hooks.py）。
        if scope in ("user", "admin"):
            item["scope"] = scope
        if action.get("with_form"):
            item["with_form"] = True
        if action.get("confirm"):
            item["confirm"] = True
        result.append(item)
    return result


def clean_sources(sources):
    if not isinstance(sources, list):
        return []
    result = []
    seen = set()
    for source in sources[:MAX_CHILDREN]:
        if not isinstance(source, dict):
            continue
        name = source.get("name")
        if not name or name in seen:
            continue
        seen.add(name)
        result.append({"name": _text(name, 64),
                      "label": _text(source.get("label") or name)})
    return result


def clean_slots(slots):
    if not isinstance(slots, list):
        return []
    result = []
    seen = set()
    for slot in slots[:MAX_CHILDREN]:
        if not isinstance(slot, dict):
            continue
        name = slot.get("name")
        if not name or name not in SLOTS or name in seen:
            continue
        seen.add(name)
        result.append({"name": name, "mode": "declarative"})
    return result


def clean_result(result):
    if not isinstance(result, dict):
        result = {}
    try:
        code = int(result.get("code", 0))
    except (TypeError, ValueError):
        code = 0
    out = {"code": code}
    message = result.get("message") or result.get("msg")
    if message:
        out["message"] = _text(message, MAX_TEXT)
    toast = result.get("toast")
    if isinstance(toast, dict) and toast.get("text"):
        level = toast.get("level")
        if level in _LEVELS:
            out["toast"] = {"level": level, "text": _text(toast["text"], MAX_TEXT)}
    if result.get("refresh"):
        out["refresh"] = True
    return out


def clean_dataset(raw):
    if not isinstance(raw, dict):
        return {"items": [], "total": 0}
    rows = raw.get("items")
    if not isinstance(rows, (list, tuple)):
        rows = []
    items = []
    for row in list(rows)[:MAX_ROWS]:
        if not isinstance(row, dict):
            continue
        item = {}
        for key, value in row.items():
            name = _text(key, 64)
            if not name:
                continue
            if isinstance(value, str):
                item[name] = _text(value)
            elif isinstance(value, (int, float, bool)) or value is None:
                item[name] = value
        items.append(item)
    total = raw.get("total")
    return {"items": items, "total": total if isinstance(total, int) else len(items)}
