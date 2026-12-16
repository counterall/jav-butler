"""Small independent bookmark database; playback credentials never enter it.

Thumbnails live in their own table of the same file: backups then always hold
a bookmark together with its image, and older versions, which insert into
``bookmarks`` by position, keep working after a downgrade.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import sqlite3
import threading
import time
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import urlsplit

from ..config.paths import default_database_path
from ..config.settings import load_settings
from ..core.migrations import SQLiteMigration, migrate_sqlite, require_columns
from .catalog import detail_url, sites
from .site_urls import Unrecognized, bookmark_key, recognize, supported_hosts

SCHEMA_COMPONENT = "bookmarks"
SCHEMA_VERSION = 2
MAX_BOOKMARKS = 5000
MAX_IMPORT_ITEMS = 20_000
_EXAMPLES_PER_GROUP = 20
_PREVIEW_ITEMS = 200
# Pending thumbnails due within this time are being worked on; later ones wait for a retry.
_ACTIVE_WINDOW_SECONDS = 60.0

_PREPARED: set[Path] = set()
_PREPARE_LOCK = threading.Lock()


def _create_bookmarks(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS bookmarks (
        id TEXT PRIMARY KEY, kind TEXT NOT NULL, url TEXT NOT NULL,
        title TEXT NOT NULL, code TEXT NOT NULL, source TEXT NOT NULL,
        cover TEXT NOT NULL, editions TEXT NOT NULL, created_at REAL NOT NULL
    )""")


def _create_covers(db: sqlite3.Connection) -> None:
    # No foreign key: older versions delete bookmarks without knowing this table.
    db.execute("""CREATE TABLE IF NOT EXISTS bookmark_covers (
        bookmark_id TEXT PRIMARY KEY, source TEXT NOT NULL,
        state TEXT NOT NULL CHECK (state IN ('pending', 'ready', 'failed')),
        attempts INTEGER NOT NULL DEFAULT 0, next_at REAL NOT NULL DEFAULT 0,
        updated_at REAL NOT NULL, jpeg BLOB
    )""")
    db.execute("CREATE INDEX IF NOT EXISTS bookmark_covers_due ON bookmark_covers(state, next_at)")


_MIGRATIONS = (
    SQLiteMigration(1, _create_bookmarks, lambda db: require_columns(
        db, "bookmarks", ("id", "kind", "url", "title", "code", "source", "cover", "editions", "created_at"))),
    SQLiteMigration(2, _create_covers, lambda db: require_columns(
        db, "bookmark_covers", ("bookmark_id", "source", "state", "attempts", "next_at", "updated_at", "jpeg"))),
)


def _prepare(path: Path) -> None:
    with _PREPARE_LOCK:
        if path in _PREPARED and path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(path, timeout=10)
        try:
            migrate_sqlite(db, component=SCHEMA_COMPONENT, current_version=SCHEMA_VERSION, migrations=_MIGRATIONS)
        finally:
            db.close()
        _PREPARED.add(path)


@contextmanager
def connection(*, write: bool = False):
    """``write`` takes the lock first, so timestamps read inside are in commit order."""
    path = default_database_path("bookmarks.sqlite3")
    _prepare(path)
    db = sqlite3.connect(path, timeout=10)
    try:
        with db:
            db.row_factory = sqlite3.Row
            if write:
                db.execute("BEGIN IMMEDIATE")
            yield db
    finally:
        db.close()


def _cover_fields(row: sqlite3.Row, now: float) -> dict:
    state = row["cover_state"] or "pending"
    if state == "pending" and (row["cover_next_at"] or 0) > now + _ACTIVE_WINDOW_SECONDS:
        state = "waiting"
    return {
        "cover_source": row["cover_source"] or "",
        "cover_state": state,
        # Changes with the image, so a browser never keeps showing an old one.
        "cover_version": int(row["cover_updated_at"] * 1000) if row["has_cover"] else 0,
    }


_REVISION = "SELECT COALESCE(MAX(updated_at), 0) FROM bookmark_covers"
_COVER_COLUMNS = """c.source AS cover_source, c.state AS cover_state, c.next_at AS cover_next_at,
    c.updated_at AS cover_updated_at, c.jpeg IS NOT NULL AS has_cover"""


def list_bookmarks() -> list[dict]:
    return bookmark_list()["items"]


def bookmark_list() -> dict:
    """Every bookmark, plus the revision from which ``cover_changes`` continues."""
    with connection() as db:
        revision = db.execute(_REVISION).fetchone()[0]
        rows = db.execute(f"""SELECT b.*, {_COVER_COLUMNS} FROM bookmarks b
            LEFT JOIN bookmark_covers c ON c.bookmark_id = b.id
            ORDER BY b.created_at DESC LIMIT {MAX_BOOKMARKS}""").fetchall()
    now = time.time()
    items = [{**{key: row[key] for key in ("id", "kind", "url", "title", "code", "source", "cover", "created_at")},
             "editions": json.loads(row["editions"]), **_cover_fields(row, now)} for row in rows]
    return {"items": items, "revision": revision}


def _bookmark_id(kind: str, source: str, url: str) -> str:
    return hashlib.sha256(f"{kind}:{source}:{url}".encode()).hexdigest()[:32]


def _queue_cover(db: sqlite3.Connection, bookmark_id: str, source: str, now: float) -> None:
    """Fetch a thumbnail (again); an existing image stays until a new one arrives."""
    db.execute("""INSERT INTO bookmark_covers (bookmark_id, source, state, updated_at) VALUES (?, ?, 'pending', ?)
        ON CONFLICT(bookmark_id) DO UPDATE SET source=excluded.source, state='pending',
        attempts=0, next_at=0, updated_at=excluded.updated_at""", (bookmark_id, source, now))


def save_bookmark(payload: dict) -> dict:
    kind = payload.get("kind")
    url = str(payload.get("url") or "")
    source = str(payload.get("source") or "")
    if len(url) > 4096 or any(c in url for c in "\r\n\0\\"):
        raise ValueError("收藏地址无效")
    if kind == "detail":
        parsed = urlsplit(url)
        if parsed.scheme or parsed.netloc or parsed.fragment or not re.fullmatch(r"/works/[^/]+", parsed.path):
            raise ValueError("资料收藏必须指向应用内作品详情页")
        source = ""
    elif kind in {"work", "playback"}:
        site = next((item for item in sites() if item["id"] == source), None)
        if site is None:
            raise ValueError("收藏站点无效")
        url = detail_url(source, site["base_url"].rstrip("/"), url)
    else:
        raise ValueError("请选择资料页、站点作品或播放链接")
    title = str(payload.get("title") or payload.get("code") or url).strip()[:500]
    code = str(payload.get("code") or "")[:64]
    cover = str(payload.get("cover") or "")[:2048]
    if urlsplit(cover).scheme != "https":
        cover = ""
    # The site that serves the image; a detail page has no source of its own.
    cover_source = str(payload.get("cover_source") or source)
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", cover_source):
        cover_source = ""
    editions = payload.get("editions", [])
    if not isinstance(editions, list) or len(editions) > 8 or any(not isinstance(x, str) or len(x) > 32 for x in editions):
        raise ValueError("收藏版本信息无效")
    bookmark_id = _bookmark_id(kind, source, url)
    with connection(write=True) as db:
        now = time.time()
        previous = db.execute("SELECT cover FROM bookmarks WHERE id=?", (bookmark_id,)).fetchone()
        if previous is None and db.execute("SELECT COUNT(*) FROM bookmarks").fetchone()[0] >= MAX_BOOKMARKS:
            raise ValueError("收藏已达 5000 条，请先整理收藏")
        if previous is not None and not cover:
            cover = previous["cover"]
        db.execute("""INSERT INTO bookmarks VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(id) DO UPDATE SET title=excluded.title, code=excluded.code,
            cover=excluded.cover, editions=excluded.editions""",
            (bookmark_id, kind, url, title, code, source, cover, json.dumps(editions), now))
        if previous is None or previous["cover"] != cover:
            _queue_cover(db, bookmark_id, cover_source, now)
    return {"id": bookmark_id}


def remove_bookmark(bookmark_id: object) -> None:
    remove_bookmarks([str(bookmark_id)])


def remove_bookmarks(ids: list[str]) -> None:
    with connection(write=True) as db:
        db.executemany("DELETE FROM bookmarks WHERE id=?", ((item,) for item in ids))
        db.executemany("DELETE FROM bookmark_covers WHERE bookmark_id=?", ((item,) for item in ids))


# --- Browser bookmark import ---


def import_rules() -> dict:
    """What the browser needs to drop foreign links before anything is sent."""
    return {
        "hosts": sorted(supported_hosts(load_settings())),
        "max_items": MAX_IMPORT_ITEMS,
    }


def _created_at(value: object, now: float) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or not 0 < value <= now:
        return now
    return float(value)


def _link_host(url: object) -> str:
    try:
        return (urlsplit(str(url or "")).hostname or "")[:253].lower()
    except ValueError:
        return ""


def import_bookmarks(items: object, *, dry_run: bool) -> dict:
    """Add browser bookmarks of supported works, reporting every skipped link.

    Existing bookmarks are never changed, so importing a file again is safe.
    """
    if not isinstance(items, list) or len(items) > MAX_IMPORT_ITEMS or any(not isinstance(item, dict) for item in items):
        raise ValueError("书签导入内容无效")
    hosts = supported_hosts(load_settings())
    skipped: OrderedDict[tuple[str, str], dict] = OrderedDict()
    accepted: list[dict] = []
    with connection(write=not dry_run) as db:
        now = time.time()
        existing = db.execute("SELECT id, kind, source, url, code FROM bookmarks").fetchall()
        saved = {bookmark_key(row["kind"], row["source"], row["url"], row["code"]) for row in existing}
        saved_ids = {row["id"] for row in existing}
        room = MAX_BOOKMARKS - len(existing)
        seen: set[tuple[str, str]] = set()
        for item in items:
            url, title = item.get("url"), item.get("title")
            try:
                work = recognize(url, title, hosts)
                key = bookmark_key(work.kind, work.source, work.url, work.code)
                if key in saved or _bookmark_id(work.kind, work.source, work.url) in saved_ids:
                    raise Unrecognized("already_saved")
                if key in seen:
                    raise Unrecognized("duplicate")
                seen.add(key)
                if len(accepted) >= room:
                    raise Unrecognized("limit_reached")
            except Unrecognized as exc:
                host = _link_host(url)
                group = skipped.setdefault((exc.reason, host), {"reason": exc.reason, "host": host, "count": 0, "examples": []})
                group["count"] += 1
                if len(group["examples"]) < _EXAMPLES_PER_GROUP:
                    group["examples"].append({"title": str(title or "")[:200], "url": str(url or "")[:500]})
                continue
            entry = {"id": _bookmark_id(work.kind, work.source, work.url), "kind": work.kind, "site": work.site_name,
                     "code": work.code, "title": work.title}
            accepted.append(entry)
            if not dry_run:
                db.execute("INSERT INTO bookmarks VALUES (?, ?, ?, ?, ?, ?, '', ?, ?)",
                           (entry["id"], work.kind, work.url, work.title, work.code, work.source,
                            json.dumps(work.editions), _created_at(item.get("added_at"), now)))
                _queue_cover(db, entry["id"], "", now)
    return {
        "accepted": len(accepted),
        "items": accepted[:_PREVIEW_ITEMS],
        "ids": [] if dry_run else [entry["id"] for entry in accepted],
        "skipped": sorted(skipped.values(), key=lambda group: -group["count"]),
    }


# --- Thumbnails ---


def synchronize_covers() -> None:
    """Queue bookmarks without a thumbnail record and drop records without a bookmark."""
    with connection(write=True) as db:
        now = time.time()
        db.execute("DELETE FROM bookmark_covers WHERE bookmark_id NOT IN (SELECT id FROM bookmarks)")
        db.execute("""INSERT INTO bookmark_covers (bookmark_id, source, state, updated_at)
            SELECT id, source, 'pending', ? FROM bookmarks
            WHERE id NOT IN (SELECT bookmark_id FROM bookmark_covers)""", (now,))


def next_cover(now: float) -> dict | None:
    """The most recently saved bookmark whose thumbnail is due."""
    with connection() as db:
        row = db.execute("""SELECT b.*, c.source AS cover_source, c.attempts,
            c.updated_at AS cover_updated_at FROM bookmark_covers c
            JOIN bookmarks b ON b.id = c.bookmark_id WHERE c.state = 'pending' AND c.next_at <= ?
            ORDER BY c.attempts, b.created_at DESC LIMIT 1""", (now,)).fetchone()
    return dict(row) if row else None


def next_cover_time() -> float | None:
    with connection() as db:
        return db.execute("SELECT MIN(next_at) FROM bookmark_covers WHERE state = 'pending'").fetchone()[0]


def _finish_cover(db: sqlite3.Connection, bookmark: dict, changes: str, *values: object) -> bool:
    """Record a result of ``next_cover``, unless a retry, save or removal came in between."""
    return db.execute(
        f"UPDATE bookmark_covers SET {changes}, updated_at=? WHERE bookmark_id=? AND state='pending' AND updated_at=?",
        (*values, time.time(), bookmark["id"], bookmark["cover_updated_at"]),
    ).rowcount == 1


def store_cover(bookmark: dict, jpeg: bytes, *, source: str, cover: str) -> None:
    with connection(write=True) as db:
        if _finish_cover(db, bookmark, "state='ready', jpeg=?, source=?, attempts=0, next_at=0", jpeg, source):
            db.execute("UPDATE bookmarks SET cover=? WHERE id=?", (cover[:2048], bookmark["id"]))


def defer_cover(bookmark: dict, *, next_at: float, attempts: int) -> None:
    with connection(write=True) as db:
        _finish_cover(db, bookmark, "next_at=?, attempts=?", next_at, attempts)


def fail_cover(bookmark: dict) -> None:
    with connection(write=True) as db:
        _finish_cover(db, bookmark, "state='failed'")


def retry_covers(ids: list[str] | None = None) -> None:
    """Fetch again now: the given bookmarks, or everything that has not succeeded."""
    reset = "UPDATE bookmark_covers SET state='pending', attempts=0, next_at=0, updated_at=?"
    with connection(write=True) as db:
        now = time.time()
        if ids is None:
            db.execute(f"{reset} WHERE state != 'ready'", (now,))
        else:
            db.executemany(f"{reset} WHERE bookmark_id=?", ((now, item) for item in ids))


def cover_image(bookmark_id: str) -> bytes | None:
    if not re.fullmatch(r"[0-9a-f]{32}", bookmark_id):
        raise ValueError("收藏封面地址无效")
    with connection() as db:
        row = db.execute("SELECT jpeg FROM bookmark_covers WHERE bookmark_id=?", (bookmark_id,)).fetchone()
    return row["jpeg"] if row else None


def cover_changes(since: float) -> dict:
    """Thumbnails changed after ``since``."""
    now = time.time()
    with connection() as db:
        revision = db.execute(_REVISION).fetchone()[0]
        rows = db.execute(f"""SELECT b.id, b.cover, {_COVER_COLUMNS} FROM bookmark_covers c
            JOIN bookmarks b ON b.id = c.bookmark_id WHERE c.updated_at > ?""", (since,)).fetchall()
    return {"revision": revision, "items": [{"id": row["id"], "cover": row["cover"], **_cover_fields(row, now)} for row in rows]}
