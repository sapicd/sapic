# -*- coding: utf-8 -*-
"""User and per-user settings."""

from __future__ import annotations

from peewee import (
    AutoField,
    BigIntegerField,
    BooleanField,
    CharField,
    ForeignKeyField,
    IntegerField,
)

from .base import BaseModel, JSONTextField, now

#: v1 status semantics are kept for a smooth migration.
STATUS_REJECTED = -2
STATUS_PENDING = -1
STATUS_DISABLED = 0
STATUS_NORMAL = 1


class User(BaseModel):
    id = AutoField()
    username = CharField(max_length=32, unique=True, index=True)
    email = CharField(max_length=128, null=True, unique=True)
    password_hash = CharField(max_length=255)
    nickname = CharField(max_length=64, default="")
    avatar = CharField(max_length=255, default="")
    #: Whether the local password was chosen by the user. OIDC-only accounts get
    #: a random hash nobody knows, so they are created with ``False`` and the
    #: UI offers "set a password" instead of asking for the current one.
    password_set = BooleanField(default=True)
    is_admin = BooleanField(default=False)
    status = IntegerField(default=STATUS_NORMAL)
    #: Why a registration was rejected; cleared when the account is accepted.
    status_reason = CharField(max_length=200, null=True)
    labels = JSONTextField(null=True)
    email_verified = BooleanField(default=False)
    #: Cumulative upload caps set by an admin; ``NULL`` means no cap. Counted
    #: against the account's live images (``status=enabled``, not expired), so
    #: deleting images or letting them expire frees the budget again.
    upload_quota_bytes = BigIntegerField(null=True)
    upload_quota_count = IntegerField(null=True)
    #: Incremented to revoke all existing cookie sessions for this user.
    session_version = IntegerField(default=0)
    #: Filled by the built-in OIDC hook (or any auth provider).
    oidc_issuer = CharField(max_length=255, null=True)
    oidc_subject = CharField(max_length=255, null=True)
    #: What the provider called this identity and when it was linked; shown on
    #: the settings page so the user can recognise the upstream account.
    oidc_display_name = CharField(max_length=64, null=True)
    oidc_bound_at = IntegerField(null=True)
    created_at = IntegerField(default=now)
    updated_at = IntegerField(default=now)

    class Meta:
        table_name = "users"
        indexes = ((("oidc_issuer", "oidc_subject"), True),)

    @property
    def label_list(self) -> list[str]:
        return list(self.labels or [])


class UserSetting(BaseModel):
    id = AutoField()
    user = ForeignKeyField(User, backref="settings", column_name="user_id", constraints=[])
    key = CharField(max_length=64)
    value = JSONTextField(null=True)
    updated_at = IntegerField(default=now)

    class Meta:
        table_name = "user_settings"
        indexes = ((("user", "key"), True),)
