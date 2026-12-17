"""A video site that moves to another address: old favorites, history and settings follow it."""
import contextlib
import json
import sqlite3
import time

import pytest

from jav_pilot.api.routes import playback_history as routes
from jav_pilot.config.settings import load_settings, save_settings, settings_path
from jav_pilot.watching import catalog, history, store
from jav_pilot.web_download.providers import WebDownloadProviderError

OLD = "https://missav.ai/cn/abc-123"
NEW = "https://missav.ws/cn/abc-123"


@pytest.fixture
def data(tmp_path, monkeypatch):
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    return tmp_path


def origin(site="missav"):
    return next(item["base_url"] for item in load_settings()["sites"] if item["id"] == site)


def configure(site, base_url):
    settings = load_settings()
    for item in settings["sites"]:
        if item["id"] == site:
            item["base_url"] = base_url
    save_settings(settings)


# --- Addresses ---


def test_missav_is_on_missav_ws_by_default(data):
    assert origin() == "https://missav.ws"


@pytest.mark.parametrize(("value", "expected"), [
    (OLD, NEW),
    ("https://www.missav.ai/cn/abc-123", NEW),
    ("https://missav.com:443/dm12/abc-123-uncensored-leak", "https://missav.ws/dm12/abc-123-uncensored-leak"),
    (NEW, NEW),
])
def test_old_addresses_of_the_site_are_read_on_the_configured_one(value, expected):
    assert catalog.detail_url("missav", "https://missav.ws", value) == expected


@pytest.mark.parametrize("value", [
    "https://jable.tv/cn/abc-123",  # Another site's address.
    "https://evil.example/cn/abc-123",
    "https://missav.ai@evil.example/cn/abc-123",
    "https://user@missav.ai/cn/abc-123",
    "https://missav.ai:8443/cn/abc-123",
    "https://missav.ai:bad/cn/abc-123",
    "http://missav.ai/cn/abc-123",
    "https://missav.ai/cn/abc-123?next=https://evil.example",
    "https://missav.ai/cn/abc-123#x",
    "https://missav.ai/cn/search/abc",
    "https://missav.ai.evil.example/cn/abc-123",
])
def test_anything_else_is_still_refused(value):
    with pytest.raises(ValueError):
        catalog.detail_url("missav", "https://missav.ws", value)


def test_a_chosen_address_is_used_for_every_known_one():
    assert catalog.detail_url("missav", "https://missav.example", OLD) == "https://missav.example/cn/abc-123"
    assert catalog.detail_url("jable", "https://fs1.app", "https://jable.tv/videos/abc-123/") == "https://fs1.app/videos/abc-123/"


def test_pages_of_old_favorites_are_requested_on_the_configured_address_only(data, monkeypatch):
    asked = []
    monkeypatch.setattr(catalog, "enabled_site", lambda source: {"id": source, "base_url": "https://missav.ws"})
    monkeypatch.setattr(catalog, "_bounded_page", lambda session, url, timeout, *, allowed_hosts, headers=None:
                        asked.append((url, allowed_hosts)) or "<html><title>ABC-123</title></html>")
    with contextlib.suppress(WebDownloadProviderError):  # The made-up page is not a full work page.
        catalog.page_metadata("missav", OLD)
    assert asked == [(NEW, {"missav.ws"})]


# --- Favorites ---


def old_favorite(data):
    """A favorite saved while the site was on missav.ai, with its thumbnail and names."""
    store.save_bookmark({"kind": "work", "source": "missav", "url": NEW, "code": "ABC-123", "title": "T"})
    old_id, new_id = store._bookmark_id("work", "missav", OLD), store._bookmark_id("work", "missav", NEW)
    with sqlite3.connect(data / "bookmarks.sqlite3") as db:
        db.execute("UPDATE bookmarks SET id=?, url=?, created_at=1", (old_id, OLD))
        for table in ("bookmark_covers", "bookmark_casts"):
            db.execute(f"UPDATE {table} SET bookmark_id=? WHERE bookmark_id=?", (old_id, new_id))
    return store.list_bookmarks()[0]


def test_saving_a_work_again_on_the_new_address_updates_the_old_favorite(data):
    before = old_favorite(data)
    saved = store.save_bookmark({"kind": "work", "source": "missav", "url": NEW, "code": "ABC-123", "title": "New title"})
    items = store.list_bookmarks()
    assert saved["id"] == before["id"] and len(items) == 1
    assert (items[0]["title"], items[0]["created_at"]) == ("New title", 1)


def test_with_both_addresses_saved_already_each_save_updates_its_own(data):
    old = old_favorite(data)
    with sqlite3.connect(data / "bookmarks.sqlite3") as db:  # Both exist, as after an older version.
        current = store._bookmark_id("work", "missav", NEW)
        db.execute("INSERT INTO bookmarks SELECT ?, kind, ?, 'Current', code, source, cover, editions, 2 FROM bookmarks WHERE id=?",
                   (current, NEW, old["id"]))
    assert store.save_bookmark({"kind": "work", "source": "missav", "url": NEW, "code": "ABC-123", "title": "Saved"})["id"] == current
    assert {item["id"]: item["title"] for item in store.list_bookmarks()} == {old["id"]: "T", current: "Saved"}


def test_other_editions_and_kinds_stay_separate(data):
    old_favorite(data)
    store.save_bookmark({"kind": "work", "source": "missav", "url": NEW + "-uncensored-leak", "code": "ABC-123"})
    store.save_bookmark({"kind": "playback", "source": "missav", "url": NEW, "code": "ABC-123"})
    assert len(store.list_bookmarks()) == 3


def test_importing_the_new_address_finds_the_old_favorite(data):
    old_favorite(data)
    result = store.import_bookmarks([{"url": "https://missav.ws/en/abc-123", "title": "ABC-123"}], dry_run=False)
    assert result["accepted"] == 0 and len(store.list_bookmarks()) == 1


# --- Playback history ---


class Handler(routes.PlaybackHistoryRoutes):
    def __init__(self, payload=None):
        self.payload, self.sent = payload, None

    def _read_json_body(self, max_bytes):
        return self.payload

    def _send_json(self, payload, status=200):
        self.sent = (int(status), payload)


def lookup(url):
    handler = Handler()
    handler._handle_playback_history(f"source=missav&url={url}")
    return handler.sent


def save(url, position):
    handler = Handler({"source": "missav", "url": url, "title": "T", "code": "ABC-123", "position": position, "duration": 7200})
    handler._handle_playback_history_action()
    return handler.sent


def test_playback_resumes_across_the_move_and_keeps_one_record(data):
    history.record({"id": history.history_id("online", f"missav:{OLD}"), "kind": "online", "source": "missav",
                    "url": OLD, "title": "T", "code": "ABC-123", "position": 600.0, "duration": 7200.0, "completed": False})
    for url in (OLD, NEW):
        status, payload = lookup(url)
        assert status == 200 and [item["position"] for item in payload["items"]] == [600.0]
    time.sleep(0.01)
    assert save(OLD, 900)[0] == 200
    items = history.records()
    assert [(item["url"], item["position"]) for item in items] == [(NEW, 900.0)]
    assert [item["position"] for item in lookup(NEW)[1]["items"]] == [900.0]


def test_progress_of_a_playing_work_does_not_look_through_the_history_again(data, monkeypatch):
    save(NEW, 100)
    looked = []
    monkeypatch.setattr(routes, "online_ids", lambda source: looked.append(source) or [])
    for position in (110, 120):
        assert save(NEW, position)[0] == 200
    assert looked == [] and [item["position"] for item in history.records()] == [120.0]


def test_history_of_other_works_and_sites_is_kept(data):
    save(NEW, 100)
    save("https://missav.ws/cn/abc-124", 200)
    save("https://missav.ws/cn/abc-123-uncensored-leak", 300)
    assert len(history.records()) == 3
    assert [item["position"] for item in lookup(OLD)[1]["items"]] == [100.0]


def test_an_address_of_another_host_is_refused(data):
    assert save("https://evil.example/cn/abc-123", 1)[0] == 400
    assert history.records() == []


# --- Settings ---


@pytest.mark.parametrize(("saved", "expected"), [
    ("https://missav.ai", "https://missav.ws"),
    ("https://missav.ai/", "https://missav.ws"),
    ("https://missav.live", "https://missav.live"),
])
def test_saved_settings_move_only_the_old_default(data, saved, expected):
    save_settings(load_settings())
    path = settings_path()
    payload = json.loads(path.read_text())
    payload["schema_version"] = 13
    next(site for site in payload["sites"] if site["id"] == "missav")["base_url"] = saved
    path.write_text(json.dumps(payload))
    assert origin().rstrip("/") == expected
    configure("missav", "https://missav.ai")  # Chosen again after the move: kept.
    assert origin() == "https://missav.ai"
