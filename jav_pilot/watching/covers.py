"""Background thumbnails: every bookmark keeps its own small copy of its cover.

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
from ..search.cover_proxy import CoverProxyError, fetch_cover
from ..web_download.providers import WebDownloadProviderError
from . import store
from .av123 import artwork_url
from .catalog import PROVIDERS, page_metadata

_RETRY_DELAYS = (60.0, 600.0, 3_600.0, 21_600.0)
# A rate limit can look like a missing image, so "missing" is checked more than once.
_MISSING_CHECKS = 3
_DISABLED_SITE_DELAY = 3_600.0
_BUSY_DELAY = 120.0
_SITE_PAUSE = 900.0
_MAX_SITE_PAUSE = 21_600.0
_PAGE_INTERVAL = 5.0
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

    def start(self) -> None:
        self._thread.start()

    def wake(self) -> None:
        self._wake.set()

    def retry(self) -> None:
        """An explicit retry also ends the pause of a site that had blocked us."""
        self._pauses.clear()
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
                    store.synchronize_covers()
                    synchronized = True
                bookmark = store.next_cover(time.time())
                if bookmark is None:
                    due = store.next_cover_time()
                    delay = _IDLE_SECONDS if due is None else min(max(due - time.time(), 0.1), _IDLE_SECONDS)
                    self._wake.wait(delay)
                    continue
                self.process(bookmark)
            except (OSError, sqlite3.Error, MigrationError):
                emit_json_log("bookmark_covers", "storage_unavailable", level="warning", error_code="storage_unavailable")
                self._stop.wait(_STORAGE_RETRY_SECONDS)
            self._stop.wait(_IMAGE_INTERVAL)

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
        url = self._page_cover(bookmark)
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

    def _page_cover(self, bookmark: dict) -> str:
        source = bookmark["source"]
        until, length = self._pauses.get(source, (0.0, 0.0))
        remaining = until - time.monotonic()
        if remaining > 0:
            raise _Later(remaining)
        if self._stop.is_set():
            raise _Later(0)
        try:
            cover = page_metadata(source, bookmark["url"])["cover"]
        except WebDownloadProviderError as exc:
            if exc.code == "busy":
                raise _Later(_BUSY_DELAY) from exc
            if exc.code in {"challenge_active", "rate_limited"}:
                length = min(max(length * 2, _SITE_PAUSE), _MAX_SITE_PAUSE)
                self._pauses[source] = (time.monotonic() + length, length)
                raise _Later(length) from exc
            if exc.code == "not_found":
                return ""
            raise
        finally:
            self._stop.wait(_PAGE_INTERVAL)
        self._pauses.pop(source, None)
        return cover
