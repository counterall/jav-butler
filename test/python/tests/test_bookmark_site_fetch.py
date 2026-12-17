"""The single shared browser: background lookups never take it, and sites only skip HTTP once they proved they need it."""
import contextlib
import json
import time

import pytest

from jav_pilot.net import site_fetch
from jav_pilot.net.challenges import is_challenge
from jav_pilot.net.http_client import FetchError
from jav_pilot.sites.diagnostic_worker import SiteDiagnosticScheduler
from jav_pilot.watching import catalog
from jav_pilot.web_download import providers
from jav_pilot.web_download.providers import WebDownloadProviderError

ORIGIN = "https://missav.ws"
URL = ORIGIN + "/cn/abc-123"
PAGE = "<html><head><title>ABC-123</title></head><body><h1>ABC-123</h1></body></html>"
CHALLENGE = "<html><head><title>Just a moment...</title></head><body></body></html>"


@pytest.fixture(autouse=True)
def fresh_marks():
    site_fetch._BROWSER_ORIGINS.clear()
    yield
    site_fetch._BROWSER_ORIGINS.clear()


@pytest.fixture
def browser(monkeypatch):
    calls = []

    def fake(url, **kwargs):
        calls.append(url)
        return PAGE
    monkeypatch.setattr(site_fetch, "fetch_browser_text", fake)
    return calls


def http(result, calls=None):
    def fetch(url, **kwargs):
        if calls is not None:
            calls.append(url)
        if isinstance(result, Exception):
            raise result
        return result
    return fetch


def fetch(**kwargs):
    return site_fetch.fetch_site_text(URL, timeout=30, max_bytes=1_000_000, **kwargs)


def warm(seconds=600):
    site_fetch._BROWSER_ORIGINS[ORIGIN] = time.monotonic() + seconds


def test_the_challenge_page_used_here_is_recognised():
    assert is_challenge(CHALLENGE)
    assert not is_challenge(PAGE)


# --- Marking a site for the browser ---


@pytest.mark.parametrize("blocked", [FetchError("HTTP 403"), FetchError("HTTP 503"), CHALLENGE])
def test_a_site_is_marked_after_http_was_blocked_and_the_browser_got_through(browser, blocked):
    assert fetch(http_fetch=http(blocked)) == PAGE
    assert browser == [URL]
    assert site_fetch._BROWSER_ORIGINS[ORIGIN] > time.monotonic() + 590


def test_a_plain_page_marks_nothing(browser):
    assert fetch(http_fetch=http(PAGE)) == PAGE
    assert browser == []
    assert ORIGIN not in site_fetch._BROWSER_ORIGINS


def test_a_marked_site_goes_to_the_browser_without_extending_the_mark(browser):
    warm(100)
    expiry = site_fetch._BROWSER_ORIGINS[ORIGIN]
    asked = []
    for _ in range(3):
        assert fetch(http_fetch=http(PAGE, asked)) == PAGE
    assert asked == []
    assert browser == [URL] * 3
    assert site_fetch._BROWSER_ORIGINS[ORIGIN] == expiry  # It runs out; it is not kept warm by use.


def test_an_expired_mark_tries_http_first(browser):
    warm(-1)
    assert fetch(http_fetch=http(PAGE)) == PAGE
    assert browser == []


def test_a_failed_browser_marks_nothing(monkeypatch):
    def refused(url, **kwargs):
        raise FetchError("browser verification timed out")
    monkeypatch.setattr(site_fetch, "fetch_browser_text", refused)
    with pytest.raises(FetchError):
        fetch(http_fetch=http(FetchError("HTTP 403")))
    assert ORIGIN not in site_fetch._BROWSER_ORIGINS


def test_other_http_errors_do_not_reach_the_browser(browser):
    with pytest.raises(FetchError, match="HTTP 429"):
        fetch(http_fetch=http(FetchError("HTTP 429")))
    assert browser == []


def test_posts_never_reach_the_browser(browser):
    warm()
    asked = []
    assert fetch(data=b"x=1", http_fetch=http(PAGE, asked)) == PAGE
    assert asked == [URL]
    for blocked in (FetchError("HTTP 403"), CHALLENGE):
        with pytest.raises(FetchError):
            fetch(data=b"x=1", http_fetch=http(blocked))
    assert browser == []


# --- Background lookups ---


def test_background_lookups_use_http_even_on_a_marked_site(browser):
    warm()
    asked = []
    with site_fetch.without_browser():
        assert fetch(http_fetch=http(PAGE, asked)) == PAGE
    assert asked == [URL]
    assert browser == []
    assert ORIGIN not in site_fetch._BROWSER_ORIGINS  # HTTP works again, so people skip the browser too.


@pytest.mark.parametrize("blocked", [FetchError("HTTP 403"), FetchError("HTTP 503"), CHALLENGE])
def test_a_blocked_background_lookup_reports_a_challenge_and_leaves_the_browser_alone(browser, blocked):
    with site_fetch.without_browser(), pytest.raises(FetchError, match="challenge"):
        fetch(http_fetch=http(blocked))
    assert browser == []
    assert ORIGIN not in site_fetch._BROWSER_ORIGINS


def test_the_background_switch_ends_with_its_block(browser):
    with site_fetch.without_browser():
        pass
    assert fetch(http_fetch=http(FetchError("HTTP 403"))) == PAGE
    assert browser == [URL]


def test_the_background_switch_is_reset_after_an_error(browser):
    with contextlib.suppress(RuntimeError), site_fetch.without_browser():
        raise RuntimeError
    assert not site_fetch._WITHOUT_BROWSER.get()


# --- The browser process itself ---


class FakeProcess:
    pid = 4242
    returncode = 0

    def __init__(self, *args, **kwargs):
        pass

    def communicate(self, request, timeout):
        assert json.loads(request)["url"] == URL
        return json.dumps({"html": PAGE}), ""

    def poll(self):
        return 0

    def wait(self):
        return 0


def test_a_browser_fetch_frees_its_slot_and_marks_nothing(monkeypatch):
    monkeypatch.setattr(site_fetch.subprocess, "Popen", FakeProcess)
    monkeypatch.setattr(site_fetch.os, "killpg", lambda pid, sig: None)
    html = site_fetch.fetch_browser_text(URL, timeout=10, max_bytes=1_000_000, allowed_origins=(ORIGIN,))
    assert html == PAGE
    assert ORIGIN not in site_fetch._BROWSER_ORIGINS
    assert site_fetch.BROWSER_SLOTS.acquire(timeout=0)
    site_fetch.BROWSER_SLOTS.release()


# --- The real lookup chain with a site that refuses plain HTTP ---


class Refused:
    status_code = 403
    url = URL
    content = b"blocked"


class RefusingSession:
    def __init__(self):
        self.asked = []

    def get(self, url, **kwargs):
        self.asked.append(url)
        return Refused()


@pytest.fixture
def refusing_site(monkeypatch):
    session = RefusingSession()
    monkeypatch.setattr(catalog, "enabled_site", lambda source: {"id": source, "base_url": ORIGIN})
    monkeypatch.setattr(catalog, "_session", lambda: session)
    monkeypatch.setattr(providers, "_require_allowed_public_host",
                        lambda url, allowed, message: "missav.ws")
    return session


def test_favorite_lookups_pause_on_a_challenge_without_taking_the_browser(refusing_site, browser):
    with pytest.raises(WebDownloadProviderError) as error:
        catalog.page_metadata("missav", URL)
    assert error.value.code == "challenge_active"  # The worker pauses the site; it is not a timeout or "busy".
    assert refusing_site.asked == [URL]
    assert browser == []
    assert site_fetch.BROWSER_SLOTS.acquire(timeout=0)
    site_fetch.BROWSER_SLOTS.release()


def test_favorite_lookups_ignore_a_mark_left_by_people(refusing_site, browser):
    warm()
    with pytest.raises(WebDownloadProviderError) as error:
        catalog.page_metadata("missav", URL)
    assert error.value.code == "challenge_active"
    assert browser == []


def test_opening_a_work_still_gets_through_the_browser(refusing_site, browser):
    with contextlib.suppress(WebDownloadProviderError):  # The made-up page is not a full work page.
        catalog.describe("missav", URL)
    assert browser == [URL]
    assert ORIGIN in site_fetch._BROWSER_ORIGINS


# --- Automatic site checks ---


class Outcome:
    next_delay_seconds = 900.0


class Service:
    def __init__(self, seen):
        self.seen = seen

    def probe_automatic(self, site, **kwargs):
        self.seen.append((site, site_fetch._WITHOUT_BROWSER.get()))
        return Outcome()


def test_automatic_site_checks_do_not_use_the_browser():
    seen = []
    clock = [0.0]
    scheduler = SiteDiagnosticScheduler(lambda: Service(seen), sites=("missav",), monotonic=lambda: clock[0])
    clock[0] = 10_000.0
    assert scheduler.run_due() == ("missav",)
    assert seen == [("missav", True)]
    assert not site_fetch._WITHOUT_BROWSER.get()


# --- Background lookups beside people, and the worker ---


def test_a_background_lookup_does_not_block_a_person_who_needs_the_browser(monkeypatch):
    import threading

    asked_http = threading.Event()
    release = threading.Event()
    browsed = []

    def slow_http(url, **kwargs):
        asked_http.set()
        assert release.wait(10)
        raise FetchError("HTTP 403")

    monkeypatch.setattr(site_fetch, "fetch_browser_text", lambda url, **kw: browsed.append(url) or PAGE)
    outcome = []

    def background():
        try:
            with site_fetch.without_browser():
                fetch(http_fetch=slow_http)
        except FetchError as exc:
            outcome.append(str(exc))

    thread = threading.Thread(target=background)
    thread.start()
    assert asked_http.wait(10)
    try:
        assert fetch(http_fetch=http(FetchError("HTTP 403"))) == PAGE  # A person, while the lookup is in flight.
        assert site_fetch.BROWSER_SLOTS.acquire(timeout=0)
        site_fetch.BROWSER_SLOTS.release()
    finally:
        release.set()
        thread.join(10)
    assert browsed == [URL]  # Only the person's fetch; the context switch did not leak across threads.
    assert outcome and "challenge" in outcome[0]


def test_the_cover_worker_pauses_a_site_that_challenges_with_the_real_chain(refusing_site, browser):
    from jav_pilot.watching import covers

    worker = covers.BookmarkCoverWorker()
    bookmark = {"id": "b1", "source": "missav", "attempts": 0, "created_at": 1}
    with pytest.raises(covers._Later) as later:
        worker._open_page("missav", URL, bookmark)
    assert later.value.delay >= covers._SITE_PAUSE
    assert worker._pause_left("missav") > 0
    with pytest.raises(covers._Later):  # Paused: no further request goes out.
        worker._open_page("missav", URL, bookmark)
    assert refusing_site.asked == [URL]
    assert browser == []
    assert site_fetch.BROWSER_SLOTS.acquire(timeout=0)
    site_fetch.BROWSER_SLOTS.release()
