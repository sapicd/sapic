# -*- coding: utf-8 -*-
"""Site settings persisted in the ``settings`` table."""

from __future__ import annotations

from ..models import Setting
from ..models.base import now

DEFAULTS = {
    #: 站点展示
    "site_name": "sapic",
    "site_keywords": "",
    "site_description": "",
    "site_logo": "",
    "site_background": "",
    "site_background_mobile": "",
    "site_background_opacity": 0.6,
    "site_icp": "",
    "site_footer": "SaintIC. All rights reserved.",
    "site_announcement": "",
    #: 登录页卡片标题下方的一行说明；留空即不显示（不是回落到内置文案，
    #: 管理员要能把这句话彻底关掉）。
    "login_notice": "登录后可上传与管理图片",
    #: 是否开放图片广场（只有主动发布的公开图片会出现在里面）。
    #: 默认关闭：个人自建图床用不到「被陌生人发现」这套逻辑，公开 UGC 还会带来
    #: 内容审核与投诉成本；面向社区/作品集的部署（含专业版）再在后台开启。
    "plaza_enabled": False,
    #: 上传
    #: 站点级只读开关：关掉只冻结「新增上传」，已有图片照常访问、编辑与删除。
    "upload_enabled": True,
    "allow_anonymous_upload": False,
    "upload_notice": "",
    #: SVG 默认不在白名单：它能在同源执行脚本，只有管理员明确加回才允许上传，
    #: 且 /raw 会强制以附件下载（见 views/public.py）。
    "upload_allowed_ext": (
        "jpg,jpeg,png,gif,webp,bmp,ico,heic,heif,avif,mp4,webm,mov"
    ),
    #: 单文件大小上限（MB），按媒体类型分开：视频通常比图片大。
    "upload_image_max_size": 10,
    "upload_video_max_size": 20,
    "upload_count_limit": 10,
    #: 上传对象的文件名模式，只影响新上传；已有副本的 object_key 不变。
    #: ``original`` 保留原始文件名 + 随机短串；``hash`` 用最终落盘字节的 sha256
    #: 前 32 位（相同内容得到同一文件名，但每条记录仍各存一份）；``timestamp``
    #: 用时间戳 + 随机串，不带原始文件名。
    "upload_filename_mode": "original",
    "allow_video": True,
    #: URL 上传的抓取代理，兜底用：直连抓不到（被墙 / 本地解析不了）才走它。
    #: 填一个 ``http(s)://[user:pass@]host:port``，留空表示只用直连；
    #: 存储后端的内部地址永远不走代理。
    "upload_fetch_proxy": "",
    #: 允许在直连失败后使用上述代理的用户标签；空列表表示只有管理员可用。
    #: 匿名上传永远直连；走代理时地址由代理解析，本站的地址校验看不到，
    #: 所以这里只授权管理员明确信任的标签。
    "upload_fetch_proxy_labels": [],
    #: 图片有效期（天）。``default`` 是客户端未指定时给新图设的寿命，
    #: ``max`` 是单图允许申请的上限；两者 0 都表示不启用该规则（默认永久）。
    #: 上限生效后「永久图片」被禁止，未指定时按上限处理。
    "image_expire_default_days": 0,
    "image_expire_max_days": 0,
    #: 兜底上传后端：管理员在「后台设置 → 存储」里单选的系统后端 id。
    #: 用户标签未命中 label_backend_map 时，新上传写到这里；后端被删/禁用/缺
    #: 配置时上传一律 503，不悄悄写到别处。``None`` 表示尚未配置。
    "upload_backend_id": None,
    #: 用户标签 → 系统存储后端 id：命中标签的账号，新上传只写指定后端。
    #: 多标签命中不同后端、或目标后端不可用时一律拒绝上传，不悄悄回落默认后端。
    #: 空字典表示关闭分流；只影响新上传，已有图片与链接不变。
    "label_backend_map": {},
    #: 用户标签 → 上传封顶：命中标签的账号，累计已传字节/张数受这里的上限约束。
    #: ``bytes`` / ``count`` 任一达到即拒绝新上传，null 表示该维度不限；账号命中
    #: 多个标签时取最严（最小）上限。空字典表示关闭按标签封顶。
    "label_upload_quota_map": {},
    #: 图片访问模式。``direct``（默认）：公开图直接给存储直链；``raw-proxy``：完全代理，
    #: 对外统一给 ``/raw/<sha>``，由 sapic 转发全部字节；``raw-jump``：对外仍是
    #: ``/raw/<sha>``，公开图 302 到存储直链、私有图代理。默认直链不经 sapic，
    #: 防盗链 / IP 访问控制 / 限速得在 CDN/nginx 上另配；要覆盖每次读取请切 ``raw-proxy``。
    "link_mode": "direct",
    #: ``/raw`` 单客户端限速（次 / 分钟，0 关闭）：图片请求量大，单独一档，
    #: 与 ``api_rate_limit`` 互不影响。
    "raw_rate_limit": 100,
    #: 没有 ``Referer`` 的 ``/raw`` 请求是否放行（直开图片、聊天工具预览都不带
    #: Referer）。站点级开关：用户只维护自己的放行域名，规则强度由管理员定。
    "hotlink_allow_empty": True,
    #: 安全
    #: 全站 IP 访问控制：``off`` / ``allow``（仅列表内） / ``deny``（排除列表）。
    #: 作用于所有页面、API 与 ``/raw`` 图片请求，一套规则覆盖全站。
    "ip_access_mode": "off",
    #: IP / CIDR 列表，逗号或换行分隔；列表为空时规则不生效。
    "ip_access_list": "",
    #: 是否启用 User-Agent 过滤（拦截爬虫/蜘蛛/扫描器）。
    "ua_control_enabled": True,
    #: 没有 User-Agent 的请求是否放行（很多爬虫不带 UA）。
    "ua_allow_empty": True,
    #: User-Agent 屏蔽关键词，逗号分隔，不区分大小写（如 bot,spider,crawler,scanner）。
    "ua_block_keywords": "bot,spider,crawler,scanner,semrush,ahrefs,bytespider,petalbot,dotbot,blexbot,mj12bot",
    #: 系统
    "allow_register": True,
    "register_review": False,
    #: 审核钩子判 block 后直接物理删除；默认关闭，先隐藏让管理员复核，避免误判不可逆。
    "review_auto_purge": False,
    #: 关闭后只允许 OIDC 等外部身份登录，本地注册与密码登录一并停用。
    "password_login": True,
    #: 全局 API 限速（次 / 分钟 / 客户端，0 表示关闭）；已登录按用户、
    #: 匿名按 IP 计数。计数器在进程内，多 worker 各自计数（见 libs/ratelimit.py）。
    "api_rate_limit": 120,
    "forbidden_username": "admin,root,sys,anonymous",
    #: 默认相册是上传的兜底归属，默认公开才能拿到可外链地址。
    "default_album_visibility": "public",
    #: 演示账号轮换：定时把指定本地账号的密码重置回这里配置的值，防止访客把
    #: demo 账号的密码改掉。默认关闭；用户名或密码为空时不执行，账号不存在或
    #: 是管理员时跳过（避免把后台锁死）。只改密码与会话，不创建账号。
    "demo_rotate_enabled": False,
    "demo_rotate_username": "",
    "demo_rotate_password": "",
    #: 改密与清图是两个独立任务：默认每天改密、每月清图，互不牵连。
    #: 两者都按分钟 tick、到点才执行，后台改间隔不用重启调度器。
    "demo_rotate_interval": 86400,
    #: 清图默认关闭；打开后每次清理一批（最多 100 张），下次继续。
    "demo_purge_enabled": False,
    "demo_purge_interval": 2592000,
    "smtp": {},
    #: 钩子：启用状态（{name: bool}）、配置（{name: {key: value}}）与第三方
    #: 钩子模块名（[module]），由 /api/v2/hooks 系列接口写入，不走键白名单。
    "hooks_state": {},
    "hooks_config": {},
    "hooks_imported": [],
}

#: Accepted values of ``upload_filename_mode``; shared with the settings API.
UPLOAD_FILENAME_MODES = ("original", "hash", "timestamp")

#: Image access modes; shared with the settings API and the delivery layer.
#: ``raw-proxy`` proxies every byte, ``raw-jump`` redirects public images and
#: proxies private ones, ``direct`` publishes storage links for public images.
LINK_MODE_RAW_PROXY = "raw-proxy"
LINK_MODE_RAW_JUMP = "raw-jump"
LINK_MODE_DIRECT = "direct"
LINK_MODES = (LINK_MODE_RAW_PROXY, LINK_MODE_RAW_JUMP, LINK_MODE_DIRECT)


def get_setting(key: str, default=None):
    """Read a setting, falling back to built-in defaults."""
    row = Setting.get_or_none(Setting.key == key)
    if row is None:
        return DEFAULTS.get(key, default)
    return row.value


def set_setting(key: str, value):
    """Create or update a setting."""
    row = Setting.get_or_none(Setting.key == key)
    if row is None:
        return Setting.create(key=key, value=value, updated_at=now())
    row.value = value
    row.updated_at = now()
    row.save(only=[Setting.value, Setting.updated_at])
    return row


def link_mode() -> str:
    """Normalised image access mode; unknown values fall back to ``direct``.

    The two-state era stored ``raw`` (full proxying). Keep those existing sites
    on ``raw-proxy`` after upgrading instead of silently switching their
    published links to direct storage addresses.
    """
    value = str(get_setting("link_mode") or LINK_MODE_DIRECT).strip().lower()
    if value == "raw":
        return LINK_MODE_RAW_PROXY
    return value if value in LINK_MODES else LINK_MODE_DIRECT
