# -*- coding: utf-8 -*-
"""Flask CLI commands (``flask sa ...``)."""

from __future__ import annotations

from datetime import datetime, timedelta

import click
from flask import current_app
from flask.cli import AppGroup, with_appcontext
from werkzeug.security import generate_password_hash

from .basis.db import db
from .models import Image, User
from .models.base import now
from .models.user import STATUS_NORMAL

sa_cli = AppGroup("sa", help="sapic administration commands")


@sa_cli.command("upgrade")
def upgrade_command():
    """Create or upgrade the database schema."""
    from .migrations import upgrade

    applied = upgrade()
    if applied:
        click.echo("applied migrations: %s" % ", ".join(map(str, applied)))
    else:
        click.echo("database is up to date")


@sa_cli.command("purge-expired")
@click.option("-n", "--limit", default=1000, show_default=True, help="max images per run")
def purge_expired_command(limit):
    """Delete images whose expiry has passed (files and metadata)."""
    from .libs.images import purge_expired

    if db.is_closed():
        db.connect()
    removed = purge_expired(limit)
    click.echo("purged expired images: %d" % removed)


@sa_cli.command("scheduler")
@click.option("--once", is_flag=True, help="run every job once and exit")
@with_appcontext
def scheduler_command(once):
    """Run expiry purge, moderation scan and demo rotation (foreground).

    The web workers start the same schedule themselves unless
    ``sapic_scheduler=0``; use this command when you prefer a dedicated
    process (systemd / a second container). Both sides take the same file lock,
    so only one of them leads.
    """
    from apscheduler.schedulers.blocking import BlockingScheduler

    from .libs.scheduler import (
        acquire_lock,
        job_specs,
        release_lock,
        run_demo_rotate,
        run_purge,
        run_review,
    )

    app = current_app._get_current_object()
    if db.is_closed():
        db.connect()

    if once:
        reviewed = run_review(app)
        removed = run_purge(app)
        rotated = run_demo_rotate(app, force=True)
        click.echo(
            "reviewed %(scanned)d image(s): %(passed)d passed, %(blocked)d blocked, "
            "%(failed)d to retry; purged %(removed)d expired; demo %(demo)s"
            % dict(reviewed, removed=removed, demo=rotated.get("reason", "skipped"))
        )
        return

    if not acquire_lock():
        raise click.ClickException(
            "another scheduler is running (data/scheduler.lock); "
            "set sapic_scheduler=0 on the web workers first"
        )
    scheduler = BlockingScheduler()
    specs = job_specs(app)
    for job_id, func, interval, delay in specs:
        scheduler.add_job(
            func,
            "interval",
            seconds=interval,
            args=[app],
            id=job_id,
            coalesce=True,
            max_instances=1,
            next_run_time=datetime.now() + timedelta(seconds=delay),
        )
    click.echo(
        "scheduler running: %s (ctrl-c to stop)"
        % ", ".join("%s every %ss" % (job_id, interval) for job_id, _f, interval, _d in specs)
    )
    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        pass
    finally:
        release_lock()


@sa_cli.command("review-pending")
@click.option("-n", "--limit", default=50, show_default=True, help="max images per run")
@with_appcontext
def review_pending_command(limit):
    """Judge unreviewed images with the enabled moderator hooks.

    Designed for cron: every run claims a small batch, so a slow moderation API
    never competes with uploads. A ``block`` verdict hides the image unless the
    ``review_auto_purge`` site setting is on, in which case the row and its
    replicas are removed immediately.
    """
    from .libs.review import moderator_names, review_pending

    if db.is_closed():
        db.connect()
    if not moderator_names():
        click.echo("no enabled moderator hook, nothing to review")
        return
    counts = review_pending(limit)
    click.echo(
        "reviewed %(scanned)d image(s): %(passed)d passed, %(blocked)d blocked, "
        "%(purged)d auto-purged, %(failed)d to retry" % counts
    )


@sa_cli.command("migrate-storage")
@click.option("--from", "source_ref", required=True, help="source backend name or id")
@click.option("--to", "target_ref", required=True, help="target backend name or id")
@click.option(
    "--copy-only",
    is_flag=True,
    help="copy objects to the target only; rows and source objects stay untouched",
)
@click.option(
    "--keep-source",
    is_flag=True,
    help="repoint rows but keep the old objects (reported as orphans)",
)
@click.option(
    "--switch-upload",
    is_flag=True,
    help="point subsequent uploads at the target backend as well",
)
@click.option("--dry-run", is_flag=True, help="count what would move, write nothing")
@click.option("-n", "--limit", default=0, show_default=True, help="max images (0 = all)")
@click.option("-b", "--batch", default=50, show_default=True, help="images per batch")
@with_appcontext
def migrate_storage_command(
    source_ref,
    target_ref,
    copy_only,
    keep_source,
    switch_upload,
    dry_run,
    limit,
    batch,
):
    """Move stored objects from one backend to another.

    Objects are read from the source, written to the target and only then is the
    row repointed, so an interrupted run keeps the last copy. The image sha never
    changes: ``/raw/<sha>`` and published links stay valid. Use ``--dry-run``
    first, and ``--copy-only`` to verify a target before switching.
    """
    from .basis.errors import ApiError
    from .libs.cache import invalidate_all_raw
    from .libs.settings import set_setting
    from .libs.storage import (
        migrate_storage,
        migratable_images,
        resolve_backend_ref,
    )

    if db.is_closed():
        db.connect()
    try:
        source = resolve_backend_ref(source_ref)
        target = resolve_backend_ref(target_ref)
        if source.id == target.id:
            raise click.ClickException("source and target must differ")
    except ApiError as exc:
        raise click.ClickException(str(exc))

    total = migratable_images(source).count()
    click.echo(
        "backend %s -> %s: %d image(s) on the source"
        % (source.name, target.name, total)
    )
    if not total:
        return
    if dry_run:
        for image in migratable_images(source).order_by(Image.id).limit(5):
            click.echo("  would move %s" % (image.object_key or image.sha)[:120])
        click.echo("dry run: nothing was moved")
        return

    def progress(snapshot):
        click.echo(
            "  %(scanned)d scanned, %(migrated)d moved, %(copied)d copied, "
            "%(skipped)d skipped, %(failed)d failed" % snapshot
        )

    try:
        report = migrate_storage(
            source,
            target,
            copy_only=copy_only,
            keep_source=keep_source,
            limit=limit,
            batch=batch,
            progress=progress,
        )
    except ApiError as exc:
        raise click.ClickException(str(exc))

    click.echo(
        "done: %(migrated)d moved, %(copied)d copied, %(skipped)d skipped, "
        "%(failed)d failed" % report
    )
    if copy_only:
        click.echo(
            "copy-only: rows still point at %s; rerun without --copy-only to switch"
            % source.name
        )
    for line in report["errors"][:20]:
        click.echo("  ! %s" % line)
    if report["orphans"]:
        click.echo(
            "%d source object(s) left in place, e.g. %s"
            % (len(report["orphans"]), report["orphans"][0][:120])
        )
    if switch_upload:
        set_setting("upload_backend_id", target.id)
        click.echo("subsequent uploads now go to: %s" % target.name)
    invalidate_all_raw()
    if report["failed"]:
        raise click.exceptions.Exit(1)


@sa_cli.command("create-admin")
@click.option("-u", "--username", required=True, help="admin username")
@click.option("-p", "--password", required=True, help="admin password")
@click.option("-e", "--email", default=None, help="admin email")
def create_admin_command(username, password, email):
    """Create an administrator account."""
    from .migrations import upgrade

    if db.is_closed():
        db.connect()
    upgrade()
    username = username.strip().lower()
    if User.get_or_none(User.username == username):
        raise click.ClickException("user already exists: %s" % username)
    User.create(
        username=username,
        email=email,
        password_hash=generate_password_hash(password),
        nickname=username,
        is_admin=True,
        status=STATUS_NORMAL,
        labels=[],
        created_at=now(),
        updated_at=now(),
    )
    click.echo("admin created: %s" % username)
