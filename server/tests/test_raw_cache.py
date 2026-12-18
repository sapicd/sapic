# -*- coding: utf-8 -*-
import io
import os
import time
from email.message import Message
from pathlib import Path

from sapic.libs.images import delete_image
from sapic.libs.settings import set_setting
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


def point_to_remote(app, sha, url, private=True):
    with app.app_context():
        image = Image.get(Image.sha == sha)
        backend = StorageBackend.create(
            name="remote-%d" % image.id,
            hook_name="up2github",
            config={},
            scope="global",
            visibility="public",
            priority=1,
            enabled=True,
        )
        Image.update(
            backend_id=backend.id,
            object_key="photo.png",
            object_url=url,
            visibility="private" if private else image.visibility,
        ).where(Image.id == image.id).execute()


class FakeRemote:
    def __init__(self, payload):
        self._buffer = io.BytesIO(payload)
        self.status = 200
        self.headers = Message()
        self.headers["Content-Type"] = "image/png"
        self.headers["Content-Length"] = str(len(payload))
        self.closed = False

    def read(self, size=-1):
        return self._buffer.read(size)

    def close(self):
        self.closed = True


def install_remote(monkeypatch, payload=b"remote-bytes"):
    calls = []

    def fake_open(target, headers=None, allow_private=False):
        calls.append((target, dict(headers or {})))
        return FakeRemote(payload)

    monkeypatch.setattr("sapic.views.public.open_remote", fake_open)
    return calls


def cached_files(app):
    root = Path(app.config["RAW_CACHE_DIR"])
    return list(root.rglob("*.bin")) if root.is_dir() else []


def test_private_relay_is_cached_and_served_from_disk(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png")
    calls = install_remote(monkeypatch)

    #: 鉴权在缓存之前：匿名仍被拒绝，且不会读取或写入缓存。
    assert app.test_client().get("/raw/%s" % sha).status_code == 403
    assert calls == []

    first = client.get("/raw/%s" % sha)
    assert first.status_code == 200
    assert first.data == b"remote-bytes"
    assert len(calls) == 1
    files = cached_files(app)
    assert len(files) == 1
    assert files[0].read_bytes() == b"remote-bytes"

    second = client.get("/raw/%s" % sha)
    assert second.status_code == 200
    assert second.data == b"remote-bytes"
    assert len(calls) == 1
    assert "private" in second.headers["Cache-Control"]
    assert second.headers["Accept-Ranges"] == "bytes"
    assert "ETag" in second.headers
    assert "Last-Modified" in second.headers

    ranged = client.get("/raw/%s" % sha, headers={"Range": "bytes=0-4"})
    assert ranged.status_code == 206
    assert ranged.data == b"remot"
    assert "Content-Range" in ranged.headers
    assert len(calls) == 1


def test_range_request_on_miss_does_not_populate_cache(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png")
    calls = install_remote(monkeypatch)

    first = client.get("/raw/%s" % sha, headers={"Range": "bytes=0-4"})
    assert first.status_code == 200
    assert cached_files(app) == []
    assert len(calls) == 1

    second = client.get("/raw/%s" % sha)
    assert second.data == b"remote-bytes"
    assert len(calls) == 2
    assert len(cached_files(app)) == 1


def test_video_is_never_cached(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf, "clip.mp4").get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/clip.mp4")
    calls = install_remote(monkeypatch)

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert len(calls) == 2
    assert cached_files(app) == []


def test_public_image_outside_raw_proxy_is_not_cached(app, client, monkeypatch):
    with app.app_context():
        set_setting("link_mode", "raw-proxy")
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(
        app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png",
        private=False,
    )
    calls = install_remote(monkeypatch)

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert len(calls) == 2
    assert cached_files(app) == []


def test_cache_entry_expires_after_ttl(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png")
    calls = install_remote(monkeypatch)

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    files = cached_files(app)
    assert len(files) == 1
    old = time.time() - 8 * 24 * 3600
    os.utime(files[0], (old, old))

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert len(calls) == 2


def test_oversized_object_streams_but_is_not_cached(app, client, monkeypatch):
    app.config["RAW_CACHE_FILE_BYTES"] = 5
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png")
    calls = install_remote(monkeypatch)

    first = client.get("/raw/%s" % sha)
    assert first.status_code == 200
    assert first.data == b"remote-bytes"
    assert cached_files(app) == []
    assert len(calls) == 1

    second = client.get("/raw/%s" % sha)
    assert second.data == b"remote-bytes"
    assert len(calls) == 2


def test_total_cap_evicts_the_oldest_entry(app, client, monkeypatch):
    app.config["RAW_CACHE_BYTES"] = 15
    csrf = register_and_login(client)
    first_sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    second_sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, first_sha, "https://example.com/a.png")
    point_to_remote(app, second_sha, "https://example.com/b.png")
    calls = install_remote(monkeypatch)

    assert client.get("/raw/%s" % first_sha).data == b"remote-bytes"
    files = cached_files(app)
    assert len(files) == 1
    old = time.time() - 60
    os.utime(files[0], (old, old))

    assert client.get("/raw/%s" % second_sha).data == b"remote-bytes"
    assert len(cached_files(app)) == 1
    assert len(calls) == 2

    assert client.get("/raw/%s" % first_sha).data == b"remote-bytes"
    assert len(calls) == 3


def test_deleting_image_removes_its_cache(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    point_to_remote(app, sha, "https://raw.githubusercontent.com/u/r/main/photo.png")
    calls = install_remote(monkeypatch)
    monkeypatch.setattr("sapic.libs.images.delete_object", lambda image: None)

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert len(cached_files(app)) == 1
    assert len(calls) == 1

    with app.app_context():
        delete_image(Image.get(Image.sha == sha))
    assert cached_files(app) == []


def test_external_source_is_never_cached(app, client, monkeypatch):
    csrf = register_and_login(client)
    sha = upload(client, csrf).get_json()["data"]["image"]["sha"]
    with app.app_context():
        image = Image.get(Image.sha == sha)
        image.visibility = "private"
        image.source_url = "https://example.com/photo.png"
        image.save(only=[Image.visibility, Image.source_url])
    calls = install_remote(monkeypatch)

    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert client.get("/raw/%s" % sha).data == b"remote-bytes"
    assert len(calls) == 2
    assert cached_files(app) == []
