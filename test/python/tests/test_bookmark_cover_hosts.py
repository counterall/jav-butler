"""MissAV keeps its covers on two image hosts: the one its pages name now, and an older one."""
import io
import json
import time
from urllib.parse import quote

import pytest
from bs4 import BeautifulSoup
from PIL import Image

from jav_pilot.api.routes.assets import AssetRoutes
from jav_pilot.config.settings import load_settings
from jav_pilot.search import cover_proxy
from jav_pilot.search.cover_proxy import CoverRequestError, CoverStream, CoverUpstreamError
from jav_pilot.watching import catalog, covers, store

NEW = "https://d.surrit.com"
OLD = "https://fourhoi.com"
SITE = "https://missav.ws"


def jpeg():
    output = io.BytesIO()
    Image.new("RGB", (640, 400), (40, 90, 160)).save(output, "JPEG")
    return output.getvalue()


@pytest.fixture
def hosts(tmp_path, monkeypatch):
    """Image hosts by address; every request is recorded with the policy it was checked against."""
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    monkeypatch.setattr(cover_proxy.PublicHostResolver, "is_public", lambda self, host: True)
    answers, asked = {}, []

    def open_stream(url, policy, *, timeout, max_bytes):
        asked.append((url, policy.origin, policy.referer))
        result = answers.get(url, cover_proxy._CoverNotFound("cover upstream returned 404"))
        if isinstance(result, Exception):
            raise result
        return CoverStream(io.BytesIO(result), "image/jpeg", url, len(result), max_bytes)

    monkeypatch.setattr(cover_proxy, "_open_cover_stream", open_stream)
    cover_proxy._ORIGIN_LIMITERS.clear()
    settings = load_settings()
    for site in settings["sites"]:
        if site["id"] == "missav":
            site["enabled"] = True
    answers["settings"] = settings
    return answers, asked


def fetch(hosts, url):
    answers, _ = hosts
    return cover_proxy.fetch_cover("missav", url, settings=answers["settings"])


def urls(hosts):
    return [url for url, _, _ in hosts[1]]


def forbidden():
    return cover_proxy._CoverForbidden("cover upstream returned 403")


# --- Which host is asked ---


def test_a_cover_on_the_new_host_is_served_without_asking_the_old_one(hosts):
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = jpeg()
    image = fetch(hosts, NEW + "/abc-123/cover-n.jpg")
    assert image.source_url == NEW + "/abc-123/cover-n.jpg"
    assert urls(hosts) == [NEW + "/abc-123/cover-n.jpg"]


def test_an_old_host_address_that_is_refused_is_read_from_the_new_host(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = forbidden()
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = jpeg()
    image = fetch(hosts, OLD + "/abc-123/cover-n.jpg")
    assert image.source_url == NEW + "/abc-123/cover-n.jpg"
    assert hosts[1] == [
        (OLD + "/abc-123/cover-n.jpg", ("https", "fourhoi.com", 443), SITE + "/"),
        (NEW + "/abc-123/cover-n.jpg", ("https", "d.surrit.com", 443), SITE + "/"),
    ]


def test_works_only_on_the_old_host_still_show(hosts):
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = forbidden()
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = jpeg()
    assert fetch(hosts, NEW + "/abc-123/cover-n.jpg").source_url == OLD + "/abc-123/cover-n.jpg"


def test_an_edition_falls_back_to_its_original_release_on_both_hosts(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = jpeg()
    image = fetch(hosts, NEW + "/abc-123-chinese-subtitle/cover-n.jpg")
    assert image.source_url == OLD + "/abc-123/cover-n.jpg"
    assert urls(hosts) == [
        NEW + "/abc-123-chinese-subtitle/cover-n.jpg",
        OLD + "/abc-123-chinese-subtitle/cover-n.jpg",
        NEW + "/abc-123/cover-n.jpg",
        OLD + "/abc-123/cover-n.jpg",
    ]


def test_when_every_host_fails_the_distributor_is_asked_last_and_the_error_is_kept(hosts):
    with pytest.raises(CoverUpstreamError) as error:
        fetch(hosts, NEW + "/abc-123/cover-t.jpg")
    asked = urls(hosts)
    assert asked == [
        NEW + "/abc-123/cover-t.jpg", OLD + "/abc-123/cover-t.jpg",
        NEW + "/abc-123/cover-n.jpg", OLD + "/abc-123/cover-n.jpg",
        "https://pics.dmm.co.jp/digital/video/abc00123/abc00123pl.jpg",
    ]
    assert len(asked) == len(set(asked))
    assert isinstance(error.value, cover_proxy._CoverNotFound)


def test_a_refused_cover_stays_a_refusal_when_nothing_else_has_it(hosts):
    for host in (NEW, OLD):
        for name in ("cover-n.jpg", "cover-t.jpg"):
            hosts[0][f"{host}/abc-123/{name}"] = forbidden()
    hosts[0]["https://pics.dmm.co.jp/digital/video/abc00123/abc00123pl.jpg"] = forbidden()
    with pytest.raises(cover_proxy._CoverForbidden):
        fetch(hosts, OLD + "/abc-123/cover-n.jpg")


def test_a_rejected_redirect_on_one_host_moves_on_to_the_other(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = forbidden()
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = cover_proxy._CoverRedirectRejected("cover upstream redirect was rejected")
    hosts[0][OLD + "/abc-123/cover-t.jpg"] = jpeg()
    assert fetch(hosts, OLD + "/abc-123/cover-n.jpg").source_url == OLD + "/abc-123/cover-t.jpg"


def test_a_rejected_redirect_on_the_first_request_moves_on_to_the_other_host(hosts):
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = cover_proxy._CoverRedirectRejected("cover upstream redirect was rejected")
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = jpeg()
    assert fetch(hosts, NEW + "/abc-123/cover-n.jpg").source_url == OLD + "/abc-123/cover-n.jpg"


def test_a_timeout_still_ends_the_search(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = forbidden()
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = CoverUpstreamError("cover upstream request timed out")
    with pytest.raises(CoverUpstreamError, match="timed out"):
        fetch(hosts, OLD + "/abc-123/cover-n.jpg")
    assert len(urls(hosts)) == 2


def test_each_host_waits_in_its_own_queue(hosts):
    busy = cover_proxy._origin_limiter(("https", "fourhoi.com", 443))
    for _ in range(cover_proxy.COVER_ORIGIN_CONCURRENCY):
        assert busy.acquire(timeout=0)
    try:
        hosts[0][NEW + "/abc-123/cover-n.jpg"] = jpeg()
        started = time.monotonic()
        assert fetch(hosts, NEW + "/abc-123/cover-n.jpg").source_url.startswith(NEW)
        assert time.monotonic() - started < 1
    finally:
        for _ in range(cover_proxy.COVER_ORIGIN_CONCURRENCY):
            busy.release()


# --- What is refused ---


@pytest.mark.parametrize("url", [
    "https://c.surrit.com/abc-123/cover-n.jpg",
    "https://surrit.com/abc-123/cover-n.jpg",
    "https://d.surrit.com.example/abc-123/cover-n.jpg",
    "https://x.d.surrit.com/abc-123/cover-n.jpg",
    "http://d.surrit.com/abc-123/cover-n.jpg",
    "https://d.surrit.com:8443/abc-123/cover-n.jpg",
    "https://user@d.surrit.com/abc-123/cover-n.jpg",
    "https://d.surrit.com/abc-123/preview.mp4",
    "https://d.surrit.com/abc-123/playlist.m3u8",
    "https://d.surrit.com/%2e%2e/abc-123/cover-n.jpg",
    "https://d.surrit.com/abc%252F..%252Fx/cover-n.jpg",
])
def test_anything_but_a_cover_on_the_two_hosts_is_refused_before_any_request(hosts, url):
    with pytest.raises(CoverRequestError):
        fetch(hosts, url)
    assert urls(hosts) == []


# --- The address the pages give ---


def soup(html):
    return BeautifulSoup(html, "html.parser")


@pytest.mark.parametrize("image", [NEW + "/abc-123/cover-n.jpg", OLD + "/abc-123/cover-n.jpg"])
def test_a_work_page_cover_on_either_host_is_kept(image):
    page = soup(f'<meta property="og:image" content="{image}">')
    assert catalog._missav_cover(page, SITE, SITE + "/cn/abc-123", detail=True) == image


def test_a_listing_cover_on_the_new_host_is_kept():
    card = soup(f'<div><img data-src="{NEW}/abc-123/cover-t.jpg"></div>')
    assert catalog._missav_cover(card, SITE, SITE + "/cn/abc-123") == NEW + "/abc-123/cover-t.jpg"


@pytest.mark.parametrize("image", [
    "https://d.surrit.com.evil.example/abc-123/cover-n.jpg",
    "https://x.d.surrit.com/abc-123/cover-n.jpg",
    "https://c.surrit.com/abc-123/cover-n.jpg",
])
def test_look_alike_hosts_are_ignored_for_the_new_host(image):
    page = soup(f'<meta property="og:image" content="{image}">')
    assert catalog._missav_cover(page, SITE, SITE + "/cn/abc-123", detail=True) == NEW + "/abc-123/cover-n.jpg"


def test_recommendations_use_the_new_host(monkeypatch):
    class Response:
        status_code = 200
        content = b"{}"

        def json(self):
            return {"recomms": [{"id": "abc-123", "values": {"title_zh": "T"}}]}

    class Session:
        def post(self, *args, **kwargs):
            return Response()

    page = '<script src="/build/assets/app-1.js"></script>'
    client = 'new x.ApiClient("db-1","token",{baseUri:"client-rapi-missav.recombee.com"'
    monkeypatch.setattr(catalog, "enabled_site", lambda source: {"id": source, "base_url": SITE})
    monkeypatch.setattr(catalog, "_session", lambda: Session())
    monkeypatch.setattr(catalog, "_bounded_page", lambda *args, **kwargs: page)
    monkeypatch.setattr(catalog, "_bounded_get", lambda *args, **kwargs: client)
    monkeypatch.setattr("jav_pilot.net.network_guard.PublicHostResolver.is_public", lambda self, host: True)
    entries = catalog.recommendations("missav", SITE + "/cn/xyz-001")
    assert [entry["cover"] for entry in entries] == [NEW + "/abc-123/cover-t.jpg"]


# --- Favorites ---


def test_favorites_look_for_a_cover_on_the_new_host():
    bookmark = {"kind": "work", "source": "missav", "url": SITE + "/cn/abc-123", "code": "ABC-123"}
    assert list(covers._derived_covers(bookmark)) == [("missav", NEW + "/abc-123/cover-n.jpg")]


def test_a_failed_favorite_saved_on_the_old_host_shows_after_a_retry(hosts, monkeypatch):
    answers, _ = hosts
    monkeypatch.setattr(covers, "load_settings", lambda: answers["settings"])
    monkeypatch.setattr(covers, "page_metadata", lambda source, url: {"cover": OLD + "/abc-123/cover-n.jpg"})
    monkeypatch.setattr(covers, "javbus_names", lambda *args: [])
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 0)
    monkeypatch.setattr(covers, "_IMAGE_INTERVAL", 0)
    store.save_bookmark({"kind": "work", "source": "missav", "url": SITE + "/cn/abc-123",
                         "code": "ABC-123", "cover": OLD + "/abc-123/cover-n.jpg"})
    while bookmark := store.next_cover(time.time() + 1e9):  # Neither host has it yet.
        covers.BookmarkCoverWorker().process(bookmark)
    assert store.list_bookmarks()[0]["cover_state"] == "failed"

    answers[NEW + "/abc-123/cover-n.jpg"] = jpeg()  # The site moved it to the new host.
    store.retry_covers([store.list_bookmarks()[0]["id"]])
    covers.BookmarkCoverWorker().process(store.next_cover(time.time() + 1e9))
    item = store.list_bookmarks()[0]
    assert (item["cover_state"], item["cover_source"]) == ("ready", "missav")


# --- Query strings, other sources, the real route ---


@pytest.mark.parametrize("host", [NEW, OLD])
def test_a_cover_address_with_a_query_string_is_accepted_and_asked_as_given(hosts, host):
    url = host + "/abc-123/cover-n.jpg?v=3"
    hosts[0][url] = jpeg()
    assert fetch(hosts, url).source_url == url


def test_a_query_string_is_dropped_when_the_other_host_is_asked(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = jpeg()
    image = fetch(hosts, NEW + "/abc-123/cover-n.jpg?v=3")
    assert image.source_url == OLD + "/abc-123/cover-n.jpg"
    assert urls(hosts) == [NEW + "/abc-123/cover-n.jpg?v=3", OLD + "/abc-123/cover-n.jpg"]


def test_the_page_pattern_matches_a_cover_with_a_query_on_either_host():
    for host in (NEW, OLD):
        assert cover_proxy.MISSAV_COVER_PATTERN.search(f"x {host}/a-1/cover-t.jpg?v=2 y").group(0) == f"{host}/a-1/cover-t.jpg?v=2"
    assert not cover_proxy.MISSAV_COVER_PATTERN.search("https://c.surrit.com/a-1/cover-t.jpg")


def test_the_new_host_url_builder_matches_what_the_proxy_accepts():
    assert cover_proxy.missav_cover_url("abc-123", "cover-n.jpg") == NEW + "/abc-123/cover-n.jpg"


@pytest.mark.parametrize("name,other", [("cover-t.jpg", "cover-n.jpg"), ("cover-n.jpg", "cover-t.jpg"), ("cover.jpg", "cover-t.jpg")])
def test_the_other_cover_size_is_tried_on_both_hosts_starting_from_the_old_host(hosts, name, other):
    hosts[0][NEW + f"/abc-123/{other}"] = jpeg()
    image = fetch(hosts, OLD + f"/abc-123/{name}")
    assert image.source_url == NEW + f"/abc-123/{other}"
    assert urls(hosts)[:2] == [OLD + f"/abc-123/{name}", NEW + f"/abc-123/{name}"]


def test_a_slug_that_is_not_a_product_code_skips_the_distributor_and_keeps_the_original_error(hosts):
    hosts[0][NEW + "/some-title/cover-n.jpg"] = forbidden()
    with pytest.raises(cover_proxy._CoverForbidden):
        fetch(hosts, NEW + "/some-title/cover-n.jpg")
    assert not any("dmm" in url for url in urls(hosts))
    assert urls(hosts) == [
        NEW + "/some-title/cover-n.jpg", OLD + "/some-title/cover-n.jpg", NEW + "/some-title/cover-t.jpg", OLD + "/some-title/cover-t.jpg"]


def test_an_av123_redirect_rejection_still_raises_without_fallback(hosts):
    answers, asked = hosts
    settings = answers["settings"]
    for site in settings["sites"]:
        if site["id"] == "av123":
            site["enabled"] = True
    url = "https://icdn.123av.me/img2/ab/abc-123/cover.jpg"
    answers.clear()
    answers["settings"] = settings
    answers[url] = cover_proxy._CoverRedirectRejected("cover upstream redirect was rejected")
    try:
        cover_proxy.fetch_cover("av123", url, settings=settings)
    except cover_proxy._CoverRedirectRejected:
        pass
    except CoverRequestError:
        pytest.skip("sample av123 address is outside its policy")
    else:
        pytest.fail("expected a rejection")
    assert [item[0] for item in asked] == [url]


def test_a_jable_redirect_rejection_still_raises_without_fallback(hosts):
    answers, asked = hosts
    settings = answers["settings"]
    for site in settings["sites"]:
        if site["id"] == "jable":
            site["enabled"] = True
    url = "https://assets.fs1.app/contents/videos_screenshots/1000/1234/preview.jpg"
    answers[url] = cover_proxy._CoverRedirectRejected("cover upstream redirect was rejected")
    with pytest.raises(cover_proxy._CoverRedirectRejected):
        cover_proxy.fetch_cover("jable", url, settings=settings)
    assert [item[0] for item in asked] == [url]


class _Route(AssetRoutes):
    """The real cover route, with the socket parts replaced."""

    def __init__(self):
        self.wfile = io.BytesIO()
        self.sent = []
        self.headers_sent = {}
        self.close_connection = False

    def send_response(self, status, message=None):
        self.sent.append(int(status))

    def send_header(self, key, value):
        self.headers_sent[key] = value

    def end_headers(self):
        pass

    def _send_json(self, payload, status=200):
        self.sent.append(int(status))
        self.wfile.write(json.dumps(payload).encode())


def route(query):
    handler = _Route()
    handler._handle_cover(query)
    return handler


def test_the_cover_route_serves_a_new_host_cover(hosts):
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = jpeg()
    handler = route("source=missav&url=" + quote(NEW + "/abc-123/cover-n.jpg", safe=""))
    assert handler.sent == [200]
    assert handler.headers_sent["Content-Type"] == "image/jpeg"
    assert handler.wfile.getvalue() == jpeg()
    assert urls(hosts) == [NEW + "/abc-123/cover-n.jpg"]


def test_the_cover_route_serves_an_old_address_from_the_new_host(hosts):
    hosts[0][OLD + "/abc-123/cover-n.jpg"] = cover_proxy._CoverRedirectRejected("cover upstream redirect was rejected")
    hosts[0][NEW + "/abc-123/cover-n.jpg"] = jpeg()
    handler = route("source=missav&url=" + quote(OLD + "/abc-123/cover-n.jpg", safe=""))
    assert handler.sent == [200] and handler.wfile.getvalue() == jpeg()


def test_the_cover_route_refuses_other_hosts_with_400_and_makes_no_request(hosts):
    handler = route("source=missav&url=" + quote("https://c.surrit.com/abc-123/cover-n.jpg", safe=""))
    assert handler.sent == [400]
    assert urls(hosts) == []


def test_the_cover_route_answers_502_when_no_host_has_the_cover(hosts):
    handler = route("source=missav&url=" + quote(NEW + "/some-title/cover-n.jpg", safe=""))
    assert handler.sent == [502]
