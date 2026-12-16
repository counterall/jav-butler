"""Background lookups: every bookmark keeps a small copy of its cover and its actresses' names.

Images are requested only through the cover proxy's allowlists, and pages only
from the configured origin of an enabled site.
"""
from __future__ import annotations

import io
import sqlite3
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urlsplit

from PIL import Image, ImageOps

from ..config.settings import load_settings
from ..core.migrations import MigrationError
from ..core.observability import emit_json_log
from ..media_metadata.sources import MediaMetadataSourceError
from ..search.cover_proxy import CoverProxyError, fetch_cover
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
_JAVBUS = "javbus"
_IMAGE_INTERVAL = 0.3
_IDLE_SECONDS = 300.0
_STORAGE_RETRY_SECONDS = 30.0


@dataclass(frozen=True)
class _Cover:
    jpeg: bytes
    source: str
    url: str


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


def _derived_covers(bookmark: dict) -> Iterator[tuple[str, str]]:
    """Covers these sites publish under an address made from the work's code."""
    slug = urlsplit(bookmark["url"]).path.rstrip("/").rsplit("/", 1)[-1].lower()
    if bookmark["kind"] == "detail":
        slug = bookmark["code"].lower()
        if not slug or not slug.isascii() or any(not (char.isalnum() or char in "-_") for char in slug):
            return
    if bookmark["source"] in {"missav", ""}:
        # The proxy also tries the other sizes, the original edition and the distributor.
        yield "missav", f"https://fourhoi.com/{slug}/cover-n.jpg"
    if bookmark["source"] in {"av123", ""}:
        yield "av123", artwork_url(slug)


class BookmarkCoverWorker:
    """One thread, one request at a time, so it never competes with browsing."""

    def __init__(self) -> None:
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = threading.Thread(target=self._run, name="bookmark-covers", daemon=True)
        self._pauses: dict[str, tuple[float, float]] = {}
        self._page_after: dict[str, float] = {}
        self._cast_after = 0.0
        self._javbus_failed: set[str] = set()

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def retry(self, *, casts: bool = False) -> None:
        """An explicit retry also ends the pauses of the sites it needs."""
        for source in (*PROVIDERS, *((_JAVBUS,) if casts else ())):
            self._pauses.pop(source, None)
        self._wake.set()

    def stop(self, *, timeout: float) -> bool:
        self._stop.set()
        self._wake.set()
        if self._thread.is_alive():
            self._thread.join(timeout)
        return not self._thread.is_alive()

    def _run(self) -> None:
        synchronized = False
        while not self._stop.is_set():
            self._wake.clear()
            try:
                if not synchronized:
                    store.synchronize_lookups()
                    synchronized = True
                # Names are paced, so covers never wait for more than one of them.
                cast = store.next_cast(time.time()) if time.monotonic() >= self._cast_after else None
                if cast:
                    self.process_cast(cast)
                cover = None if self._stop.is_set() else store.next_cover(time.time())
                if cover:
                    self.process(cover)
                if not cast and not cover:
                    self._wake.wait(self._idle_time())
                    continue
            except (OSError, sqlite3.Error, MigrationError):
                emit_json_log("bookmark_covers", "storage_unavailable", level="warning", error_code="storage_unavailable")
                self._stop.wait(_STORAGE_RETRY_SECONDS)
            self._stop.wait(_IMAGE_INTERVAL)

    def _idle_time(self) -> float:
        now = time.time()
        due = [_IDLE_SECONDS]
        if (cover := store.next_cover_time()) is not None:
            due.append(cover - now)
        if (cast := store.next_cast_time()) is not None:
            due.append(max(cast - now, self._cast_after - time.monotonic()))
        return max(min(due), 0.1)

    def process(self, bookmark: dict) -> None:
        attempts = bookmark["attempts"]
        try:
            cover = self._resolve(bookmark)
        except _Later as later:
            store.defer_cover(bookmark, next_at=time.time() + later.delay, attempts=attempts)
            return
        except Exception as exc:  # noqa: BLE001 - one bad bookmark must not stop the others.
            emit_json_log("bookmark_covers", "cover_failed", level="warning", error_code=type(exc).__name__[:64])
            cover = False
        if isinstance(cover, _Cover):
            store.store_cover(bookmark, cover.jpeg, source=cover.source, cover=cover.url)
        elif attempts < (_MISSING_CHECKS - 1 if cover else len(_RETRY_DELAYS)):
            store.defer_cover(bookmark, next_at=time.time() + _RETRY_DELAYS[attempts], attempts=attempts + 1)
        else:
            store.fail_cover(bookmark)

    def _resolve(self, bookmark: dict) -> _Cover | bool:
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
        exhausted = True
        tried = set()
        for candidate in candidates:
            if self._stop.is_set():
                raise _Later(0)
            if candidate in tried:
                continue
            tried.add(candidate)
            cover, permanent = self._fetch(*candidate, settings)
            if cover:
                return cover
            exhausted = exhausted and permanent
        if source not in PROVIDERS:
            if derived and not usable:
                raise _Later(_DISABLED_SITE_DELAY)
            return exhausted
        page = self._open_page(source, bookmark["url"])
        url = page["cover"] if page else ""
        if not url or (source, url) in tried:
            return exhausted
        cover, permanent = self._fetch(source, url, settings)
        return cover or (exhausted and permanent)

    def _fetch(self, source: str, url: str, settings: dict) -> tuple[_Cover | None, bool]:
        try:
            return _Cover(thumbnail(fetch_cover(source, url, settings=settings).body), source, url), True
        except CoverProxyError as exc:
            return None, exc.permanent
        except ValueError:
            return None, True

    def _check_pause(self, source: str) -> None:
        remaining = self._pauses.get(source, (0.0, 0.0))[0] - time.monotonic()
        if remaining > 0:
            raise _Later(remaining)

    def _pause(self, source: str) -> float:
        """Leave a site alone, twice as long each time it has not recovered."""
        length = min(max(self._pauses.get(source, (0.0, 0.0))[1] * 2, _SITE_PAUSE), _MAX_SITE_PAUSE)
        self._pauses[source] = (time.monotonic() + length, length)
        return length

    def _open_page(self, source: str, url: str) -> dict | None:
        """What a work page says, or ``None`` when the site has no such page."""
        self._check_pause(source)
        if self._stop.wait(max(self._page_after.get(source, 0.0) - time.monotonic(), 0)):
            raise _Later(0)
        try:
            page = page_metadata(source, url)
        except WebDownloadProviderError as exc:
            if exc.code == "busy":
                raise _Later(_BUSY_DELAY) from exc
            if exc.code in {"challenge_active", "rate_limited"}:
                raise _Later(self._pause(source)) from exc
            if exc.code == "not_found":
                return None
            raise
        finally:
            self._page_after[source] = time.monotonic() + _PAGE_INTERVAL
        self._pauses.pop(source, None)
        return page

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
            finally:
                self._cast_after = time.monotonic() + _CAST_INTERVAL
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
        if indexers:
            try:
                self._check_pause(_JAVBUS)
                if names := javbus_names(code, settings, indexers):
                    self._javbus_answered()
                    return names, False
                self._javbus_answered()
            except _Later as exc:
                later = exc
            except MediaMetadataSourceError:
                answered = False
                self._javbus_failed.add(bookmark["id"])
                if len(self._javbus_failed) >= _JAVBUS_FAILURES:
                    self._javbus_failed.clear()
                    later = _Later(self._pause(_JAVBUS))
        # The page of the favorite itself, or the one MissAV would have for this code.
        own = source in PAGE_SITES and source in sites
        site = source if own else "missav" if code and "missav" in sites else ""
        if site:
            url = bookmark["url"] if own else f"{sites[site]['base_url'].rstrip('/')}/cn/{code.lower()}"
            page = self._open_page(site, url)
            if page and (own or page_shows(code, page["title"])):
                if names := clean_names(page["actresses"]):
                    return names, False
        if later:
            raise later
        if not indexers and not site and (code or source in PAGE_SITES):
            raise _Later(_DISABLED_SITE_DELAY)
        return [], answered

    def _javbus_answered(self) -> None:
        self._javbus_failed.clear()
        self._pauses.pop(_JAVBUS, None)
