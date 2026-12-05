# -*- coding: utf-8 -*-
"""Configured storage backends.

A *driver* is a hook module (``up2local``, ``up2s3`` ...). A *backend* is a
configured instance of a driver, so one driver can serve many buckets or
directories. Each image lives on exactly one backend (single copy); the
backend row itself carries no per-image state.
"""

from __future__ import annotations

from peewee import (
    AutoField,
    BooleanField,
    CharField,
    ForeignKeyField,
    IntegerField,
)

from .base import BaseModel, JSONTextField, now
from .user import User

#: 系统级后端：管理员维护（站点默认存储）。
SCOPE_SYSTEM = "system"
#: 兼容早期数据：v2 早期把系统级写作 ``global``，迁移里已归一为 ``system``。
SCOPE_GLOBAL = "global"
#: 视为「系统后端」的 scope 取值（读路径同时接受旧值，部署期间不会读丢）。
SYSTEM_SCOPES = (SCOPE_SYSTEM, SCOPE_GLOBAL)

VISIBILITY_PUBLIC = "public"
VISIBILITY_PRIVATE = "private"

#: 对象写入状态（``Image.store_state`` 的取值）；``storing``/``deleting`` 是旧
#: 副本机制留下的历史值，迁移后不再产生，保留常量只为兼容存量数据判断。
STATE_STORING = "storing"
STATE_OK = "ok"
STATE_FAILED = "failed"
STATE_DELETING = "deleting"


class StorageBackend(BaseModel):
    id = AutoField()
    name = CharField(max_length=64, unique=True)
    #: Hook module name providing ``upimg_save`` / ``upimg_delete``.
    hook_name = CharField(max_length=64)
    #: Driver specific options; secret values are encrypted before storage.
    config = JSONTextField(null=True)
    scope = CharField(max_length=16, default=SCOPE_SYSTEM)
    owner = ForeignKeyField(
        User, backref="storage_backends", column_name="owner_id", null=True, constraints=[]
    )
    #: ``public``: the driver's URL is world-readable (bucket ACL + CDN), so public
    #: images link straight to it. ``private``: the bucket rejects anonymous reads,
    #: every access goes through ``/raw/<sha>`` and the driver hands out a
    #: temporary read address (``upimg_url``) for the relay.
    visibility = CharField(max_length=16, default=VISIBILITY_PUBLIC)
    #: Lower value means higher priority (used to order backends and to break
    #: ties when one user's tags point at several backends).
    priority = IntegerField(default=100)
    enabled = BooleanField(default=True)
    created_at = IntegerField(default=now)
    updated_at = IntegerField(default=now)

    class Meta:
        table_name = "storage_backends"
        indexes = ((("scope", "priority"), False),)
