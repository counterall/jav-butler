"""Thumbnails: every way to find one, retries, and serving the stored copy."""
import io
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from jav_pilot.api.routes.watching import WatchingRoutes
from jav_pilot.config.settings import load_settings
from jav_pilot.search import cover_proxy
from jav_pilot.search.cover_proxy import CoverRequestError, CoverUpstreamError
from jav_pilot.watching import covers, store
from jav_pilot.web_download.providers import WebDownloadProviderError, WebDownloadProviderNotFound

JABLE = {"kind": "work", "source": "jable", "url": "https://fs1.app/videos/abc-123/", "title": "T", "code": "ABC-123"}
JABLE_COVER = "https://assets.fs1.app/contents/videos_screenshots/1000/1001/preview.jpg"


def picture(size=(800, 540), image_format="PNG"):
    output = io.BytesIO()
    Image.new("RGB", size, "navy").save(output, format=image_format)
    return output.getvalue()


class Missing(CoverUpstreamError):
    permanent = True


@pytest.fixture
def web(tmp_path, monkeypatch):
    """The outside world: images by address, pages by address, and what was requested."""
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    state = SimpleNamespace(images={}, pages={}, requests=[], settings=load_settings())

    def answer(table, key):
        state.requests.append(key)
        result = table.get(key, Missing("404"))
        if isinstance(result, Exception):
            raise result
        return result

    def fetch_cover(source, url, *, settings):
        return SimpleNamespace(body=answer(state.images, (source, url)))

    monkeypatch.setattr(covers, "fetch_cover", fetch_cover)
    monkeypatch.setattr(covers, "page_metadata", lambda source, url: {"cover": answer(state.pages, url)})
    monkeypatch.setattr(covers, "javbus_names", lambda *args: [])
    monkeypatch.setattr(covers, "load_settings", lambda: state.settings)
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 0)
    monkeypatch.setattr(covers, "_IMAGE_INTERVAL", 0)
    return state


def disable(web, *ids):
    for site in web.settings["sites"]:
        if site["id"] in ids:
            site["enabled"] = False


def run_once(worker=None):
    (worker or covers.BookmarkCoverWorker()).process(store.next_cover(time.time() + 1e9))
    return store.list_bookmarks()[0]


def run_out():
    """Until the worker gives up or succeeds."""
    while bookmark := store.next_cover(time.time() + 1e9):
        covers.BookmarkCoverWorker().process(bookmark)
    return store.list_bookmarks()[0]


def test_saved_cover_is_stored_as_a_small_jpeg(web):
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    item = run_once()
    assert item["cover_state"] == "ready" and item["cover_version"] > 0
    with Image.open(io.BytesIO(store.cover_image(item["id"]))) as image:
        assert image.format == "JPEG" and max(image.size) == 480


def test_dead_jable_cover_is_found_again_on_the_page(web):
    web.pages[JABLE["url"]] = JABLE_COVER
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": "https://assets.fs1.app/old.jpg"})
    item = run_once()
    assert (item["cover_state"], item["cover"]) == ("ready", JABLE_COVER)


@pytest.mark.parametrize(("source", "url", "cover"), [
    ("missav", "https://missav.ai/cn/abc-123", "https://d.surrit.com/abc-123/cover-n.jpg"),
    ("av123", "https://123av.com/cn/v/abc-123", covers.artwork_url("abc-123")),
])
def test_derived_covers_need_no_page(web, source, url, cover):
    web.images[source, cover] = picture()
    store.save_bookmark({"kind": "work", "source": source, "url": url, "code": "ABC-123"})
    assert run_once()["cover_state"] == "ready"
    assert web.requests == [(source, cover)]


def test_old_detail_bookmark_without_a_cover_source_recovers(web):
    """These rows showed no image at all before: nothing recorded who serves it."""
    cover = "https://www.javbus.com/pics/cover/a_b.jpg"
    web.images["javbus", cover] = picture()
    store.save_bookmark({"kind": "detail", "url": "/works/code%3AABC123", "code": "ABC-123", "cover": cover})
    item = run_once()
    assert (item["cover_state"], item["cover_source"]) == ("ready", "javbus")


def test_detail_bookmark_falls_back_to_a_cover_by_code(web):
    web.images["missav", "https://d.surrit.com/abc-123/cover-n.jpg"] = picture()
    store.save_bookmark({"kind": "detail", "url": "/works/code%3AABC123", "code": "ABC-123"})
    assert run_once()["cover_state"] == "ready"


def test_work_without_any_cover_fails_and_can_be_retried(web):
    web.pages[JABLE["url"]] = WebDownloadProviderError("gone", code="not_found")
    store.save_bookmark(JABLE)
    item = run_out()
    assert item["cover_state"] == "failed" and len(web.requests) == covers._MISSING_CHECKS
    web.pages[JABLE["url"]] = JABLE_COVER
    web.images["jable", JABLE_COVER] = picture()
    store.retry_covers([item["id"]])
    assert run_once()["cover_state"] == "ready"


def test_temporary_problems_are_retried_a_limited_number_of_times(web):
    web.pages[JABLE["url"]] = WebDownloadProviderError("slow", code="timeout")
    store.save_bookmark(JABLE)
    states = [run_once()["cover_state"] for _ in range(len(covers._RETRY_DELAYS) + 1)]
    assert states[-1] == "failed" and "failed" not in states[:-1]


def test_unreachable_image_server_is_temporary(web):
    web.images["missav", "https://d.surrit.com/abc-123/cover-n.jpg"] = CoverUpstreamError("timed out")
    web.pages["https://missav.ai/cn/abc-123"] = WebDownloadProviderError("gone", code="not_found")
    store.save_bookmark({"kind": "work", "source": "missav", "url": "https://missav.ai/cn/abc-123"})
    assert run_once()["cover_state"] != "failed"


def test_blocked_site_is_paused_for_all_its_bookmarks(web):
    worker = covers.BookmarkCoverWorker()
    for code in ("abc-123", "abc-124"):
        url = f"https://fs1.app/videos/{code}/"
        web.pages[url] = WebDownloadProviderError("blocked", code="challenge_active")
        store.save_bookmark({**JABLE, "url": url})
        worker.process(store.next_cover(time.time()))
    assert len(web.requests) == 1
    assert {item["cover_state"] for item in store.list_bookmarks()} == {"waiting"}
    assert store.next_cover(time.time() + 1e9)["attempts"] == 0
    worker.lift_pauses()
    store.retry_covers()
    worker.process(store.next_cover(time.time()))
    assert len(web.requests) == 2


def test_disabled_site_gets_no_request_but_its_stored_thumbnail_stays(web):
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    ready = run_once()
    web.images.clear()
    disable(web, "jable")
    assert store.cover_image(ready["id"])
    web.requests.clear()
    store.retry_covers([ready["id"]])
    item = run_once()
    assert web.requests == [] and item["cover_state"] == "waiting"
    assert store.cover_image(ready["id"]) and item["cover_version"]


def test_failed_refresh_keeps_the_old_thumbnail(web):
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    run_once()
    store.save_bookmark({**JABLE, "cover": "https://assets.fs1.app/new.jpg"})
    web.images.clear()
    web.pages[JABLE["url"]] = WebDownloadProviderNotFound()
    item = run_out()
    assert item["cover_state"] == "failed" and store.cover_image(item["id"])


def test_bookmark_removed_while_fetching_leaves_nothing_behind(web):
    store.save_bookmark(JABLE)
    bookmark = store.next_cover(time.time())
    store.remove_bookmarks([bookmark["id"]])
    store.store_cover(bookmark, b"x", source="jable", cover="")
    assert store.cover_image(bookmark["id"]) is None and store.list_bookmarks() == []


@pytest.mark.parametrize("finish", [
    lambda bookmark: store.fail_cover(bookmark),
    lambda bookmark: store.defer_cover(bookmark, next_at=1e12, attempts=3),
    lambda bookmark: store.store_cover(bookmark, b"old", source="jable", cover="https://old.example/"),
])
def test_retry_wins_over_a_fetch_still_running(web, finish):
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    running = store.next_cover(time.time())
    time.sleep(0.01)
    store.retry_covers([running["id"]])
    finish(running)
    again = store.next_cover(time.time())
    assert (again["id"], again["attempts"], again["cover"]) == (running["id"], 0, JABLE_COVER)


def test_detail_bookmark_waits_while_every_site_with_its_cover_is_disabled(web):
    disable(web, "missav", "av123")
    store.save_bookmark({"kind": "detail", "url": "/works/code%3AABC123", "code": "ABC-123"})
    assert run_once()["cover_state"] == "waiting" and web.requests == []


def test_changes_report_only_what_is_new(web):
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    revision = store.bookmark_list()["revision"]
    assert store.lookup_changes(revision)["items"] == []
    item = run_once()
    changes = store.lookup_changes(revision)
    assert [change["cover_version"] for change in changes["items"]] == [item["cover_version"]]
    assert changes["revision"] > revision


@pytest.mark.parametrize("data", [b"", b"<html>", picture((10, 10)), picture()[:200]])
def test_unusable_images_are_rejected(data):
    with pytest.raises(ValueError):
        covers.thumbnail(data)


def test_worker_thread_processes_the_queue_and_stops(web):
    web.images["jable", JABLE_COVER] = picture()
    worker = covers.BookmarkCoverWorker()
    worker.start()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    worker.wake()
    deadline = time.monotonic() + 10
    while store.list_bookmarks()[0]["cover_state"] != "ready" and time.monotonic() < deadline:
        threading.Event().wait(0.05)
    assert store.list_bookmarks()[0]["cover_state"] == "ready"
    assert worker.stop(timeout=5)


def test_cover_errors_say_whether_retrying_helps():
    assert CoverRequestError.permanent and cover_proxy._CoverNotFound.permanent
    assert not cover_proxy._CoverForbidden.permanent
    assert cover_proxy._CoverRedirectRejected.permanent and not CoverUpstreamError.permanent


class Handler(WatchingRoutes):
    def __init__(self, payload=None):
        self.payload, self.sent = payload, None

    def _read_json_body(self, max_bytes):
        return self.payload

    def _send_json(self, payload, status=200):
        self.sent = (int(status), payload)

    def _send_bytes(self, raw, *, content_type, cache_control):
        self.sent = (200, raw, content_type, cache_control)


def test_routes(web):
    web.images["jable", JABLE_COVER] = picture()
    store.save_bookmark({**JABLE, "cover": JABLE_COVER})
    handler = Handler()
    identifier = store.list_bookmarks()[0]["id"]
    handler._handle_bookmark_cover(f"id={identifier}")
    assert handler.sent[0] == 404
    run_once()
    handler._handle_bookmark_cover(f"id={identifier}")
    assert handler.sent[0] == 200 and handler.sent[2] == "image/jpeg"
    handler._handle_bookmark_cover("id=../../etc")
    assert handler.sent[0] == 400
    handler._handle_bookmark_cover_status("since=nan")
    assert handler.sent[0] == 400
    handler._handle_bookmark_import_rules()
    assert {"missav.ai", "missav.ws", "jable.tv", "javdb.com", "www.javbus.com"} <= set(handler.sent[1]["hosts"])
    for payload in ({"items": []}, {"items": [], "dry_run": "no"}, {"items": "x", "dry_run": True}):
        handler = Handler(payload)
        handler._handle_bookmark_import()
        assert handler.sent[0] == 400
    handler = Handler({"action": "retry_covers"})
    handler._handle_bookmark_action()
    assert handler.sent == (200, {"ok": True})
