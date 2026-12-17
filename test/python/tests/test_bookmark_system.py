"""Whole-system checks: real server processes, backups, shutdown mid-fetch, size limits, refactors."""
import io
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image

from jav_pilot.config.runtime_config import load_runtime_config, save_runtime_config
from jav_pilot.config.settings import load_settings, save_settings
from jav_pilot.maintenance.backup import create_backup, restore_backup, verify_backup
from jav_pilot.watching import catalog, covers, store

ROOT = Path(__file__).resolve().parents[3]
LEGACY_TABLE = """CREATE TABLE bookmarks (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, code TEXT NOT NULL,
    source TEXT NOT NULL, cover TEXT NOT NULL, editions TEXT NOT NULL, created_at REAL NOT NULL)"""
JABLE = {"kind": "work", "source": "jable", "url": "https://fs1.app/videos/abc-123/", "title": "T", "code": "ABC-123"}


def picture(color="navy", size=(640, 400)):
    output = io.BytesIO()
    Image.new("RGB", size, color).save(output, format="PNG")
    return output.getvalue()


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    (tmp_path / "data").mkdir()
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


def legacy_database(data, rows=1):
    with sqlite3.connect(data / "bookmarks.sqlite3") as db:
        db.execute(LEGACY_TABLE)
        for index in range(rows):
            db.execute("INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?,?)", (
                f"{index:032x}", "detail", f"/works/code%3AOLD{index:03d}?code=OLD-{index:03d}", f"Old {index}",
                f"OLD-{index:03d}", "", "", "[]", 1.0 + index))


# --- Real server processes ---


def free_port():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


OFFLINE = """import socket
resolve = socket.getaddrinfo
def local_only(host, *args, **kwargs):
    if host not in (None, "", "localhost", "127.0.0.1", "0.0.0.0"):
        raise socket.gaierror("no network in tests")
    return resolve(host, *args, **kwargs)
socket.getaddrinfo = local_only
"""


class Server:
    def __init__(self, data, **env):
        self.port = free_port()
        # Nothing here may ever reach a real site.
        offline = Path(data).parent / "offline"
        offline.mkdir(exist_ok=True)
        (offline / "sitecustomize.py").write_text(OFFLINE)
        values = {**os.environ, "JAV_PILOT_DATA_DIR": str(data), "JAV_PILOT_AUTH_ENABLED": "0",
                  "JAV_PILOT_WEB_DOWNLOAD_ENABLED": "0", "JAV_PILOT_STATIC_DIR": str(ROOT / "frontend" / "dist"),
                  "PYTHONPATH": f"{offline}{os.pathsep}{ROOT}", **env}
        self.process = subprocess.Popen([sys.executable, "-m", "jav_pilot.cli", "serve", "--port", str(self.port)],
                                        env=values, cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            try:
                self.get("/healthz")
                return
            except OSError:
                time.sleep(0.2)
        self.process.kill()
        raise AssertionError("server did not start: " + self.process.communicate()[0])

    def request(self, path, body=None):
        request = urllib.request.Request(f"http://127.0.0.1:{self.port}{path}", method="POST" if body is not None else "GET",
                                         data=json.dumps(body).encode() if body is not None else None,
                                         headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                return response.status, response.read()
        except urllib.error.HTTPError as exc:
            return exc.code, exc.read()

    def get(self, path):
        return self.request(path)

    def json(self, path, body=None):
        status, raw = self.request(path, body)
        return status, json.loads(raw)

    def stop(self):
        started = time.monotonic()
        self.process.send_signal(signal.SIGTERM)
        code = self.process.wait(30)
        return code, time.monotonic() - started, self.process.stdout.read()


def test_real_server_upgrades_a_legacy_database_imports_and_stops_cleanly(data_dir):
    legacy_database(data_dir, rows=3)
    server = Server(data_dir)
    try:
        status, listing = server.json("/api/bookmarks")
        assert status == 200 and len(listing["items"]) == 3
        assert {item["cover_state"] for item in listing["items"]} <= {"pending", "failed", "waiting"}
        export = [{"url": "https://jable.tv/videos/abc-900/", "title": "ABC-900 One", "added_at": 1700000000},
                  {"url": "https://www.javbus.com/OLD-001", "title": "dup of legacy"},
                  {"url": "https://bank.example/x", "title": "never sent"}]
        status, preview = server.json("/api/bookmarks/import", {"dry_run": True, "items": export})
        assert status == 200 and preview["accepted"] == 1
        assert {group["reason"] for group in preview["skipped"]} == {"already_saved", "unsupported_host"}
        assert len(server.json("/api/bookmarks")[1]["items"]) == 3
        status, done = server.json("/api/bookmarks/import", {"dry_run": False, "items": export})
        assert status == 200 and done["accepted"] == 1 and len(done["ids"]) == 1
        assert server.json("/api/bookmarks/import", {"dry_run": False, "items": export})[1]["accepted"] == 0
        assert len(server.json("/api/bookmarks")[1]["items"]) == 4
        # Not a stored thumbnail yet: 404, never a 500 or a stack trace.
        assert server.get("/api/bookmarks/cover?id=" + done["ids"][0])[0] in {200, 404}
        assert server.get("/api/bookmarks/cover?id=zz")[0] == 400
        assert server.json("/api/bookmarks/cover-status?since=0")[0] == 200
        assert server.get("/favorites")[0] == 200
    finally:
        code, seconds, output = server.stop()
    assert code == 0 and seconds < 15, output
    assert "Traceback" not in output
    with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
        assert db.execute("SELECT MAX(version) FROM schema_migrations WHERE component='bookmarks'").fetchone() == (3,)


def test_maintenance_mode_serves_bookmarks_without_starting_the_worker(data_dir):
    legacy_database(data_dir)
    server = Server(data_dir, JAV_PILOT_HISTORY_MAINTENANCE_MODE="1")
    try:
        status, listing = server.json("/api/bookmarks")
        assert status == 200 and listing["items"][0]["title"] == "Old 0"
        time.sleep(1.5)
        # No worker: the queue is untouched, so the bookmark has no thumbnail record that was attempted.
        with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
            attempts = db.execute("SELECT COALESCE(MAX(attempts), 0) FROM bookmark_covers").fetchone()[0]
        assert attempts == 0
        status, body = server.json("/api/bookmarks/action", {"action": "retry_covers"})
        assert status == 200 and body == {"ok": True}
    finally:
        code, _seconds, output = server.stop()
    assert code == 0, output


def test_server_stops_promptly_even_while_the_worker_is_busy(data_dir):
    legacy_database(data_dir, rows=40)
    with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
        db.execute("UPDATE bookmarks SET cover='https://www.javbus.com/pics/cover/x.jpg'")
    server = Server(data_dir)
    time.sleep(1.0)
    code, seconds, output = server.stop()
    assert code == 0 and seconds < 15, output


# --- The worker while it is fetching ---


@pytest.fixture
def web(data_dir, monkeypatch):
    state = SimpleNamespace(settings=load_settings(), gate=threading.Event(), entered=threading.Event(), calls=0)

    def fetch_cover(source, url, *, settings):
        state.calls += 1
        state.entered.set()
        state.gate.wait(10)
        return SimpleNamespace(body=picture())

    monkeypatch.setattr(covers, "fetch_cover", fetch_cover)
    monkeypatch.setattr(covers, "load_settings", lambda: state.settings)
    monkeypatch.setattr(covers, "javbus_names", lambda *args: ["佐藤花子"])
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 0)
    return state


def test_stopping_while_a_fetch_is_running_waits_for_it_and_loses_nothing(web):
    store.save_bookmark({**JABLE, "cover": "https://assets.fs1.app/a.jpg"})
    store.save_bookmark({**JABLE, "url": "https://fs1.app/videos/abc-124/", "code": "ABC-124", "cover": "https://assets.fs1.app/b.jpg"})
    worker = covers.BookmarkCoverWorker()
    worker.start()
    assert web.entered.wait(10)
    # The fetch is stuck: a stop with a short timeout reports that it is not done.
    assert worker.stop(timeout=0.3) is False
    web.gate.set()
    assert worker.stop(timeout=10) is True
    states = sorted(item["cover_state"] for item in store.list_bookmarks())
    # The running one finished; the other was not started after the stop request.
    assert states.count("ready") == 1 and states.count("pending") == 1 and web.calls == 1
    # A new worker (after restart) finishes the rest.
    web.entered.clear()
    again = covers.BookmarkCoverWorker()
    again.start()
    again.wake()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and {i["cover_state"] for i in store.list_bookmarks()} != {"ready"}:
        time.sleep(0.05)
    assert {i["cover_state"] for i in store.list_bookmarks()} == {"ready"}
    assert again.stop(timeout=5)


def test_a_database_that_disappears_does_not_kill_the_worker(web, data_dir, monkeypatch):
    web.gate.set()
    worker = covers.BookmarkCoverWorker()
    monkeypatch.setattr(covers, "_STORAGE_RETRY_SECONDS", 0.1)
    monkeypatch.setattr(store, "next_cover", lambda *args: (_ for _ in ()).throw(sqlite3.OperationalError("disk I/O error")))
    worker.start()
    time.sleep(0.5)
    assert all(thread.is_alive() for thread in worker._threads)
    assert worker.stop(timeout=5)


# --- Backups ---


def make_app_root(root, data):
    (root / ".env").write_text("")
    save_settings(load_settings())
    save_runtime_config(load_runtime_config())
    for name in ("web_downloads.sqlite3", "media_metadata.sqlite3"):
        if not (data / name).exists():
            with sqlite3.connect(data / name) as db:
                db.execute("CREATE TABLE IF NOT EXISTS placeholder (x)")


def test_backup_create_verify_restore_keeps_bookmarks_and_thumbnails(data_dir, web, tmp_path):
    web.gate.set()
    store.save_bookmark({**JABLE, "cover": "https://assets.fs1.app/a.jpg"})
    covers.BookmarkCoverWorker().process(store.next_cover(time.time() + 1e9))
    before = store.list_bookmarks()[0]
    jpeg = store.cover_image(before["id"])
    assert before["cover_state"] == "ready" and jpeg
    store.save_bookmark({**JABLE, "url": "https://fs1.app/videos/abc-125/", "code": "ABC-125", "title": "Pending one"})
    root = tmp_path
    make_app_root(root, data_dir)
    try:
        backup = create_backup(root, tmp_path / "backups", revision="0" * 40)
    except Exception as exc:  # pragma: no cover - report the real reason
        pytest.fail(f"create_backup failed: {exc!r}")
    manifest = verify_backup(backup)
    assert "data/bookmarks.sqlite3" in {entry["path"] for entry in manifest["entries"]}
    # Damage the live database, then restore.
    (data_dir / "bookmarks.sqlite3").write_bytes(b"garbage")
    for suffix in ("-wal", "-shm"):
        (data_dir / f"bookmarks.sqlite3{suffix}").unlink(missing_ok=True)
    plan = restore_backup(backup, root, dry_run=True)
    assert plan
    restore_backup(backup, root, dry_run=False)
    store._PREPARED.clear()
    after = {item["id"]: item for item in store.list_bookmarks()}
    assert len(after) == 2
    assert after[before["id"]]["cover_state"] == "ready" and store.cover_image(before["id"]) == jpeg
    assert after[before["id"]]["cover_version"] == before["cover_version"]


def test_backup_restore_keeps_names_and_a_downgrade_that_added_rows_is_queued_again(data_dir, tmp_path):
    store.save_bookmark(JABLE)
    store.store_cast(store.next_cast(time.time() + 1e9), ["佐藤花子", "鈴木桃"])
    make_app_root(tmp_path, data_dir)
    backup = create_backup(tmp_path, tmp_path / "backups", revision="2" * 40)
    verify_backup(backup)
    (data_dir / "bookmarks.sqlite3").write_bytes(b"garbage")
    for suffix in ("-wal", "-shm"):
        (data_dir / f"bookmarks.sqlite3{suffix}").unlink(missing_ok=True)
    restore_backup(backup, tmp_path, dry_run=False)
    store._PREPARED.clear()
    assert [(item["cast_state"], item["actresses"]) for item in store.list_bookmarks()] == [("ready", ["佐藤花子", "鈴木桃"])]
    # An older release saves by position and knows nothing of names; the newer one then queues them.
    with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
        db.execute("INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?,?)", (
            "f" * 32, "detail", "/works/code%3AOLD009?code=OLD-009", "Saved by the old release", "OLD-009", "", "", "[]", 5.0))
    store.synchronize_lookups()
    added = {item["code"]: item for item in store.list_bookmarks()}["OLD-009"]
    assert (added["cast_state"], added["actresses"]) == ("pending", [])
    assert store.lookup_changes(0)["items"] and all("actresses" in item for item in store.lookup_changes(0)["items"])


def test_backup_of_a_legacy_bookmark_database_restores_and_upgrades(data_dir, tmp_path):
    legacy_database(data_dir, rows=2)
    make_app_root(tmp_path, data_dir)
    backup = create_backup(tmp_path, tmp_path / "backups", revision="1" * 40)
    verify_backup(backup)
    (data_dir / "bookmarks.sqlite3").unlink()
    restore_backup(backup, tmp_path, dry_run=False)
    store._PREPARED.clear()
    assert [item["title"] for item in store.list_bookmarks()] == ["Old 1", "Old 0"]


# --- Size ---


def test_five_thousand_bookmarks_list_and_import_quickly(data_dir):
    items = [{"url": f"https://jable.tv/videos/abc-{number}/", "title": f"ABC-{number} Title"} for number in range(1, 5001)]
    started = time.monotonic()
    result = store.import_bookmarks(items, dry_run=False)
    assert result["accepted"] == 5000 and len(result["items"]) == 200 and len(result["ids"]) == 5000
    assert time.monotonic() - started < 15
    started = time.monotonic()
    listing = store.bookmark_list()
    assert len(listing["items"]) == 5000 and time.monotonic() - started < 2
    assert len(json.dumps(listing)) < 4_000_000
    again = store.import_bookmarks(items + [{"url": "https://jable.tv/videos/abc-6000/", "title": ""}], dry_run=False)
    assert again["accepted"] == 0
    assert {group["reason"]: group["count"] for group in again["skipped"]} == {"already_saved": 5000, "limit_reached": 1}
    # The queue of thumbnails holds one record per bookmark and is processed one at a time.
    store.synchronize_lookups()
    with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
        assert db.execute("SELECT COUNT(*) FROM bookmark_covers").fetchone() == (5000,)
        assert db.execute("SELECT COUNT(*) FROM bookmark_casts").fetchone() == (5000,)


def test_twenty_thousand_links_fit_the_request_limit_of_the_route(data_dir):
    items = [{"url": f"https://jable.tv/videos/abc-{number}/", "title": f"ABC-{number} " + "t" * 60, "added_at": 1700000000}
             for number in range(20_000)]
    assert len(json.dumps({"dry_run": True, "items": items}).encode()) < 8 * 1024 * 1024
    assert store.import_bookmarks(items, dry_run=True)["accepted"] == 5000
    with pytest.raises(ValueError):
        store.import_bookmarks(items + [items[0]], dry_run=True)


def test_oversized_import_body_is_refused_by_a_real_server(data_dir):
    server = Server(data_dir)
    try:
        filler = "x" * (9 * 1024 * 1024)
        try:
            status, _ = server.request("/api/bookmarks/import", {"dry_run": True, "items": [{"url": filler}]})
            assert status in {400, 413}
        except OSError:
            pass  # the server closed the connection before the body was sent in full
        assert server.get("/healthz")[0] == 200
    finally:
        assert server.stop()[0] == 0


# --- Refactors ---


PAGE = """<html><head><meta property="og:title" content="ABC-123 A Title"></head><body>
<div class="video-info"><h4>ABC-123 A Title</h4><div class="tags">Uncensored</div><div class="desc">Some text</div></div>
<video poster="https://assets.fs1.app/p.jpg"></video>
<div class="video-img-box"><div class="img-box"><a href="/videos/abc-200/"><img data-src="/c/200.jpg"></a>
<div class="detail"><h6 class="title"><a href="/videos/abc-200/">ABC-200 Other</a></h6></div></div></div>
</body></html>"""


def head_catalog(tmp_path):
    """The HEAD version of catalog.py, loaded next to the real package as a sibling module."""
    source = subprocess.run(["git", "show", "HEAD:jav_pilot/watching/catalog.py"], cwd=ROOT, check=True,
                            capture_output=True, text=True).stdout
    path = ROOT / "jav_pilot" / "watching" / "_head_catalog_for_test.py"
    path.write_text(source)
    try:
        import importlib
        return importlib.import_module("jav_pilot.watching._head_catalog_for_test")
    finally:
        path.unlink()


@pytest.mark.parametrize("source", ["jable", "missav", "av123"])
def test_describe_matches_the_version_before_the_refactor(source, tmp_path, monkeypatch, data_dir):
    old = head_catalog(tmp_path)
    site = next(item for item in load_settings()["sites"] if item["id"] == source)
    path = {"jable": "/videos/abc-123/", "missav": "/cn/abc-123", "av123": "/cn/v/abc-123"}[source]
    url = site["base_url"].rstrip("/") + path
    for module in (old, catalog):
        monkeypatch.setattr(module, "_bounded_page", lambda *args, **kwargs: PAGE)
        monkeypatch.setattr(module, "_safe_origin", lambda origin, **kwargs: origin)  # no DNS in tests
    results = []
    for module in (old, catalog):
        try:
            results.append(module.describe(source, url))
        except Exception as exc:  # the same failure must happen on both sides
            results.append(type(exc).__name__)
    if isinstance(results[0], dict) and results[0].get("cover", "").startswith("https://fourhoi.com/"):
        # MissAV covers moved to the host its pages name now; nothing else may differ.
        results[0]["cover"] = "https://d.surrit.com/" + results[0]["cover"].removeprefix("https://fourhoi.com/")
    assert results[0] == results[1]
    assert isinstance(results[0], dict), results[0]
    if isinstance(results[0], dict):
        assert results[0]["code"] == "ABC-123"
        assert catalog.page_metadata(source, url) == {
                **{key: results[1][key] for key in ("title", "code", "editions", "cover")}, "actresses": []}


def test_cover_proxy_route_and_bookmark_ids_are_unchanged(data_dir):
    import hashlib
    server = Server(data_dir)
    try:
        assert server.get("/api/covers?source=nope&url=https%3A%2F%2Fexample.com%2Fa.jpg")[0] == 400
        assert server.get("/api/covers")[0] == 400
        assert server.get("/api/covers?source=javbus&url=http%3A%2F%2Fexample.com%2Fa.jpg")[0] in {400, 502}
        # Allowed address, but there is no network: a clean gateway error, not a crash.
        status, _ = server.get("/api/covers?source=javbus&url=https%3A%2F%2Fwww.javbus.com%2Fpics%2Fcover%2Fa.jpg")
        assert status in {502, 503, 504}
        # Playback and work bookmarks keep the identifiers earlier versions gave them.
        url = "https://fs1.app/videos/abc-123/"
        for kind in ("work", "playback"):
            status, saved = server.json("/api/bookmarks/action", {"action": "save", "kind": kind, "source": "jable", "url": url,
                                                                  "title": "T", "code": "ABC-123", "cover": "", "editions": []})
            assert status == 200 and saved["id"] == hashlib.sha256(f"{kind}:jable:{url}".encode()).hexdigest()[:32]
        assert len(server.json("/api/bookmarks")[1]["items"]) == 2
        # Importing a work that is already saved as a playback link does not add a second one.
        status, result = server.json("/api/bookmarks/import", {"dry_run": False, "items": [
            {"url": "https://jable.tv/videos/ABC-123", "title": ""}]})
        assert status == 200 and result["accepted"] == 0
        status, _ = server.json("/api/bookmarks/action", {"action": "remove", "id": saved["id"]})
        assert status == 200 and len(server.json("/api/bookmarks")[1]["items"]) == 1
    finally:
        assert server.stop()[0] == 0
