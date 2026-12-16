"""Browser bookmark import: link recognition, duplicates, limits and the schema upgrade."""
import json
import sqlite3
import time

import pytest

from jav_pilot.config.settings import load_settings
from jav_pilot.core.migrations import SchemaTooNewError
from jav_pilot.watching import store
from jav_pilot.watching.site_urls import Unrecognized, bookmark_key, recognize, supported_hosts

LEGACY_TABLE = """CREATE TABLE bookmarks (
    id TEXT PRIMARY KEY, kind TEXT NOT NULL, url TEXT NOT NULL, title TEXT NOT NULL, code TEXT NOT NULL,
    source TEXT NOT NULL, cover TEXT NOT NULL, editions TEXT NOT NULL, created_at REAL NOT NULL)"""


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    return tmp_path


def settings(**changes):
    result = load_settings()
    for site in result["sites"]:
        site.update(changes.get(site["id"], {}))
    return result


def link(url, title="", added_at=None):
    return {"url": url, "title": title, "added_at": added_at}


@pytest.mark.parametrize(("url", "title", "kind", "target", "code"), [
    ("https://jable.tv/videos/abc-123/", "", "work", "https://fs1.app/videos/abc-123/", "ABC-123"),
    ("https://www.fs1.app/videos/ABC-123?lang=en#t", "", "work", "https://fs1.app/videos/abc-123/", "ABC-123"),
    ("https://missav.ai/abc-123", "", "work", "https://missav.ai/cn/abc-123", "ABC-123"),
    ("https://missav.ws/dm12/en/abc-123-uncensored-leak", "", "work", "https://missav.ai/cn/abc-123-uncensored-leak", "ABC-123"),
    ("http://missav.live/ja/fc2-ppv-1234567", "", "work", "https://missav.ai/cn/fc2-ppv-1234567", "FC2-PPV-1234567"),
    ("https://123av.com/en/v/abc-123", "", "work", "https://123av.com/cn/v/abc-123", "ABC-123"),
    ("https://123av.com/en/dm3/v/abc-123", "", "work", "https://123av.com/cn/v/abc-123", "ABC-123"),
    ("https://www.javbus.com/ABC-123", "", "detail", "/works/code%3AABC-123?code=ABC-123", "ABC-123"),
    ("https://javbus.com/en/ABC-123_2015-01-31", "", "detail", "/works/code%3AABC-123?code=ABC-123", "ABC-123"),
    ("https://javdb.com/v/aB1c2", "ABC-123 Title | JavDB", "detail", "/works/code%3AABC-123?code=ABC-123", "ABC-123"),
    ("https://adult.contents.fc2.com/article/1234567/", "x", "detail",
     "/works/code%3AFC2-PPV-1234567?code=FC2-PPV-1234567", "FC2-PPV-1234567"),
])
def test_recognizes_supported_links(url, title, kind, target, code):
    work = recognize(url, title, supported_hosts(load_settings()))
    assert (work.kind, work.url, work.code) == (kind, target, code)


@pytest.mark.parametrize(("url", "title", "reason"), [
    ("https://example.com/videos/abc-123/", "", "unsupported_host"),
    ("https://missav.ws.example.com/en/abc-123", "", "unsupported_host"),
    ("https://notmissav.ws/en/abc-123", "", "unsupported_host"),
    ("https://missav.ws@example.com/en/abc-123", "", "unsupported_host"),
    ("https://missav.ws:8443/en/abc-123", "", "unsupported_host"),
    ("ftp://missav.ws/en/abc-123", "", "unsupported_host"),
    ("https://missav.ws:bad/en/abc-123", "", "invalid"),
    ("https://missav.ws/en/search/abc-123", "", "not_work"),
    ("https://missav.ws/en/genres", "", "not_work"),
    ("https://jable.tv/categories/abc-123/", "", "not_work"),
    ("https://jable.tv/", "", "not_work"),
    ("https://javdb.com/search?q=ABC-123", "ABC-123", "not_work"),
    ("https://javdb.com/v/aB1c2", "a page without a code", "code_unrecognized"),
    ("https://www.javbus.com/genre", "", "not_work"),
    ("https://missav.ws/en/010120-001-carib", "", "code_unrecognized"),
    (None, None, "unsupported_host"),
])
def test_rejects_other_links_with_a_reason(url, title, reason):
    with pytest.raises(Unrecognized) as caught:
        recognize(url, title, supported_hosts(load_settings()))
    assert caught.value.reason == reason


def test_configured_address_is_used_and_mirrors_still_count():
    hosts = supported_hosts(settings(missav={"base_url": "https://missav.ws"}))
    for host in ("missav.ws", "missav.ai"):
        assert recognize(f"https://{host}/en/abc-123", "", hosts).url == "https://missav.ws/cn/abc-123"


def test_disabled_video_site_is_skipped_but_disabled_metadata_site_is_not():
    hosts = supported_hosts(settings(jable={"enabled": False}, javbus={"enabled": False}))
    with pytest.raises(Unrecognized) as caught:
        recognize("https://jable.tv/videos/abc-123/", "", hosts)
    assert caught.value.reason == "site_disabled"
    assert recognize("https://www.javbus.com/ABC-123", "", hosts).kind == "detail"


def test_torrent_and_subtitle_sites_are_not_supported():
    assert not {"sukebei.nyaa.si", "www.subtitlecat.com"} & set(supported_hosts(load_settings()))


@pytest.mark.parametrize(("title", "expected"), [
    ("ABC-123 Some - title - MissAV | Watch", "ABC-123 Some - title"),
    ("ABC-123 Some title - Jable.TV | Free | More", "ABC-123 Some title"),
    ("  plain   title ", "plain title"),
])
def test_site_names_are_removed_from_titles(title, expected):
    assert recognize("https://missav.ws/abc-123", title, supported_hosts(load_settings())).title == expected


def test_preview_saves_nothing_and_import_reports_each_reason():
    items = [
        link("https://missav.ws/en/abc-123", "First", 1_600_000_000),
        link("https://missav.ai/dm5/ja/ABC-123", "Same work"),
        link("https://missav.ws/en/search/x", "Search"),
        link("https://example.com/", "Other"),
        link("https://www.javbus.com/ABC-123", "Info"),
    ]
    preview = store.import_bookmarks(items, dry_run=True)
    assert preview["accepted"] == 2 and preview["ids"] == [] and store.list_bookmarks() == []
    result = store.import_bookmarks(items, dry_run=False)
    assert {(group["reason"], group["host"]): group["count"] for group in result["skipped"]} == {
        ("duplicate", "missav.ai"): 1, ("not_work", "missav.ws"): 1, ("unsupported_host", "example.com"): 1}
    saved = {item["kind"]: item for item in store.list_bookmarks()}
    assert set(saved) == {"work", "detail"} and set(result["ids"]) == {item["id"] for item in saved.values()}
    assert saved["work"]["created_at"] == 1_600_000_000
    assert saved["work"]["cover_state"] == "pending"


def test_importing_again_changes_nothing():
    items = [link("https://missav.ws/en/abc-123", "First")]
    store.import_bookmarks(items, dry_run=False)
    before = store.list_bookmarks()
    again = store.import_bookmarks([link("https://missav.ws/en/abc-123", "Renamed")], dry_run=False)
    assert again["accepted"] == 0 and again["skipped"][0]["reason"] == "already_saved"
    assert store.list_bookmarks() == before


@pytest.mark.parametrize(("saved", "imported"), [
    ({"kind": "work", "source": "missav", "url": "https://missav.ai/dm12/cn/abc-123"}, "https://missav.ws/en/abc-123"),
    ({"kind": "playback", "source": "jable", "url": "https://fs1.app/videos/abc-123"}, "https://jable.tv/videos/abc-123/"),
    ({"kind": "detail", "url": "/works/code%3AABC123?code=ABC-123&q=abc&source=javdb", "code": "ABC-123"}, "https://www.javbus.com/ABC-123"),
    ({"kind": "detail", "url": "/works/code%3AABC123?code=ABC-123"}, "https://www.javbus.com/ABC-123"),
])
def test_bookmarks_saved_in_the_app_are_not_duplicated(saved, imported):
    store.save_bookmark({"title": "Saved", **saved})
    result = store.import_bookmarks([link(imported)], dry_run=False)
    assert result["accepted"] == 0 and len(store.list_bookmarks()) == 1


# The same table is in test/frontend/bookmarkImport.test.ts.
@pytest.mark.parametrize(("url", "code", "key"), [
    ("/works/code%3AABC-123?code=ABC-123", "ABC-123", "ABC:123"),
    ("/works/code:ABC00123", "", "ABC:123"),
    ("/works/record%3Aa1b2c3", "ABC-123", "ABC:123"),
    ("/works/code%3AFC2PPV1234567", "FC2-1234567", "FC2PPV:1234567"),
    ("/works/record%3Aa1b2c3", "未知番号", "record:a1b2c3"),
])
def test_detail_keys_match_the_frontend(url, code, key):
    assert bookmark_key("detail", "", url, code) == ("", key)


def test_row_with_a_mismatched_code_does_not_break_the_import():
    store.save_bookmark({"kind": "detail", "url": "/works/code%3AABC-123?code=ABC-123", "code": "XYZ-999"})
    result = store.import_bookmarks([link("https://www.javbus.com/ABC-123"), link("https://www.javbus.com/ABC-124")], dry_run=False)
    assert result["accepted"] == 1 and result["skipped"][0]["reason"] == "already_saved"


def test_import_fills_up_to_the_limit_and_reports_the_rest(monkeypatch):
    monkeypatch.setattr(store, "MAX_BOOKMARKS", 2)
    items = [link(f"https://missav.ws/abc-10{number}") for number in range(4)]
    for dry_run in (True, False):
        result = store.import_bookmarks(items, dry_run=dry_run)
        assert result["accepted"] == 2
        assert [(group["reason"], group["count"]) for group in result["skipped"]] == [("limit_reached", 2)]


@pytest.mark.parametrize("value", [None, 0, -5, float("nan"), float("inf"), 1e15, True, "yesterday"])
def test_unusable_dates_become_the_import_time(value):
    store.import_bookmarks([link("https://missav.ws/abc-123", added_at=value)], dry_run=False)
    assert abs(store.list_bookmarks()[0]["created_at"] - time.time()) < 60


@pytest.mark.parametrize("items", [None, {}, ["text"], [{}] * (store.MAX_IMPORT_ITEMS + 1)])
def test_malformed_imports_are_rejected(items):
    with pytest.raises(ValueError):
        store.import_bookmarks(items, dry_run=False)


def test_existing_database_is_upgraded_and_stays_usable_by_the_old_version(data_dir):
    path = data_dir / "bookmarks.sqlite3"
    row = ("a" * 32, "detail", "/works/code%3AABC123", "Old", "ABC-123", "", "https://img.example/a.jpg", "[]", 5.0)
    with sqlite3.connect(path) as db:
        db.execute(LEGACY_TABLE)
        db.execute("INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?,?)", row)
    item = store.list_bookmarks()[0]
    assert (item["title"], item["cover_state"], item["cover_version"]) == ("Old", "pending", 0)
    # The previous release inserts by position and deletes without knowing about covers.
    with sqlite3.connect(path) as db:
        db.execute("INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?,?)", ("b" * 32, *row[1:]))
        db.execute("DELETE FROM bookmarks WHERE id=?", ("a" * 32,))
    store.synchronize_lookups()
    with sqlite3.connect(path) as db:
        assert db.execute("SELECT bookmark_id FROM bookmark_covers").fetchall() == [("b" * 32,)]


def test_newer_database_is_refused(data_dir):
    store.list_bookmarks()
    with sqlite3.connect(data_dir / "bookmarks.sqlite3") as db:
        db.execute("INSERT INTO schema_migrations VALUES ('bookmarks', 99, 1)")
    store._PREPARED.clear()
    with pytest.raises(SchemaTooNewError):
        store.list_bookmarks()


def test_saving_again_without_a_cover_keeps_the_old_one():
    entry = {"kind": "work", "source": "jable", "url": "https://fs1.app/videos/abc-123/", "title": "T"}
    store.save_bookmark({**entry, "cover": "https://assets.fs1.app/a.jpg"})
    store.save_bookmark({**entry, "title": "New"})
    item = store.list_bookmarks()[0]
    assert (item["title"], item["cover"]) == ("New", "https://assets.fs1.app/a.jpg")
    json.dumps(item)
