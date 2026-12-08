# -*- coding: utf-8 -*-
"""Server-side records for cookie sessions.

Sessions stay cookie-authenticated, but each login gets a row so the settings
page can list active devices and revoke them individually.
"""

from __future__ import annotations

from peewee import AutoField, CharField, ForeignKeyField, IntegerField

from .base import BaseModel, now
from .user import User


class UserSession(BaseModel):
    id = AutoField()
    user = ForeignKeyField(User, backref="sessions", column_name="user_id", constraints=[])
    sid = CharField(max_length=64, unique=True, index=True)
    ip = CharField(max_length=64, default="")
    user_agent = CharField(max_length=255, default="")
    created_at = IntegerField(default=now)
    last_seen_at = IntegerField(default=now)

    class Meta:
        table_name = "user_sessions"
