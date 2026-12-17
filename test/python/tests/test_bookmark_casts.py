"""Actress names: which site is asked, how names are written, and what happens when nobody knows."""
import sqlite3
import time
from types import SimpleNamespace

import pytest
from bs4 import BeautifulSoup

from jav_pilot.api.routes.watching import WatchingRoutes
from jav_pilot.config.settings import load_settings
from jav_pilot.media_metadata.sources import MediaMetadataSourceError
from jav_pilot.watching import casts, catalog, covers, store
from jav_pilot.web_download.providers import WebDownloadProviderError

JABLE = {"kind": "work", "source": "jable", "url": "https://fs1.app/videos/abc-123/", "title": "T", "code": "ABC-123"}
MISSAV = {**JABLE, "source": "missav", "url": "https://missav.ai/cn/abc-123"}
DETAIL = {"kind": "detail", "source": "", "url": "/works/code%3AABC-123?code=ABC-123", "title": "T", "code": "ABC-123"}
DOWN = MediaMetadataSourceError("down")


@pytest.fixture
def web(tmp_path, monkeypatch):
    """JavBus by code, work pages by address, and everything that was asked."""
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    state = SimpleNamespace(javbus={}, pages={}, requests=[], settings=load_settings())

    def answer(table, key, missing):
        state.requests.append(key)
        result = table.get(key, missing)
        if isinstance(result, Exception):
            raise result
        return result

    def page_metadata(source, url):
        page = answer(state.pages, url, WebDownloadProviderError("gone", code="not_found"))
        return {"cover": "", "title": "ABC-123 Title", "actresses": page} if isinstance(page, list) else page

    monkeypatch.setattr(covers, "javbus_names", lambda code, settings, indexers: answer(state.javbus, code, []))
    monkeypatch.setattr(covers, "page_metadata", page_metadata)
    monkeypatch.setattr(covers, "load_settings", lambda: state.settings)
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 0)
    return state


def disable(web, *ids):
    for site in web.settings["sites"]:
        if site["id"] in ids:
            site["enabled"] = False


def step(worker=None):
    (worker or covers.BookmarkCoverWorker()).process_cast(store.next_cast(time.time() + 1e9))
    return store.list_bookmarks()[0]


def result(item):
    return item["cast_state"], item["actresses"]


# --- Names ---


@pytest.mark.parametrize(("labels", "names"), [
    (["三上悠亚 (三上悠亜)", "乙白沙也加（乙白さやか）"], ["三上悠亜", "乙白さやか"]),
    (["佐藤 花子", "佐藤花子", " 佐藤　花子 "], ["佐藤花子"]),
    (["Julia", "JULIA (ジュリア)"], ["JULIA", "ジュリア"]),
    (["佐藤花子 (Hanako Sato)", "（鈴木桃）"], ["佐藤花子", "鈴木桃"]),
    (["", None, "x" * 61], []),
])
def test_every_name_has_one_spelling(labels, names):
    assert casts.clean_names(labels) == names


@pytest.mark.parametrize(("kind", "url", "code", "expected"), [
    ("work", "https://fs1.app/videos/abc-123/", "ABC-123", "ABC-123"),
    ("work", "https://fs1.app/videos/abc-123-c/", "ABC-123", "ABC-123"),
    ("work", "https://missav.ai/cn/abc-123-uncensored-leak", "ABC-123", "ABC-123"),
    ("work", "https://missav.ai/dm3/cn/300mium-123", "", "300MIUM-123"),
    ("work", "https://missav.ai/cn/caribbeancom-010120-001", "CARIBBEANCOM-010120", "CARIBBEANCOM-010120-001"),
    ("work", "https://missav.ai/cn/fc2-ppv-1234567", "FC2-PPV-1234567", "FC2-PPV-1234567"),
    ("detail", "/works/code%3AABC123", "abc123", "ABC-123"),
    ("detail", "/works/record%3Aa1", "未知番号", ""),
])
def test_lookup_code_is_complete(kind, url, code, expected):
    assert casts.lookup_code(kind, url, code) == expected


def test_pages_list_actresses_without_menus_or_actors():
    jable = BeautifulSoup("""<a href="/models/" class="h5">All</a><div class="models">
        <a class="model" href="/models/x/"><span title="佐藤花子">佐</span></a>
        <a class="model" href="/models/y/"><img alt="鈴木桃"></a></div>""", "html.parser")
    missav = BeautifulSoup("""<span><a href="/cn/actresses">All</a></span><div class="text-secondary">
        <a href="/dm1/cn/actresses/a">佐藤花 (佐藤花子)</a><a href="/dm1/cn/actors/b">田中太郎</a></div>
        <h3><a href="/cn/actresses/c">Someone else</a></h3>""", "html.parser")
    assert catalog.page_actresses("jable", jable) == ["佐藤花子", "鈴木桃"]
    assert casts.clean_names(catalog.page_actresses("missav", missav)) == ["佐藤花子"]
    assert catalog.page_actresses("av123", missav) == []


# --- Sources ---


def test_javbus_is_asked_first_and_is_enough(web):
    web.javbus["ABC-123"] = ["佐藤花子", "鈴木桃"]
    store.save_bookmark(JABLE)
    assert result(step()) == ("ready", ["佐藤花子", "鈴木桃"]) and web.requests == ["ABC-123"]


@pytest.mark.parametrize("javbus", [[], DOWN])
def test_the_own_page_helps_when_javbus_has_no_names_or_is_down(web, javbus):
    web.javbus["ABC-123"] = javbus
    web.pages[JABLE["url"]] = ["佐藤花子"]
    store.save_bookmark(JABLE)
    assert result(step()) == ("ready", ["佐藤花子"])


def test_a_detail_page_uses_the_missav_page_of_its_code_only_when_it_matches(web):
    address = "https://missav.ws/cn/abc-123"
    web.pages[address] = {"title": "XYZ-999 Other", "actresses": ["鈴木桃"], "cover": ""}
    store.save_bookmark(DETAIL)
    assert step()["actresses"] == [] and web.requests == ["ABC-123", address]
    web.pages[address] = ["佐藤花子"]
    assert result(step()) == ("ready", ["佐藤花子"])


def test_fc2_is_not_asked_at_javbus(web):
    # Saved while the site was on missav.ai: only the configured address is asked.
    store.save_bookmark({**MISSAV, "url": "https://missav.ai/cn/fc2-ppv-1234567", "code": "FC2-PPV-1234567"})
    step()
    assert web.requests == ["https://missav.ws/cn/fc2-ppv-1234567"]


def test_disabled_sites_are_never_asked_and_the_favorite_waits(web):
    disable(web, "javbus", "jable", "missav")
    store.save_bookmark(JABLE)
    assert step()["cast_state"] == "waiting" and web.requests == []
    assert store.next_cast(time.time() + 1e9)["attempts"] == 0


def test_another_favorite_of_the_same_work_needs_no_request(web):
    web.javbus["ABC-123"] = ["佐藤花子"]
    store.save_bookmark(JABLE)
    step()
    store.save_bookmark(MISSAV)
    web.requests.clear()
    step()
    assert [item["actresses"] for item in store.list_bookmarks()] == [["佐藤花子"]] * 2 and web.requests == []


def test_works_whose_short_code_is_equal_keep_their_own_names(web):
    web.javbus["CARIBBEANCOM-010120-001"] = ["佐藤花子"]
    web.javbus["CARIBBEANCOM-010120-002"] = ["鈴木桃"]
    for number in ("001", "002"):
        store.save_bookmark({**MISSAV, "url": f"https://missav.ai/cn/caribbeancom-010120-{number}", "code": "CARIBBEANCOM-010120"})
        step()
    assert {tuple(item["actresses"]) for item in store.list_bookmarks()} == {("佐藤花子",), ("鈴木桃",)}


# --- Nobody knows, or nobody answers ---


def test_unknown_only_after_several_checks_and_retry_starts_over(web):
    store.save_bookmark(JABLE)
    states = [step()["cast_state"] for _ in range(covers._MISSING_CHECKS)]
    assert states[-1] == "unknown" and "unknown" not in states[:-1]
    web.javbus["ABC-123"] = ["佐藤花子"]
    store.retry_casts()
    assert result(step()) == ("ready", ["佐藤花子"])


def test_one_failing_work_ends_and_does_not_stop_the_others(web):
    web.javbus["ABC-123"] = DOWN
    store.save_bookmark(JABLE)
    worker = covers.BookmarkCoverWorker()
    for _ in range(len(covers._RETRY_DELAYS) + 1):
        item = step(worker)
    assert item["cast_state"] == "unknown" and not worker._pauses


def test_javbus_is_left_alone_after_several_works_failed_but_pages_still_work(web):
    worker = covers.BookmarkCoverWorker()
    for number in range(covers._JAVBUS_FAILURES):
        web.javbus[f"ABC-{number}00"] = DOWN
        store.save_bookmark({**JABLE, "url": f"https://fs1.app/videos/abc-{number}00/", "code": f"ABC-{number}00"})
        worker.process_cast(store.next_cast(time.time()))
    assert "javbus" in worker._pauses
    web.requests.clear()
    web.pages[JABLE["url"]] = ["佐藤花子"]
    store.save_bookmark(JABLE)
    worker.process_cast(store.next_cast(time.time()))
    assert web.requests == [JABLE["url"]] and store.known_cast("ABC-123") == ["佐藤花子"]
    worker.lift_pauses()
    assert "javbus" in worker._pauses
    worker.lift_pauses(casts=True)
    assert not worker._pauses


def test_the_resolver_is_limited_to_javbus(tmp_path, monkeypatch):
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    settings = load_settings()
    asked = []
    monkeypatch.setattr(casts.JavBusIndexer, "search", lambda self, query, bounds: asked.append(query) or ())
    indexers = casts.javbus_indexers(settings)
    assert list(indexers) == ["javbus"]
    assert casts.javbus_names("ABC-123", settings, indexers) == [] and asked == ["ABC-123"]
    settings["sites"] = [{**site, "enabled": False} for site in settings["sites"]]
    assert casts.javbus_indexers(settings) == {}


# --- Storage ---


def test_a_favorite_without_names_yet_is_queued_for_old_databases(web, tmp_path):
    store.save_bookmark(JABLE)
    with sqlite3.connect(tmp_path / "bookmarks.sqlite3") as db:
        db.execute("DELETE FROM bookmark_casts")
        db.execute("INSERT INTO bookmark_casts VALUES ('gone', '', '[]', 'ready', 0, 0, 1)")
    store.synchronize_lookups()
    with sqlite3.connect(tmp_path / "bookmarks.sqlite3") as db:
        assert db.execute("SELECT lookup_code, state FROM bookmark_casts").fetchall() == [("ABC-123", "pending")]


def test_upgrade_from_the_thumbnail_version_keeps_everything(web, tmp_path):
    store.save_bookmark(JABLE)
    path = tmp_path / "bookmarks.sqlite3"
    with sqlite3.connect(path) as db:
        db.execute("DROP TABLE bookmark_casts")
        db.execute("DELETE FROM schema_migrations WHERE component='bookmarks' AND version=3")
    store._PREPARED.clear()
    store.synchronize_lookups()
    assert [(item["code"], item["cast_state"]) for item in store.list_bookmarks()] == [("ABC-123", "pending")]


def test_saving_again_keeps_the_names(web):
    web.javbus["ABC-123"] = ["佐藤花子"]
    store.save_bookmark(JABLE)
    step()
    store.save_bookmark({**JABLE, "title": "New"})
    assert result(store.list_bookmarks()[0]) == ("ready", ["佐藤花子"])


@pytest.mark.parametrize("finish", [
    store.fail_cast,
    lambda bookmark: store.defer_cast(bookmark, next_at=1e12, attempts=3),
    lambda bookmark: store.store_cast(bookmark, ["古い"]),
])
def test_retry_wins_over_a_lookup_still_running(web, finish):
    store.save_bookmark(JABLE)
    running = store.next_cast(time.time())
    time.sleep(0.01)
    store.retry_casts([running["id"]])
    finish(running)
    assert store.next_cast(time.time())["attempts"] == 0 and store.list_bookmarks()[0]["actresses"] == []


def test_a_name_that_arrives_is_reported_together_with_the_cover(web):
    store.save_bookmark(JABLE)
    cover = store.next_cover(time.time())
    store.store_cover(cover, b"jpeg", source="jable", cover="https://assets.fs1.app/a.jpg")
    revision = store.bookmark_list()["revision"]
    assert store.lookup_changes(revision)["items"] == []
    store.store_cast(store.next_cast(time.time()), ["佐藤花子"])
    changes = store.lookup_changes(revision)
    assert changes["revision"] > revision
    assert [(item["cover_state"], item["actresses"]) for item in changes["items"]] == [("ready", ["佐藤花子"])]
    assert changes["items"][0]["cover_version"]


def test_worker_fetches_a_new_cover_during_a_long_run_of_names(web, monkeypatch):
    image = covers._Cover(b"jpeg", "jable", "https://assets.fs1.app/a.jpg")
    monkeypatch.setattr(covers.BookmarkCoverWorker, "_known_image", lambda self, bookmark: image)
    monkeypatch.setattr(covers, "_CAST_INTERVAL", 60)
    monkeypatch.setattr(covers, "_IMAGE_INTERVAL", 0)
    for number in range(20):
        store.save_bookmark({**JABLE, "url": f"https://fs1.app/videos/abc-{number}00/", "code": f"ABC-{number}00"})
    worker = covers.BookmarkCoverWorker()
    worker.start()
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and {item["cover_state"] for item in store.list_bookmarks()} != {"ready"}:
        time.sleep(0.05)
    assert {item["cover_state"] for item in store.list_bookmarks()} == {"ready"}
    assert 50 < worker._name_turn() <= 60
    assert worker.stop(timeout=5)
    assert len([key for key in web.requests if key.startswith("ABC-")]) == 1


def test_retry_route(web):
    class Handler(WatchingRoutes):
        def __init__(self, payload):
            self.payload, self.sent = payload, None

        def _read_json_body(self, max_bytes):
            return self.payload

        def _send_json(self, payload, status=200):
            self.sent = (int(status), payload)

    handler = Handler({"action": "retry_actresses"})
    handler._handle_bookmark_action()
    assert handler.sent == (200, {"ok": True})
    handler = Handler({"action": "retry_actresses", "ids": []})
    handler._handle_bookmark_action()
    assert handler.sent[0] == 400
