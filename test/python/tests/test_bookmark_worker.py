"""The background threads: a slow site delays only itself, and no site is asked too often."""
import io
import sqlite3
import threading
import time
from types import SimpleNamespace

import pytest
from PIL import Image

from jav_pilot.api.routes import watching as routes
from jav_pilot.config.settings import load_settings
from jav_pilot.watching import covers, store
from jav_pilot.web_download.providers import WebDownloadProviderError

TIMEOUT = WebDownloadProviderError("slow", code="timeout")
GONE = WebDownloadProviderError("gone", code="not_found")


class Timeout(Exception):
    """Named like the error of the HTTP client, which the provider passes on as it is."""


def picture():
    output = io.BytesIO()
    Image.new("RGB", (640, 400), "navy").save(output, format="PNG")
    return output.getvalue()


class Web:
    """Sites that answer as told and record when each request ran."""

    def __init__(self):
        self.lock = threading.Lock()
        self.image, self.settings = picture(), load_settings()
        self.pages, self.javbus = {}, {}
        self.page_seconds = self.image_seconds = 0.0
        self.page_spans, self.image_spans, self.codes = [], [], []
        self.gates, self.entered = {}, threading.Event()

    def span(self, spans, key, seconds):
        started = time.monotonic()
        time.sleep(seconds)
        with self.lock:
            spans.append((key, started, time.monotonic()))

    def fetch_cover(self, source, url, *, settings):
        self.span(self.image_spans, (source, url), self.image_seconds)
        return SimpleNamespace(body=self.image)

    def page_metadata(self, source, url):
        if gate := self.gates.get(url):
            self.entered.set()
            gate.wait(20)
        self.span(self.page_spans, (source, url), self.page_seconds)
        result = self.pages.get(url, {"cover": f"https://assets.fs1.app{url[-9:]}a.jpg"})
        if isinstance(result, Exception):
            raise result
        return {"cover": "", "title": "", "actresses": [], **result}

    def javbus_names(self, code, settings, indexers):
        self.codes.append(code)
        return self.javbus.get(code, [])


@pytest.fixture
def web(tmp_path, monkeypatch):
    for name in ("JAV_PILOT_APP_CONFIG_PATH", "JAV_PILOT_SETTINGS_PATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("JAV_PILOT_DATA_DIR", str(tmp_path))
    state = Web()
    for name in ("fetch_cover", "page_metadata", "javbus_names"):
        monkeypatch.setattr(covers, name, getattr(state, name))
    monkeypatch.setattr(covers, "load_settings", lambda: state.settings)
    for name in ("_PAGE_INTERVAL", "_IMAGE_INTERVAL", "_CAST_INTERVAL"):
        monkeypatch.setattr(covers, name, 0)
    yield state
    for gate in state.gates.values():
        gate.set()


@pytest.fixture
def worker(web):
    worker = covers.BookmarkCoverWorker()
    yield worker
    for gate in web.gates.values():
        gate.set()
    worker.stop(timeout=10)


def jable(number):
    code = f"ABC-{number:03d}"
    return store.save_bookmark({"kind": "work", "source": "jable", "url": f"https://fs1.app/videos/{code.lower()}/", "code": code, "title": code})


def missav(number):
    code = f"XYZ-{number:03d}"
    return store.save_bookmark({"kind": "work", "source": "missav", "url": f"https://missav.ai/cn/{code.lower()}", "code": code, "title": code})


def url(number):
    return f"https://fs1.app/videos/abc-{number:03d}/"


def items(source=None):
    return [item for item in store.list_bookmarks() if source in (None, item["source"])]


def row(number, table="bookmark_covers"):
    with store.connection() as db:
        return db.execute(f"SELECT q.state, q.attempts, q.next_at - ? FROM {table} q JOIN bookmarks b ON b.id = q.bookmark_id WHERE b.url = ?",
                          (time.time(), url(number))).fetchone()


def wait_until(check, seconds=10):
    deadline = time.monotonic() + seconds
    while not check():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def ready(source=None):
    return all(item["cover_state"] == "ready" for item in items(source))


def cover(worker):
    worker.process(store.next_cover(time.time() + 1e9))


def name(worker):
    worker.process_cast(store.next_cast(time.time() + 1e9))


# --- A slow site delays only itself ---


def test_a_hanging_name_page_does_not_delay_covers(web, worker):
    for number in range(5):
        missav(number)
        web.gates[f"https://missav.ai/cn/xyz-{number:03d}"] = threading.Event()
    worker.start()
    assert web.entered.wait(10)
    wait_until(ready)
    assert not web.page_spans


def test_missav_covers_arrive_while_jable_waits_for_its_next_page(web, worker, monkeypatch):
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 30)
    for number in range(3):
        web.javbus[f"ABC-{number:03d}"] = web.javbus[f"XYZ-{number:03d}"] = ["佐藤花子"]
        missav(number)
        jable(number)  # Newer, so each of these comes first.
    worker.start()
    wait_until(lambda: ready("missav") and len(web.image_spans) == 4)
    time.sleep(0.2)
    assert [item["cover_state"] for item in items("jable")].count("ready") == 1
    keys = [key for key, *_ in web.image_spans]
    assert len(keys) == len(set(keys)) and len(web.page_spans) == 1


def test_only_one_page_of_a_site_at_a_time_with_the_gap_between_them(web, worker, monkeypatch):
    """Cover pages and name pages of one site share the gap."""
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 0.3)
    web.page_seconds = 0.05
    for number in range(3):
        web.pages[url(number)] = {"cover": f"https://assets.fs1.app/{number}.jpg", "actresses": ["佐藤花子"]}
        jable(number)
    worker.start()
    wait_until(lambda: ready() and all(item["cast_state"] == "ready" for item in items()))
    spans = sorted((start, end) for _, start, end in web.page_spans)
    assert len(spans) == 6
    assert all(following[0] - previous[1] >= 0.29 for previous, following in zip(spans, spans[1:]))


def test_a_name_page_that_is_open_keeps_a_cover_page_of_the_same_site_waiting(web, worker):
    first, second = jable(1), jable(2)
    web.gates[url(1)] = threading.Event()
    opened = threading.Thread(target=worker._open_page, args=("jable", url(1), first), kwargs={"for_name": True})
    opened.start()
    assert web.entered.wait(10)
    other = threading.Thread(target=worker._open_page, args=("jable", url(2), second))
    other.start()
    time.sleep(0.3)
    assert web.page_spans == []  # The second one has not been asked for yet.
    web.gates[url(1)].set()
    opened.join(10)
    other.join(10)
    assert len(web.page_spans) == 2
    (_, _, first_end), (_, second_start, _) = sorted(web.page_spans, key=lambda span: span[1])
    assert second_start >= first_end


def test_the_worker_asks_for_one_image_at_a_time(web, worker):
    web.image_seconds = 0.05
    for number in range(4):
        missav(number)
        jable(number)
    worker.start()
    wait_until(ready)
    spans = sorted((start, end) for _, start, end in web.image_spans)
    assert len(spans) == 8 and all(following[0] >= previous[1] for previous, following in zip(spans, spans[1:]))


def test_an_open_page_does_not_make_the_image_thread_poll(web, worker, monkeypatch):
    jable(1)
    web.javbus["ABC-001"] = ["佐藤花子"]
    web.gates[url(1)] = threading.Event()
    asked, next_cover = [], store.next_cover
    monkeypatch.setattr(store, "next_cover", lambda *args: asked.append(args) or next_cover(*args))
    worker.start()
    assert web.entered.wait(10)
    time.sleep(0.3)
    before = len(asked)
    time.sleep(0.7)
    assert len(asked) == before <= 3
    web.gates[url(1)].set()
    wait_until(ready)


# --- Sites that do not answer ---


@pytest.mark.parametrize("error", [TIMEOUT, Timeout("curl: (28)"), OSError("Operation timed out after 30001 ms")])
def test_two_silent_pages_pause_the_site_for_covers_and_names_but_not_images(web, worker, error):
    for number in range(4):
        web.pages[url(number)] = error
        jable(number)
    cover(worker)
    assert "jable" not in worker._pauses
    cover(worker)
    assert "jable" in worker._pauses and len(web.page_spans) == 2
    name(worker)
    cover(worker)
    assert len(web.page_spans) == 2
    assert store.next_cast(time.time() + 1e9)["attempts"] == 0
    # The first one used an attempt; the one that started the pause and the ones after it did not.
    assert sorted(row(number)[1] for number in range(4)) == [0, 0, 0, 1]
    store.save_bookmark({"kind": "work", "source": "jable", "url": url(9), "code": "ABC-009", "cover": "https://assets.fs1.app/9.jpg"})
    cover(worker)
    assert row(9)[0] == "ready" and len(web.page_spans) == 2


def test_one_work_that_never_answers_does_not_pause_the_site(web, worker):
    web.pages[url(1)] = TIMEOUT
    jable(1)
    for _ in range(3):
        cover(worker)
    assert not worker._pauses and row(1)[1] == 3


def test_an_answer_in_between_starts_the_count_again_and_busy_says_nothing(web, worker):
    results = [TIMEOUT, GONE, TIMEOUT, WebDownloadProviderError("busy", code="busy")]
    for number, result in enumerate(results):
        web.pages[url(number)] = result
        jable(number)
        worker.process(store.next_cover(time.time()))
    assert not worker._pauses and len(worker._timeouts["jable"]) == 1
    assert row(3)[1] == 0 and 60 < row(3)[2] <= covers._BUSY_DELAY


def test_a_site_still_silent_after_its_pause_is_paused_longer_and_recovers(web, worker, monkeypatch):
    for number in range(3):
        web.pages[url(number)] = TIMEOUT
        jable(number)
    cover(worker)
    cover(worker)
    assert worker._pauses["jable"][1] == covers._SITE_PAUSE
    worker._pauses["jable"] = (0.0, covers._SITE_PAUSE)  # The pause is over.
    cover(worker)
    assert len(web.page_spans) == 3 and worker._pauses["jable"][1] == 2 * covers._SITE_PAUSE
    worker._pauses["jable"] = (0.0, covers._SITE_PAUSE)
    web.pages.clear()
    cover(worker)
    assert not worker._pauses and not worker._timeouts


# --- Retry ---


def test_retry_returns_at_once_and_an_older_page_cannot_pause_the_site_again(web, worker):
    web.pages[url(1)] = WebDownloadProviderError("blocked", code="challenge_active")
    web.gates[url(1)] = threading.Event()
    jable(1)
    running = threading.Thread(target=cover, args=(worker,))
    running.start()
    assert web.entered.wait(10)
    started = time.monotonic()
    worker.lift_pauses()
    assert time.monotonic() - started < 1
    store.retry_covers()
    web.gates[url(1)].set()
    running.join(10)
    assert not worker._pauses and row(1)[:2] == ("pending", 0) and row(1)[2] <= 0


def test_a_timeout_from_before_the_retry_does_not_count_after_it(web, worker):
    web.pages[url(1)] = TIMEOUT
    web.gates[url(1)] = threading.Event()
    jable(1)
    running = threading.Thread(target=cover, args=(worker,))
    running.start()
    assert web.entered.wait(10)
    worker.lift_pauses()
    web.gates[url(1)].set()
    running.join(10)
    assert len(web.page_spans) == 1 and not worker._timeouts


@pytest.mark.parametrize(("action", "casts"), [("retry_covers", False), ("retry_actresses", True)])
def test_retry_route_lifts_pauses_before_it_queues_and_wakes(web, monkeypatch, action, casts):
    calls = []
    monkeypatch.setattr(routes, "lift_bookmark_lookup_pauses", lambda *, casts=False: calls.append(("lift", casts)))
    monkeypatch.setattr(store, "retry_covers", lambda ids: calls.append("queue"))
    monkeypatch.setattr(store, "retry_casts", lambda ids: calls.append("queue"))
    monkeypatch.setattr(routes, "wake_bookmark_cover_worker", lambda: calls.append("wake"))
    handler = routes.WatchingRoutes.__new__(routes.WatchingRoutes)
    handler._read_json_body = lambda max_bytes: {"action": action}
    handler._send_json = lambda payload, status=200: None
    handler._handle_bookmark_action()
    assert calls == [("lift", casts), "queue", "wake"]


def test_retry_forgets_the_timeouts_counted_so_far(web, worker):
    for number in (1, 2):
        web.pages[url(number)] = TIMEOUT
        jable(number)
    cover(worker)
    assert len(worker._timeouts["jable"]) == 1
    worker.lift_pauses()
    cover(worker)
    assert not worker._pauses and len(worker._timeouts["jable"]) == 1


def test_a_page_job_is_released_and_images_are_woken_when_storage_fails(web, worker, monkeypatch):
    def broken(bookmark):
        raise sqlite3.OperationalError("disk I/O error")

    jable(1)
    job = covers._PageJob(store.next_cover(time.time()))
    worker._page_jobs[job.bookmark["id"]] = job
    monkeypatch.setattr(store, "is_queued_cover", broken)
    worker._wake_images.clear()
    with pytest.raises(sqlite3.OperationalError):
        worker._page_turn()
    assert not worker._page_jobs and worker._wake_images.is_set()


def test_javbus_is_asked_once_while_the_page_is_put_off(web, worker):
    jable(1)
    worker._pauses["jable"] = (time.monotonic() + 900, 900)
    name(worker)
    name(worker)
    assert web.codes == ["ABC-001"] and row(1, "bookmark_casts")[1] == 0
    worker.lift_pauses(casts=True)
    name(worker)
    assert web.codes == ["ABC-001"] * 2
    # A finished lookup counts as one check, and the next check asks again.
    name(worker)
    assert web.codes == ["ABC-001"] * 3


@pytest.mark.parametrize("change", [
    lambda item: store.remove_bookmark(item["id"]),
    lambda item: store.retry_covers([item["id"]]),
])
def test_a_favorite_changed_while_it_was_queued_opens_no_page(web, worker, change):
    jable(1)
    job = worker._find_image(store.next_cover(time.time()))
    time.sleep(0.01)
    change(items()[0])
    worker._find_on_page(job)
    assert web.page_spans == []


def test_names_leave_the_site_to_covers_for_about_as_long_as_those_need(web, worker, monkeypatch):
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 5)
    jable(1)
    bookmark = store.next_cover(time.time())
    for number in range(4):
        worker._page_jobs[str(number)] = covers._PageJob(bookmark)
    name(worker)
    assert web.page_spans == [] and row(1, "bookmark_casts")[:2] == ("pending", 0)
    assert 15 < row(1, "bookmark_casts")[2] <= 20


def test_only_a_javbus_request_makes_the_next_name_wait(web, worker, monkeypatch):
    monkeypatch.setattr(covers, "_CAST_INTERVAL", 60)
    worker._pauses["jable"] = (time.monotonic() + 900, 900)
    worker._javbus_empty.add("ABC-001")
    jable(1)
    name(worker)
    assert web.codes == [] and worker._cast_after == 0
    jable(2)
    name(worker)
    assert web.codes == ["ABC-002"] and worker._cast_after > time.monotonic() + 50


# --- Stop and storage ---


def test_stop_during_the_gap_is_quick_and_opens_no_other_page(web, worker, monkeypatch):
    monkeypatch.setattr(covers, "_PAGE_INTERVAL", 60)
    for number in range(3):
        jable(number)
    worker.start()
    wait_until(lambda: len(web.page_spans) == 1)
    time.sleep(0.2)
    started = time.monotonic()
    assert worker.stop(timeout=5) is True
    assert time.monotonic() - started < 2 and len(web.page_spans) == 1


def test_stuck_threads_share_one_deadline(web, worker):
    jable(1)
    missav(1)
    web.gates = {url(1): threading.Event(), "https://missav.ai/cn/xyz-001": threading.Event()}
    worker.start()
    wait_until(lambda: len(worker._open_sites) == 2)
    started = time.monotonic()
    assert worker.stop(timeout=0.5) is False
    assert time.monotonic() - started < 0.9


def test_a_storage_error_in_one_thread_does_not_stop_the_others(web, worker, monkeypatch):
    def broken(*args):
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(store, "next_cast", broken)
    missav(1)
    worker.start()
    wait_until(ready)
    assert all(thread.is_alive() for thread in worker._threads)


def test_a_cover_is_released_when_storage_fails_while_its_page_is_due(web, worker, monkeypatch):
    monkeypatch.setattr(covers, "_STORAGE_RETRY_SECONDS", 0.05)
    failures, is_queued_cover = [1, 2], store.is_queued_cover

    def flaky(bookmark):
        if failures:
            failures.pop()
            raise sqlite3.OperationalError("disk I/O error")
        return is_queued_cover(bookmark)

    monkeypatch.setattr(store, "is_queued_cover", flaky)
    jable(1)
    worker.start()
    wait_until(ready)
    wait_until(lambda: not worker._page_jobs)
    assert not failures


def test_old_databases_are_completed_before_any_thread_reads(web, worker, monkeypatch):
    order, synchronize = [], store.synchronize_lookups
    monkeypatch.setattr(store, "synchronize_lookups", lambda: (time.sleep(0.2), synchronize(), order.append("ready")))
    for reader in ("next_cover", "next_cast"):
        monkeypatch.setattr(store, reader, lambda *args: order.append("read"))
    worker.start()
    wait_until(lambda: order.count("read") >= 2)
    assert order[0] == "ready" and order.count("ready") == 1
