# -*- coding: utf-8 -*-
import io

from sapic.libs.settings import get_setting, set_setting
from sapic.libs.storage import migrate_storage, resolve_backend_ref
from sapic.models import Image, StorageBackend


def register_and_login(client):
    client.post(
        "/api/v2/auth/register",
        json={"username": "alice", "password": "secret123"},
    )
    response = client.post(
        "/api/v2/auth/login",
        json={"username": "alice", "password": "secret123"},
    )
    return response.get_json()["data"]["csrf"]


def upload(client, csrf, filename="photo.png"):
    return client.post(
        "/api/v2/upload",
        data={"file": (io.BytesIO(b"bytes"), filename)},
        content_type="multipart/form-data",
        headers={"X-CSRF-Token": csrf},
    )


def make_backend(name, root, priority):
    return StorageBackend.create(
        name=name,
        hook_name="up2local",
        config={"root": str(root)},
        scope="system",
        visibility="private",
        priority=priority,
        enabled=True,
    )


def prepare(app, client, tmp_path):
    """Two local backends with one uploaded image on the first."""
    csrf = register_and_login(client)
    with app.app_context():
        source = make_backend("source", tmp_path / "source", 10)
        target = make_backend("target", tmp_path / "target", 20)
        set_setting("upload_backend_id", source.id)
    assert upload(client, csrf).status_code == 201
    with app.app_context():
        image = Image.get(Image.backend_id == source.id)
        return image.id, image.object_key, source.id, target.id


def test_migrate_moves_object_and_row(app, client, tmp_path):
    image_id, key, source_id, target_id = prepare(app, client, tmp_path)
    with app.app_context():
        source = StorageBackend.get_by_id(source_id)
        target = StorageBackend.get_by_id(target_id)

        report = migrate_storage(source, target)

        assert report["scanned"] == 1
        assert report["migrated"] == 1
        assert report["failed"] == 0
        image = Image.get_by_id(image_id)
        assert image.backend_id == target_id
        assert image.object_key == key
        assert (tmp_path / "target" / key).is_file()
        assert not (tmp_path / "source" / key).exists()

        #: Re-running finds nothing left on the source, which is what makes the
        #: command safe to resume after an interruption.
        again = migrate_storage(source, target)
        assert again["scanned"] == 0


def test_copy_only_leaves_rows_and_source(app, client, tmp_path):
    image_id, key, source_id, target_id = prepare(app, client, tmp_path)
    with app.app_context():
        source = StorageBackend.get_by_id(source_id)
        target = StorageBackend.get_by_id(target_id)

        report = migrate_storage(source, target, copy_only=True)

        assert report["copied"] == 1
        assert report["migrated"] == 0
        assert Image.get_by_id(image_id).backend_id == source_id
        assert (tmp_path / "source" / key).is_file()
        assert (tmp_path / "target" / key).is_file()


def test_keep_source_reports_orphans(app, client, tmp_path):
    image_id, key, source_id, target_id = prepare(app, client, tmp_path)
    with app.app_context():
        source = StorageBackend.get_by_id(source_id)
        target = StorageBackend.get_by_id(target_id)

        report = migrate_storage(source, target, keep_source=True)

        assert report["migrated"] == 1
        assert report["orphans"] == [key]
        assert Image.get_by_id(image_id).backend_id == target_id
        assert (tmp_path / "source" / key).is_file()
        assert (tmp_path / "target" / key).is_file()


def test_missing_source_object_stays_on_the_source(app, client, tmp_path):
    image_id, key, source_id, target_id = prepare(app, client, tmp_path)
    (tmp_path / "source" / key).unlink()
    with app.app_context():
        source = StorageBackend.get_by_id(source_id)
        target = StorageBackend.get_by_id(target_id)

        report = migrate_storage(source, target)

        assert report["failed"] == 1
        assert report["migrated"] == 0
        assert "cannot read source object" in report["errors"][0]
        assert Image.get_by_id(image_id).backend_id == source_id


def test_resolve_backend_ref_accepts_name_and_id(app, client, tmp_path):
    _, _, source_id, _ = prepare(app, client, tmp_path)
    with app.app_context():
        assert resolve_backend_ref("source").id == source_id
        assert resolve_backend_ref(str(source_id)).id == source_id


def test_soft_deleted_rows_do_not_block_a_drained_backend(app, client, tmp_path):
    from sapic.libs.images import delete_image
    from sapic.libs.storage import backend_payload, update_backend

    image_id, _, source_id, _ = prepare(app, client, tmp_path)
    with app.app_context():
        delete_image(Image.get_by_id(image_id))
        source = StorageBackend.get_by_id(source_id)
        assert backend_payload(source)["images"] == 0
        update_backend(source, {"enabled": False})
        assert StorageBackend.get_by_id(source_id).enabled is False


def test_cli_reports_failures_with_exit_code(app, client, tmp_path):
    _, key, _, _ = prepare(app, client, tmp_path)
    (tmp_path / "source" / key).unlink()

    result = app.test_cli_runner().invoke(
        args=["sa", "migrate-storage", "--from", "source", "--to", "target"]
    )

    assert result.exit_code == 1
    assert "1 failed" in result.output
    assert "cannot read source object" in result.output


def test_cli_dry_run_then_switch(app, client, tmp_path):
    image_id, key, source_id, target_id = prepare(app, client, tmp_path)
    runner = app.test_cli_runner()

    dry = runner.invoke(
        args=["sa", "migrate-storage", "--from", "source", "--to", "target", "--dry-run"]
    )
    assert dry.exit_code == 0, dry.output
    assert "would move" in dry.output
    assert (tmp_path / "source" / key).is_file()

    moved = runner.invoke(
        args=[
            "sa",
            "migrate-storage",
            "--from",
            "source",
            "--to",
            "target",
            "--switch-upload",
        ]
    )
    assert moved.exit_code == 0, moved.output
    assert "done: 1 moved" in moved.output
    with app.app_context():
        assert Image.get_by_id(image_id).backend_id == target_id
        assert get_setting("upload_backend_id") == target_id
    assert (tmp_path / "target" / key).is_file()
    assert not (tmp_path / "source" / key).exists()
