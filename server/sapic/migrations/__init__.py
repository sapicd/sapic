# -*- coding: utf-8 -*-
"""Minimal versioned migration runner.

``playhouse.migrate`` is used for future ALTERs. DDL is transactional on
PostgreSQL but not on MySQL, so every migration must be idempotent and safe
to re-run after a partial failure.

Migrations are applied automatically when the application boots (see
:func:`auto_upgrade`); ``flask sa upgrade`` stays available for operators.
"""

from __future__ import annotations

import logging
from time import sleep

from peewee import (
    BigIntegerField,
    BooleanField,
    CharField,
    IntegrityError,
    IntegerField,
    OperationalError,
)
from playhouse.migrate import SchemaMigrator, migrate

from ..basis.db import db
from ..models import (
    ALL_MODELS,
    Album,
    DailyStat,
    Image,
    Setting,
    StorageBackend,
    User,
    UserSession,
)
from ..models.base import BaseModel, JSONTextField, now
from ..models.storage import SCOPE_SYSTEM, VISIBILITY_PUBLIC

#: Substrings identifying transient lock errors raised by concurrent workers.
_LOCK_ERRORS = ("locked", "busy", "deadlock")

logger = logging.getLogger(__name__)


class SchemaVersion(BaseModel):
    version = IntegerField(primary_key=True)
    name = CharField(max_length=64)
    applied_at = IntegerField(default=now)

    class Meta:
        table_name = "schema_version"


def _v001_initial() -> None:
    db.create_tables(ALL_MODELS, safe=True)


#: Pinned snapshots: migrations must not follow later constant changes.
_DEFAULT_ALBUM_NAME = "默认相册"
_SYSTEM_ALBUM_NAME = "公共相册"
_ALBUM_VISIBILITY = "public"


def _v002_album_ownership() -> None:
    """Make every image belong to an album.

    ``albums.owner_id`` becomes nullable so the system album can collect
    anonymous uploads, ``is_default`` marks each user's fallback album, and
    images created before the rule are moved into the matching album.
    """
    columns = {column.name: column for column in db.get_columns("albums")}
    operations = []
    migrator = SchemaMigrator.from_database(db)
    owner_column = columns.get("owner_id")
    if owner_column is not None and not owner_column.null:
        operations.append(migrator.drop_not_null("albums", "owner_id"))
    if "is_default" not in columns:
        operations.append(
            migrator.add_column(
                "albums", "is_default", BooleanField(default=False)
            )
        )
    if operations:
        migrate(*operations)

    for user in User.select():
        album = Album.get_or_none((Album.owner == user) & Album.is_default)
        if album is None:
            album = Album.get_or_none(
                (Album.owner == user) & (Album.name == _DEFAULT_ALBUM_NAME)
            )
        if album is None:
            album = Album.create(
                owner=user,
                name=_DEFAULT_ALBUM_NAME,
                visibility=_ALBUM_VISIBILITY,
                description="未指定相册时上传到这里",
                is_default=True,
                created_at=now(),
                updated_at=now(),
            )
        elif not album.is_default:
            album.is_default = True
            album.save(only=[Album.is_default])
        Image.update(album=album).where(
            Image.album.is_null() & (Image.owner == user)
        ).execute()

    orphans = Image.select().where(
        Image.album.is_null() & Image.owner.is_null()
    )
    if orphans.exists():
        system = Album.get_or_none(Album.owner.is_null())
        if system is None:
            system = Album.create(
                owner=None,
                name=_SYSTEM_ALBUM_NAME,
                visibility=_ALBUM_VISIBILITY,
                description="匿名上传的公共相册",
                created_at=now(),
                updated_at=now(),
            )
        Image.update(album=system).where(
            Image.album.is_null() & Image.owner.is_null()
        ).execute()


def _v003_image_tags() -> None:
    """Add the free-form ``images.tags`` column (JSON array in TEXT)."""
    columns = {column.name for column in db.get_columns("images")}
    if "tags" in columns:
        return
    migrate(
        SchemaMigrator.from_database(db).add_column(
            "images", "tags", JSONTextField(null=True)
        )
    )


def _v004_image_visibility_without_shared() -> None:
    """Drop the meaningless ``shared`` value from single-image overrides.

    Sharing is granted per album (``album_shares``), so an image-level
    ``shared`` either equals ``public`` or collapses to "follow the album".
    Such rows fall back to the album visibility (``NULL``).
    """
    Image.update(visibility=None, updated_at=now()).where(
        Image.visibility == "shared"
    ).execute()


def _v005_plaza() -> None:
    """Add the plaza publishing flags.

    ``albums.plaza`` is the album-level switch, ``images.plaza`` the per-image
    override (``NULL`` follows the album). Publishing never widens the
    visibility rules, it only decides what the public plaza lists.
    """
    migrator = SchemaMigrator.from_database(db)
    album_columns = {column.name for column in db.get_columns("albums")}
    image_columns = {column.name for column in db.get_columns("images")}
    operations = []
    if "plaza" not in album_columns:
        operations.append(
            migrator.add_column("albums", "plaza", BooleanField(default=False))
        )
    if "plaza" not in image_columns:
        operations.append(
            migrator.add_column("images", "plaza", BooleanField(null=True))
        )
    if operations:
        migrate(*operations)


def _v006_image_source_url() -> None:
    """Add ``images.source_url`` for external links that are not downloaded.

    Imported links keep their bytes at the origin: the row only records the
    URL, and ``/raw/<sha>`` redirects (public) or relays (private) to it.
    """
    columns = {column.name for column in db.get_columns("images")}
    if "source_url" in columns:
        return
    migrate(
        SchemaMigrator.from_database(db).add_column(
            "images", "source_url", CharField(max_length=1024, null=True)
        )
    )


def _v007_storage_scope_system() -> None:
    """Rename the system backend scope from ``global`` to ``system``.

    ``scope`` is where "system default" and "user defined" part ways: system
    rows are the admin maintained defaults (optionally granted to users), user
    rows belong to their owner. The rename is data only and idempotent.
    """
    StorageBackend.update(scope=SCOPE_SYSTEM).where(
        StorageBackend.scope == "global"
    ).execute()


def _index_columns(index) -> tuple:
    """Index columns across Peewee versions (``IndexMetadata`` or a tuple)."""
    columns = getattr(index, "columns", None)
    if columns is None and isinstance(index, (tuple, list)):
        columns = index[1]
    return tuple(columns or ())


def _v008_image_expire_at() -> None:
    """Make the expiry sweep cheap: index ``images.expire_at``.

    Old databases may predate the column entirely (it only existed in the
    model), so the column is added first and both steps stay idempotent.
    Fresh databases already get the index from ``Meta.indexes``; the check is
    by column (not name) because the auto-generated names differ between
    ``create_tables`` and the migrator.
    """
    migrator = SchemaMigrator.from_database(db)
    columns = {column.name for column in db.get_columns("images")}
    if "expire_at" not in columns:
        migrate(migrator.add_column("images", "expire_at", IntegerField(null=True)))
    indexed = {_index_columns(index) for index in db.get_indexes("images")}
    if ("expire_at",) not in indexed:
        migrate(migrator.add_index("images", ("expire_at",), False))


def _v009_image_dimensions() -> None:
    """Record the intrinsic pixel size measured at upload time."""
    columns = {column.name for column in db.get_columns("images")}
    migrator = SchemaMigrator.from_database(db)
    operations = []
    for name in ("width", "height"):
        if name not in columns:
            operations.append(
                migrator.add_column("images", name, IntegerField(null=True))
            )
    if operations:
        migrate(*operations)


def _v010_user_status_reason() -> None:
    """Keep the rejection reason so the applicant can be told why.

    v1 stored it in the account hash; v2 needs a column before the review mail
    can quote it.
    """
    columns = {column.name for column in db.get_columns("users")}
    if "status_reason" in columns:
        return
    migrator = SchemaMigrator.from_database(db)
    migrate(migrator.add_column("users", "status_reason", CharField(null=True)))


def _v011_storage_visibility() -> None:
    """Make ``storage_backends.visibility`` meaningful.

    The column existed since v001 but nothing read it, so every row still holds
    the old default (``private``). Rows become ``public`` to keep the behaviour
    deployments already have — public images link straight to the driver URL —
    and new rows default to ``public`` as well. ``private`` is now an explicit
    per-backend choice.
    """
    columns = {column.name for column in db.get_columns("storage_backends")}
    if "visibility" not in columns:
        migrate(
            SchemaMigrator.from_database(db).add_column(
                "storage_backends",
                "visibility",
                CharField(max_length=16, default=VISIBILITY_PUBLIC),
            )
        )
    StorageBackend.update(visibility=VISIBILITY_PUBLIC).execute()


def _v012_api_token_album() -> None:
    """Let a PAT remember the album its uploads should land in.

    The column stays nullable: tokens issued before this feature (and tokens
    without a preference) keep using the owner's default album.
    """
    columns = {column.name for column in db.get_columns("api_tokens")}
    if "album_id" in columns:
        return
    migrate(
        SchemaMigrator.from_database(db).add_column(
            "api_tokens", "album_id", IntegerField(null=True)
        )
    )


def _v013_image_origin_url_retired() -> None:
    """Placeholder for a version number that was used and withdrawn.

    An earlier experiment added ``images.origin_url`` as version 13 and some
    databases already recorded it. The column was removed, but the number stays
    occupied: a no-op keeps fresh databases on the same version sequence and
    makes the ``schema_version`` count match ``MIGRATIONS``. Never reuse it.
    """


def _v015_image_review() -> None:
    """Add the moderation verdict written by ``moderator`` hooks.

    ``review_state`` stays NULL for images no scan has reached, and existing
    rows are deliberately **not** backfilled: an instance that enables a
    moderator later should scan the library it already has instead of treating
    everything as passed.

    Numbered 14 on purpose: 13 was briefly shipped (and recorded in
    ``schema_version``) by an earlier ``origin_url`` experiment, so reusing it
    would leave the columns missing on those databases. Migration numbers are
    never recycled.
    """
    columns = {column.name for column in db.get_columns("images")}
    migrator = SchemaMigrator.from_database(db)
    operations = []
    for name, field in (
        ("review_state", CharField(max_length=16, null=True)),
        ("reviewed_at", IntegerField(null=True)),
        ("review_note", CharField(max_length=255, null=True)),
    ):
        if name not in columns:
            operations.append(migrator.add_column("images", name, field))
    if operations:
        migrate(*operations)
    indexed = {_index_columns(index) for index in db.get_indexes("images")}
    if ("review_state",) not in indexed:
        migrate(migrator.add_index("images", ("review_state",), False))


def _v014_drop_external_base_url_setting() -> None:
    """Remove the retired admin setting ``external_base_url``.

    The public address now has a single source, ``sapic_external_base_url``
    (``EXTERNAL_BASE_URL``); the duplicate setting only fed the moderator
    payload, so an instance that had it configured must move the value to the
    environment variable. Deleting the row keeps it out of database dumps.
    """
    Setting.delete().where(Setting.key == "external_base_url").execute()


def _v016_user_oidc_profile() -> None:
    """Store what the provider said about a linked OIDC identity.

    Both columns are informational: the account page shows the upstream display
    name and when the link was made. Rows bound before this migration keep NULL
    and simply show less detail -- nothing depends on the values.
    """
    columns = {column.name for column in db.get_columns("users")}
    migrator = SchemaMigrator.from_database(db)
    operations = []
    for name, field in (
        ("oidc_display_name", CharField(max_length=64, null=True)),
        ("oidc_bound_at", IntegerField(null=True)),
    ):
        if name not in columns:
            operations.append(migrator.add_column("users", name, field))
    if operations:
        migrate(*operations)


def _v017_user_password_set() -> None:
    """Track whether the local password is one the user actually knows.

    OIDC accounts are created with a random hash, so asking for "the current
    password" (unbind, change password) leaves them stuck. Existing rows with an
    OIDC identity are backfilled as ``False``; the only way such an account could
    have a known password is the reset-by-email flow, and asking those users to
    set one more time is harmless.
    """
    columns = {column.name for column in db.get_columns("users")}
    if "password_set" not in columns:
        migrator = SchemaMigrator.from_database(db)
        migrate(
            migrator.add_column(
                "users", "password_set", BooleanField(default=True)
            )
        )
    db.execute_sql(
        "UPDATE users SET password_set = %s "
        "WHERE oidc_subject IS NOT NULL AND oidc_subject <> %s"
        % (db.param, db.param),
        (False, ""),
    )


def _v018_lowercase_usernames() -> None:
    """Normalise usernames created by the OIDC flow.

    Those rows kept the provider's casing. ``authenticate`` lower-cases the
    submitted name before the lookup, so on a case-sensitive database
    (PostgreSQL) the account was never found and password login failed. A
    collision gets a numeric suffix instead of violating the unique column.
    """
    with db.atomic():
        for user in list(User.select()):
            lowered = (user.username or "").lower()
            if lowered == user.username:
                continue
            candidate = lowered
            index = 1
            while User.get_or_none(
                (User.username == candidate) & (User.id != user.id)
            ):
                index += 1
                suffix = str(index)
                candidate = "%s%s" % (lowered[: 32 - len(suffix)], suffix)
            user.username = candidate
            user.save(only=[User.username])


def _v019_rename_passport_hook_to_oidc() -> None:
    """Move the built-in auth hook's saved state/config to its new name.

    A hook's name is its module filename, so renaming ``passport.py`` to
    ``oidc.py`` would orphan ``hooks_state.passport`` and
    ``hooks_config.passport``: the provider would come back disabled with no
    credentials. An existing ``oidc`` entry wins (an operator may already have
    configured the new hook), and the stale ``passport`` key is always removed.
    """
    for key in ("hooks_state", "hooks_config"):
        row = Setting.get_or_none(Setting.key == key)
        if row is None or not isinstance(row.value, dict) or "passport" not in row.value:
            continue
        saved = dict(row.value)
        old = saved.pop("passport")
        saved.setdefault("oidc", old)
        row.value = saved
        row.save(only=[Setting.value, Setting.updated_at])


class _LegacyMigrationJob(BaseModel):
    """Frozen snapshot of the dropped ``migration_jobs`` table (v020 creates it)."""

    source = IntegerField(null=True)
    target = IntegerField(null=True)
    delete_source = BooleanField(default=False)
    status = CharField(max_length=16, default="pending")
    copied = IntegerField(default=0)
    moved = IntegerField(default=0)
    deleted = IntegerField(default=0)
    skipped = IntegerField(default=0)
    failed = IntegerField(default=0)
    errors = JSONTextField(null=True)
    error = CharField(max_length=255, null=True)
    created_at = IntegerField(default=now)
    started_at = IntegerField(null=True)
    finished_at = IntegerField(null=True)

    class Meta:
        table_name = "migration_jobs"


def _v020_backend_migration_jobs() -> None:
    """Create the durable queue for background replica migrations."""
    db.create_tables([_LegacyMigrationJob], safe=True)


def _v021_demo_purge_split() -> None:
    """Drop the old per-rotation purge flag; image cleanup is now its own job."""
    Setting.delete().where(Setting.key == "demo_rotate_purge_images").execute()


def _v022_drop_foreign_keys() -> None:
    """Drop all DB-level foreign key constraints.

    Application code already maintains referential integrity in every delete
    path; the redundant DB constraints only duplicate that work and make DDL
    harder. The ORM models now declare ``constraints=[]`` so new tables are
    constraint-free; this migration removes the constraints already on disk.
    """
    try:
        rows = db.execute_sql(
            "SELECT tc.table_name, tc.constraint_name "
            "FROM information_schema.table_constraints tc "
            "WHERE tc.constraint_type = 'FOREIGN KEY' "
            "AND tc.table_schema = current_schema()"
        ).fetchall()
    except Exception:
        #: SQLite has no information_schema; no FK constraints to drop.
        return
    for table, constraint in rows:
        try:
            db.execute_sql(
                'ALTER TABLE "%s" DROP CONSTRAINT IF EXISTS "%s"' % (table, constraint)
            )
            logger.info("dropped FK: %s.%s", table, constraint)
        except Exception:
            pass


def _v024_daily_stats() -> None:
    """Create the per-day counters for the admin dashboard."""
    db.create_tables([DailyStat], safe=True)


def _v025_user_upload_quota() -> None:
    """Add per-user cumulative upload caps (bytes and count, ``NULL`` = no cap)."""
    columns = {column.name for column in db.get_columns("users")}
    migrator = SchemaMigrator.from_database(db)
    operations = []
    if "upload_quota_bytes" not in columns:
        operations.append(
            migrator.add_column("users", "upload_quota_bytes", BigIntegerField(null=True))
        )
    if "upload_quota_count" not in columns:
        operations.append(
            migrator.add_column("users", "upload_quota_count", IntegerField(null=True))
        )
    if operations:
        migrate(*operations)


def _v023_single_backend() -> None:
    """Collapse the per-image replica table into columns on ``images``.

    Every image now lives on exactly one backend, so object identity and the
    write state move onto the ``images`` row. Existing replicas are folded in by
    preferring the primary (then the first) replica, after which the replica and
    migration tables are dropped. Every step is idempotent: a re-run after a
    partial failure finds the columns present and the tables already gone.
    """
    columns = {column.name for column in db.get_columns("images")}
    migrator = SchemaMigrator.from_database(db)
    additions = []
    if "backend_id" not in columns:
        additions.append(
            migrator.add_column("images", "backend_id", IntegerField(null=True))
        )
    if "object_key" not in columns:
        additions.append(
            migrator.add_column(
                "images", "object_key", CharField(max_length=512, default="")
            )
        )
    if "object_url" not in columns:
        additions.append(
            migrator.add_column("images", "object_url", CharField(max_length=1024, null=True))
        )
    if "etag" not in columns:
        additions.append(migrator.add_column("images", "etag", CharField(max_length=64, null=True)))
    if "store_state" not in columns:
        additions.append(
            migrator.add_column(
                "images", "store_state", CharField(max_length=16, default="ok")
            )
        )
    if "store_error" not in columns:
        additions.append(
            migrator.add_column("images", "store_error", CharField(max_length=255, null=True))
        )
    if additions:
        migrate(*additions)

    #: 每个图片保留一个副本：优先 is_primary，其次按 id 最早；回填后旧的
    #: 多副本信息不再保留（单副本语义）。
    if "image_backends" in set(db.get_tables()):
        rows = db.execute_sql(
            "SELECT image_id, backend_id, object_key, url, etag, "
            "CASE WHEN is_primary THEN 0 ELSE 1 END AS rank, id "
            "FROM image_backends ORDER BY image_id, rank, id"
        ).fetchall()
        seen = set()
        for image_id, backend_id, object_key, url, etag, _rank, _id in rows:
            if image_id in seen:
                continue
            seen.add(image_id)
            p = db.param
            db.execute_sql(
                f"UPDATE images SET backend_id={p}, object_key={p}, object_url={p}, "
                f"etag={p}, store_state='ok' WHERE id={p}",
                (backend_id, object_key or "", url, etag, image_id),
            )

    for table in ("image_backends", "user_backends", "migration_jobs"):
        if table in set(db.get_tables()):
            try:
                db.execute_sql('DROP TABLE IF EXISTS "%s"' % table)
            except Exception:
                logger.warning("cannot drop table %s", table, exc_info=True)

    #: 旧的上传目标是 priority 最小的启用系统后端；单副本后这个值变成管理员
    #: 显式配置的 ``upload_backend_id``，升级时按原规则回填，避免老部署上传即 503。
    if Setting.get_or_none(Setting.key == "upload_backend_id") is None:
        first = (
            StorageBackend.select()
            .where(
                (StorageBackend.enabled == True)  # noqa: E712
                & StorageBackend.scope.in_((SCOPE_SYSTEM, "global"))
            )
            .order_by(StorageBackend.priority, StorageBackend.id)
            .first()
        )
        if first is None:
            first = StorageBackend.get_or_none(StorageBackend.name == "local")
        if first is not None:
            Setting.create(
                key="upload_backend_id", value=first.id, updated_at=now()
            )
    #: 多副本与用户后端开关已废弃。
    Setting.delete().where(
        Setting.key.in_(["storage_replica", "allow_user_backends", "user_backend_limit"])
    ).execute()


def _v026_user_sessions() -> None:
    """Create the session registry used by the account's device list."""
    db.create_tables([UserSession], safe=True)


#: 旧版默认上传白名单（无 HEIC/HEIF/AVIF）；只对这个精确值做升级，尊重自定义列表。
_OLD_UPLOAD_EXT = "jpg,jpeg,png,gif,webp,bmp,ico,mp4,webm,mov"
_NEW_UPLOAD_EXT = "jpg,jpeg,png,gif,webp,bmp,ico,heic,heif,avif,mp4,webm,mov"


def _v027_heif_upload_extensions() -> None:
    """Add HEIC/HEIF/AVIF to stored upload allowlists still on the old default."""
    row = Setting.get_or_none(Setting.key == "upload_allowed_ext")
    if row is None or str(row.value or "").strip() != _OLD_UPLOAD_EXT:
        return
    row.value = _NEW_UPLOAD_EXT
    row.updated_at = now()
    row.save(only=[Setting.value, Setting.updated_at])


MIGRATIONS = [
    (1, "initial", _v001_initial),
    (2, "album_ownership", _v002_album_ownership),
    (3, "image_tags", _v003_image_tags),
    (4, "image_visibility", _v004_image_visibility_without_shared),
    (5, "plaza", _v005_plaza),
    (6, "image_source_url", _v006_image_source_url),
    (7, "storage_scope_system", _v007_storage_scope_system),
    (8, "image_expire_at", _v008_image_expire_at),
    (9, "image_dimensions", _v009_image_dimensions),
    (10, "user_status_reason", _v010_user_status_reason),
    (11, "storage_visibility", _v011_storage_visibility),
    (12, "api_token_album", _v012_api_token_album),
    (13, "image_origin_url_retired", _v013_image_origin_url_retired),
    (14, "drop_external_base_url_setting", _v014_drop_external_base_url_setting),
    (15, "image_review", _v015_image_review),
    (16, "user_oidc_profile", _v016_user_oidc_profile),
    (17, "user_password_set", _v017_user_password_set),
    (18, "lowercase_usernames", _v018_lowercase_usernames),
    (19, "rename_passport_hook_to_oidc", _v019_rename_passport_hook_to_oidc),
    (20, "backend_migration_jobs", _v020_backend_migration_jobs),
    (21, "demo_purge_split", _v021_demo_purge_split),
    (22, "drop_foreign_keys", _v022_drop_foreign_keys),
    (23, "single_backend", _v023_single_backend),
    (24, "daily_stats", _v024_daily_stats),
    (25, "user_upload_quota", _v025_user_upload_quota),
    (26, "user_sessions", _v026_user_sessions),
    (27, "heif_upload_extensions", _v027_heif_upload_extensions),
]


def _ensure_connected() -> None:
    if db.is_closed():
        db.connect()


def upgrade(target: int | None = None) -> list[int]:
    """Apply pending migrations, returning the versions applied.

    A row counts as applied only when **both** its version and its name match:
    a number that was once reused by a different migration (which happens when
    an unreleased change is withdrawn and another one takes its place) must not
    swallow the migration that owns the number today. Every function is
    idempotent, so re-running a withdrawn placeholder is harmless.
    """
    _ensure_connected()
    db.create_tables([SchemaVersion], safe=True)
    applied = {row.version: row.name for row in SchemaVersion.select()}
    executed = []
    for version, name, func in MIGRATIONS:
        current = applied.get(version)
        if current == name:
            continue
        if target is not None and version > target:
            break
        func()
        if current is None:
            try:
                SchemaVersion.create(version=version, name=name, applied_at=now())
            except IntegrityError:
                #: Another worker recorded the same version first; nothing to do.
                continue
        else:
            #: 号被历史迁移占用过：执行后把名字改成当前定义，下次按同名跳过。
            SchemaVersion.update(name=name, applied_at=now()).where(
                SchemaVersion.version == version
            ).execute()
        executed.append(version)
    return executed


def _is_lock_error(exc: Exception) -> bool:
    message = str(exc).lower()
    return any(key in message for key in _LOCK_ERRORS)


def auto_upgrade(retries: int = 5, delay: float = 0.5) -> list[int]:
    """Bring the schema up to date at startup, tolerating concurrent boots.

    Several workers (gunicorn) may migrate at the same time, so transient lock
    errors are retried; migrations are idempotent, which makes this safe.
    """
    attempt = 0
    while True:
        attempt += 1
        try:
            applied = upgrade()
        except OperationalError as exc:
            if attempt >= retries or not _is_lock_error(exc):
                raise
            logger.warning(
                "database is busy, retrying migration (%d/%d)", attempt, retries
            )
            sleep(delay)
            continue
        break
    if applied:
        logger.info("applied migrations: %s", ", ".join(map(str, applied)))
    return applied


__all__ = ["MIGRATIONS", "SchemaVersion", "auto_upgrade", "upgrade"]
