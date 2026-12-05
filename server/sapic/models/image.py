# -*- coding: utf-8 -*-
"""Image metadata.

``sha`` is the public identifier (``/raw/<sha>``) and stays stable across
storage backends, so external links survive backend changes.
"""

from __future__ import annotations

from peewee import (
    AutoField,
    BigIntegerField,
    BooleanField,
    CharField,
    ForeignKeyField,
    IntegerField,
)

from .album import Album
from .base import BaseModel, JSONTextField, now
from .user import User

STATUS_ENABLED = "enabled"
STATUS_DELETED = "deleted"

#: Moderation verdict of a ``moderator`` hook. ``NULL`` means "not reviewed
#: yet"; ``running`` is the short claim window of one scan, so two workers
#: never judge the same row; ``block`` hides the image until an administrator
#: approves or purges it (the row itself is never deleted by a hook).
REVIEW_RUNNING = "running"
REVIEW_PASS = "pass"
REVIEW_BLOCK = "block"


class Image(BaseModel):
    id = AutoField()
    #: Format: ``sha1.<timestamp>.<sha1(filename)>``, same as v1.
    sha = CharField(max_length=64, unique=True)
    #: NULL for anonymous uploads.
    owner = ForeignKeyField(
        User, backref="images", column_name="owner_id", null=True, constraints=[]
    )
    album = ForeignKeyField(
        Album, backref="images", column_name="album_id", null=True, constraints=[]
    )
    filename = CharField(max_length=255)
    title = CharField(max_length=255, default="")
    size = BigIntegerField(default=0)
    mime = CharField(max_length=64, default="")
    is_video = BooleanField(default=False)
    #: Intrinsic pixel size; NULL for external links / unparsable payloads.
    width = IntegerField(null=True)
    height = IntegerField(null=True)
    status = CharField(max_length=16, default=STATUS_ENABLED)
    #: NULL means "inherit from album".
    visibility = CharField(max_length=16, null=True)
    #: NULL inherits the album's plaza flag; True/False overrides it.
    plaza = BooleanField(null=True)
    #: Free-form labels, stored as a JSON array; NULL means "no tags".
    tags = JSONTextField(null=True)
    #: 单副本：对象所在的后端。外链登记（``source_url``）没有对象，此处为 NULL。
    backend_id = IntegerField(null=True)
    #: 对象在后端里的 key；外链图片为空串。
    object_key = CharField(max_length=512, default="")
    #: 驱动保存时返回的直链，仅 ``direct`` 模式与公开桶使用。
    object_url = CharField(max_length=1024, null=True)
    etag = CharField(max_length=64, null=True)
    #: 对象写入结果：``ok`` 已落盘，``failed`` 只留错误信息（没有对象）。
    store_state = CharField(max_length=16, default="ok")
    store_error = CharField(max_length=255, null=True)
    #: External link registered without downloading; NULL for stored objects.
    source_url = CharField(max_length=1024, null=True)
    #: Moderation verdict (see ``REVIEW_*``); NULL until a scan runs.
    review_state = CharField(max_length=16, null=True)
    #: When the verdict was written (also set on the claim of a scan).
    reviewed_at = IntegerField(null=True)
    #: Short reason quoted from the moderator hook (or the admin's decision).
    review_note = CharField(max_length=255, null=True)
    created_at = IntegerField(default=now)
    updated_at = IntegerField(default=now)
    #: NULL means "never expires"; otherwise the unix ts when the image dies.
    expire_at = IntegerField(null=True)
    deleted_at = IntegerField(null=True)

    class Meta:
        table_name = "images"
        indexes = (
            (("owner", "created_at", "id"), False),
            (("album", "created_at", "id"), False),
            (("status",), False),
            (("expire_at",), False),
            #: The moderator scan filters on a NULL verdict; the index keeps it
            #: from walking the whole table on every run.
            (("review_state",), False),
        )


def not_expired(reference: int | None = None):
    """``expire_at`` NULL is permanent; otherwise it must still be ahead."""
    pivot = now() if reference is None else reference
    return Image.expire_at.is_null() | (Image.expire_at > pivot)


def live_condition():
    """Rows that exist and have not reached their expiry."""
    return (Image.status == STATUS_ENABLED) & not_expired()


def is_expired(image: Image, reference: int | None = None) -> bool:
    """Whether ``image`` is past its expiry at ``reference`` (default: now)."""
    if image.expire_at is None:
        return False
    return image.expire_at <= (now() if reference is None else reference)
