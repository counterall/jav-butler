"""Background lookups: every bookmark keeps a small copy of its cover and its actresses' names.

Three threads share the work, so a slow site only delays what needs that site:
images, covers that are only named on their work page, and actress names.

Images are requested only through the cover proxy's allowlists, and pages only
from the configured origin of an enabled site.
"""
from __future__ import annotations

import io
import math
import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from ..config.settings import load_settings
from ..core.migrations import MigrationError
from ..core.observability import emit_json_log
from ..media_metadata.sources import MediaMetadataSourceError
from ..search.cover_proxy import CoverProxyError, fetch_cover, missav_cover_url
from ..web_download.providers import WebDownloadProviderError
from . import store
from .av123 import artwork_url
from .casts import PAGE_SITES, clean_names, javbus_indexers, javbus_names, page_shows
from .catalog import PROVIDERS, page_metadata

_RETRY_DELAYS = (60.0, 600.0, 3_600.0, 21_600.0)
# A rate limit can look like a missing image, so "missing" is checked more than once.
_MISSING_CHECKS = 3
_DISABLED_SITE_DELAY = 3_600.0
_BUSY_DELAY = 120.0
_SITE_PAUSE = 900.0
_MAX_SITE_PAUSE = 21_600.0
_PAGE_INTERVAL = 5.0
_CAST_INTERVAL = 3.0
# One work can fail by itself; several in a row mean that the site does not answer.
_JAVBUS_FAILURES = 3
_PAGE_TIMEOUTS = 2
_JAVBUS = "javbus"
_IMAGE_INTERVAL = 0.3
_IDLE_SECONDS = 300.0
_STORAGE_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class _Cover:
    jpeg: bytes
    source: str
    url: str


@dataclass
class _PageJob:
    """A cover whose known addresses did not work, so that its page has to tell."""

    bookmark: dict
    tried: set[tuple[str, str]] = field(default_factory=set)
    exhausted: bool = True


class _Later(Exception):
    """Try again after ``delay`` seconds, without counting it as a failed attempt."""

    def __init__(self, delay: float) -> None:
        super().__init__(delay)
        self.delay = delay


def thumbnail(data: bytes) -> bytes:
    try:
        with Image.open(io.BytesIO(data)) as original:
            # The header alone has been read so far; nothing large is decoded.
            if original.width * original.height > 24_000_000 or min(original.size) < 32:
                raise ValueError("Cover size is not supported")
            image = ImageOps.exif_transpose(original)
            image.thumbnail((480, 480))
            output = io.BytesIO()
            image.convert("RGB").save(output, format="JPEG", quality=80)
            return output.getvalue()
    except (OSError, SyntaxError, Image.DecompressionBombError) as exc:
        raise ValueError("Cover image is invalid") from exc


def _is_timeout(exc: Exception) -> bool:
    if isinstance(exc, WebDownloadProviderError):
        return exc.code == "timeout"
    # The HTTP client reports its own error types, which the provider does not convert.
    return "timeout" in type(exc).__name__.lower() or "timed out" in str(exc).lower()


def _derived_covers(bookmark: dict) -> Iterator[tuple[str, str]]:
    """Covers these sites publish under an address made from the work's code."""
    slug = urlsplit(bookmark["url"]).path.rstrip("/").rsplit("/", 1)[-1].lower()
    if bookmark["kind"] == "detail":
        slug = bookmark["code"].lower()
        if not slug or not slug.isascii() or any(not (char.isalnum() or char in "-_") for char in slug):
            return
    if bookmark["source"] in {"missav", ""}:
        # The proxy also tries the other image host, sizes, the original edition and the distributor.
        yield "missav", missav_cover_url(slug, "cover-n.jpg")
    if bookmark["source"] in {"av123", ""}:
        yield "av123", artwork_url(slug)


class BookmarkCoverWorker:
    """Asks for one image at a time, and for one page at a time of each site.

    The app has a single browser, so background pages can delay playback. That
    is why pages are spaced out and a site that does not answer is left alone.
    """

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake_images, self._wake_names = threading.Event(), threading.Event()
        self._threads = [
            threading.Thread(target=self._loop, args=(turn, wake), name=name, daemon=True)
            for name, turn, wake in (
                ("bookmark-images", self._image_turn, self._wake_images),
                ("bookmark-pages", self._page_turn, threading.Event()),
                ("bookmark-names", self._name_turn, self._wake_names),
            )
        ]
        self._synchronizing = threading.Lock()
        self._synchronized = False
        self._image_lock = threading.Lock()
        self._cast_after = 0.0
        # Guards everything below, and is never held during a request or a query.
        self._sites = threading.Condition()
        self._pauses: dict[str, tuple[float, float]] = {}
        self._page_after: dict[str, float] = {}
        self._open_sites: set[str] = set()
        self._timeouts: dict[str, set[str]] = {}
        self._page_jobs: dict[str, _PageJob] = {}
        self._retries = 0
        self._javbus_failed: set[str] = set()
        self._javbus_empty: set[str] = set()

    # --- Lifecycle ---

    def start(self) -> None:
        for thread in self._threads:
            thread.start()

    def wake(self) -> None:
        self._wake_images.set()
        self._wake_names.set()

    def lift_pauses(self, *, casts: bool = False) -> None:
        """Before an explicit retry: ask the sites it needs again."""
        with self._sites:
            self._retries += 1
            self._timeouts.clear()
            for source in (*PROVIDERS, *((_JAVBUS,) if casts else ())):
                self._pauses.pop(source, None)
            if casts:
                self._javbus_failed.clear()
                self._javbus_empty.clear()
            self._sites.notify_all()

    def stop(self, *, timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        self._stop.set()
        self.wake()
        with self._sites:
            self._sites.notify_all()
        for thread in self._threads:
            if thread.is_alive():
                thread.join(max(deadline - time.monotonic(), 0))
        return not any(thread.is_alive() for thread in self._threads)

    def _loop(self, turn: Callable[[], float], wake: threading.Event) -> None:
        """``turn`` does one piece of work and says how long nothing else is due."""
        while not self._stop.is_set():
            wake.clear()
            try:
                with self._synchronizing:
                    if not self._synchronized:
                        store.synchronize_lookups()
                        self._synchronized = True
                wake.wait(turn())
            except (OSError, sqlite3.Error, MigrationError):
                emit_json_log("bookmark_covers", "storage_unavailable", level="warning", error_code="storage_unavailable")
                self._stop.wait(_STORAGE_RETRY_SECONDS)

    @staticmethod
    def _idle(due: float | None) -> float:
        return _IDLE_SECONDS if due is None else min(max(due - time.time(), 0.1), _IDLE_SECONDS)

    def _image_turn(self) -> float:
        # Taken before the query: a page that finishes in between wakes this thread again.
        with self._sites:
            busy = list(self._page_jobs)
        bookmark = store.next_cover(time.time(), busy)
        if bookmark is None:
            return self._idle(store.next_cover_time(busy))
        if job := self._find_image(bookmark):
            with self._sites:
                self._page_jobs[bookmark["id"]] = job
                self._sites.notify_all()
        return 0

    def _page_turn(self) -> float:
        if job := self._next_page_job():
            try:
                self._find_on_page(job)
            finally:
                with self._sites:
                    self._page_jobs.pop(job.bookmark["id"], None)
                    self._sites.notify_all()
                self._wake_images.set()
        return 0

    def _name_turn(self) -> float:
        if (wait := self._cast_after - time.monotonic()) > 0:
            return wait
        bookmark = store.next_cast(time.time())
        if bookmark is None:
            return self._idle(store.next_cast_time())
        self.process_cast(bookmark)
        return 0

    # --- Sites ---

    def _site_delay(self, source: str) -> float:
        if source in self._open_sites:
            return math.inf
        return self._page_after.get(source, 0.0) - time.monotonic()

    def _pause_left(self, source: str) -> float:
        return self._pauses.get(source, (0.0, 0.0))[0] - time.monotonic()

    def _wait_for_site(self, delay: float) -> None:
        self._sites.wait(None if delay == math.inf else delay)

    def _pause(self, source: str, retries: int) -> _Later:
        """Leave a site alone, twice as long each time it has not recovered."""
        if retries != self._retries:
            return _Later(0)  # The user asked for a retry after this request started.
        length = min(max(self._pauses.get(source, (0.0, 0.0))[1] * 2, _SITE_PAUSE), _MAX_SITE_PAUSE)
        self._pauses[source] = (time.monotonic() + length, length)
        return _Later(length)

    def _next_page_job(self) -> _PageJob | None:
        """The newest cover whose site may be asked now, or is paused and only has to be put off."""
        with self._sites:
            while not self._stop.is_set():
                delay = math.inf
                for job in sorted(self._page_jobs.values(), key=lambda job: (job.bookmark["attempts"], -job.bookmark["created_at"])):
                    source = job.bookmark["source"]
                    wait = self._site_delay(source)
                    if wait <= 0 or self._pause_left(source) > 0:
                        return job
                    delay = min(delay, wait)
                self._wait_for_site(delay)
        return None

    def _open_page(self, source: str, url: str, bookmark: dict, *, for_name: bool = False) -> dict | None:
        """What a work page says, or ``None`` when the site has no such page."""
        with self._sites:
            while True:
                if self._stop.is_set():
                    raise _Later(0)
                if (left := self._pause_left(source)) > 0:
                    raise _Later(left)
                if for_name and (waiting := sum(job.bookmark["source"] == source for job in self._page_jobs.values())):
                    # Covers come first; this is about how long those found so far need.
                    raise _Later(max(waiting * _PAGE_INTERVAL, 1.0))
                if (delay := self._site_delay(source)) <= 0:
                    break
                self._wait_for_site(delay)
            self._open_sites.add(source)
            retries = self._retries
        try:
            page = page_metadata(source, url)
        except Exception as exc:
            if self._site_has_no_page(source, bookmark, exc, retries):
                return None
            raise
        finally:
            with self._sites:
                self._open_sites.discard(source)
                self._page_after[source] = time.monotonic() + _PAGE_INTERVAL
                self._sites.notify_all()
        self._site_answered(source)
        return page

    def _site_answered(self, source: str) -> None:
        with self._sites:
            self._pauses.pop(source, None)
            self._timeouts.pop(source, None)

    def _site_has_no_page(self, source: str, bookmark: dict, exc: Exception, retries: int) -> bool:
        """Learn from a failed page; raises ``_Later`` when the site should be left alone."""
        code = exc.code if isinstance(exc, WebDownloadProviderError) else ""
        if code == "busy":  # Our own browser is in use, which says nothing about the site.
            raise _Later(_BUSY_DELAY) from exc
        if code == "not_found":
            self._site_answered(source)
            return True
        with self._sites:
            if code in {"challenge_active", "rate_limited"}:
                raise self._pause(source, retries) from exc
            if _is_timeout(exc) and retries == self._retries:
                # Kept during the pause: if the site still does not answer, one more is enough.
                silent = self._timeouts.setdefault(source, set())
                silent.add(bookmark["id"])
                if len(silent) >= _PAGE_TIMEOUTS:
                    raise self._pause(source, retries) from exc
            elif code == "response_invalid":
                self._timeouts.pop(source, None)
        return False

    # --- Covers ---

    def process(self, bookmark: dict) -> None:
        if job := self._find_image(bookmark):
            self._find_on_page(job)

    def _find_image(self, bookmark: dict) -> _PageJob | None:
        """Try the addresses known without a page; returns what is left to do."""
        return self._settle(bookmark, lambda: self._known_image(bookmark))

    def _find_on_page(self, job: _PageJob) -> None:
        # It may have waited for long; a retry or removal meanwhile makes it obsolete.
        if store.is_queued_cover(job.bookmark):
            self._settle(job.bookmark, lambda: self._page_image(job))

    def _settle(self, bookmark: dict, find: Callable[[], _Cover | _PageJob | bool]) -> _PageJob | None:
        attempts = bookmark["attempts"]
        try:
            cover = find()
        except _Later as later:
            store.defer_cover(bookmark, next_at=time.time() + later.delay, attempts=attempts)
            return None
        except Exception as exc:  # noqa: BLE001 - one bad bookmark must not stop the others.
            emit_json_log("bookmark_covers", "cover_failed", level="warning", error_code=type(exc).__name__[:64])
            cover = False
        if isinstance(cover, _PageJob):
            return cover
        if isinstance(cover, _Cover):
            store.store_cover(bookmark, cover.jpeg, source=cover.source, cover=cover.url)
        elif attempts < (_MISSING_CHECKS - 1 if cover else len(_RETRY_DELAYS)):
            store.defer_cover(bookmark, next_at=time.time() + _RETRY_DELAYS[attempts], attempts=attempts + 1)
        else:
            store.fail_cover(bookmark)
        return None

    def _known_image(self, bookmark: dict) -> _Cover | _PageJob | bool:
        """The cover, ``False`` after a temporary problem or ``True`` when none exists."""
        settings = load_settings()
        enabled = [str(site["id"]) for site in settings["sites"] if site.get("enabled")]
        source = bookmark["source"]
        if source and source not in enabled:
            raise _Later(_DISABLED_SITE_DELAY)
        candidates: list[tuple[str, str]] = []
        if bookmark["cover"]:
            # Bookmarks saved by older versions did not record who serves the image;
            # every other site's allowlist rejects the address without requesting it.
            known = bookmark["cover_source"] or source
            candidates.extend((site, bookmark["cover"]) for site in ([known] if known else enabled))
        derived = list(_derived_covers(bookmark))
        usable = [item for item in derived if item[0] in enabled]
        candidates.extend(usable)
        job = _PageJob(bookmark)
        for candidate in candidates:
            if self._stop.is_set():
                raise _Later(0)
            if candidate in job.tried:
                continue
            job.tried.add(candidate)
            cover, permanent = self._fetch(*candidate, settings)
            if cover:
                return cover
            job.exhausted = job.exhausted and permanent
        if source in PROVIDERS:
            return job
        if derived and not usable:
            raise _Later(_DISABLED_SITE_DELAY)
        return job.exhausted

    def _page_image(self, job: _PageJob) -> _Cover | bool:
        settings = load_settings()
        source = job.bookmark["source"]
        if not any(site["id"] == source and site.get("enabled") for site in settings["sites"]):
            raise _Later(_DISABLED_SITE_DELAY)
        page = self._open_page(source, job.bookmark["url"], job.bookmark)
        url = page["cover"] if page else ""
        if not url or (source, url) in job.tried:
            return job.exhausted
        cover, permanent = self._fetch(source, url, settings)
        return cover or (job.exhausted and permanent)

    def _fetch(self, source: str, url: str, settings: dict) -> tuple[_Cover | None, bool]:
        # The covers someone is looking at come through the same few connections per host.
        with self._image_lock:
            try:
                return _Cover(thumbnail(fetch_cover(source, url, settings=settings).body), source, url), True
            except CoverProxyError as exc:
                return None, exc.permanent
            except ValueError:
                return None, True
            finally:
                self._stop.wait(_IMAGE_INTERVAL)

    # --- Names ---

    def process_cast(self, bookmark: dict) -> None:
        attempts = bookmark["attempts"]
        names = store.known_cast(bookmark["lookup_code"])
        missing = False
        if not names:
            try:
                names, missing = self._find_cast(bookmark)
            except _Later as later:
                store.defer_cast(bookmark, next_at=time.time() + later.delay, attempts=attempts)
                return
            except Exception as exc:  # noqa: BLE001 - one bad bookmark must not stop the others.
                emit_json_log("bookmark_covers", "cast_failed", level="warning", error_code=type(exc).__name__[:64])
            with self._sites:
                # Only putting it off keeps the answer; every further check asks JavBus again.
                self._javbus_empty.discard(bookmark["lookup_code"])
        if names:
            store.store_cast(bookmark, names)
        elif attempts < (_MISSING_CHECKS - 1 if missing else len(_RETRY_DELAYS)):
            store.defer_cast(bookmark, next_at=time.time() + _RETRY_DELAYS[attempts], attempts=attempts + 1)
        else:
            store.fail_cast(bookmark)

    def _find_cast(self, bookmark: dict) -> tuple[list[str], bool]:
        """The names, and whether every source answered that it has none."""
        settings = load_settings()
        code, source = bookmark["lookup_code"], bookmark["source"]
        sites = {str(site["id"]): site for site in settings["sites"] if site.get("enabled")}
        answered = True
        later: _Later | None = None
        # JavBus does not have FC2 works.
        indexers = javbus_indexers(settings) if code and not code.startswith("FC2-") else {}
        if indexers and code not in self._javbus_empty:
            with self._sites:
                left, retries = self._pause_left(_JAVBUS), self._retries
            if left > 0:
                later = _Later(left)
            else:
                try:
                    names = javbus_names(code, settings, indexers)
                except MediaMetadataSourceError:
                    answered = False
                    later = self._javbus_did_not_answer(bookmark, retries)
                else:
                    self._javbus_answered(None if names else code)
                    if names:
                        return names, False
                finally:
                    # Pages have their own gap, and putting a name off asks nobody.
                    self._cast_after = time.monotonic() + _CAST_INTERVAL
        # The page of the favorite itself, or the one MissAV would have for this code.
        own = source in PAGE_SITES and source in sites
        site = source if own else "missav" if code and "missav" in sites else ""
        if site:
            url = bookmark["url"] if own else f"{sites[site]['base_url'].rstrip('/')}/cn/{code.lower()}"
            page = self._open_page(site, url, bookmark, for_name=True)
            if page and (own or page_shows(code, page["title"])):
                if names := clean_names(page["actresses"]):
                    return names, False
        if later:
            raise later
        if not indexers and not site and (code or source in PAGE_SITES):
            raise _Later(_DISABLED_SITE_DELAY)
        return [], answered

    def _javbus_answered(self, empty: str | None) -> None:
        with self._sites:
            self._javbus_failed.clear()
            self._pauses.pop(_JAVBUS, None)
            if empty:
                self._javbus_empty.add(empty)

    def _javbus_did_not_answer(self, bookmark: dict, retries: int) -> _Later | None:
        with self._sites:
            if retries != self._retries:
                return None
            self._javbus_failed.add(bookmark["id"])
            if len(self._javbus_failed) < _JAVBUS_FAILURES:
                return None
            self._javbus_failed.clear()
            return self._pause(_JAVBUS, retries)
