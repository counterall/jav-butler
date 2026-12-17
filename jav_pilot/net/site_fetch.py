"""HTML transport with bounded, origin-scoped browser verification recovery."""

from __future__ import annotations

import contextvars
import json
import os
import signal
import subprocess
import sys
import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
import threading
from urllib.parse import urlsplit

from .browser_fetcher import BROWSER_SLOTS, BROWSER_QUEUE_TIMEOUT_SECONDS
from .challenges import age_gate, is_challenge, is_firewall_block
from .http_client import FetchError, fetch_text as fetch_http_text

# Origins whose pages needed the browser, until when. Only a challenge that the
# browser then passed sets or extends this, so it ends after the gate goes away.
_BROWSER_ORIGINS: OrderedDict[str, float] = OrderedDict()
_LOCK = threading.Lock()
_CHALLENGE = "source access challenge requires browser verification"
# Work nobody is waiting for never takes the single browser slot from people.
_WITHOUT_BROWSER: contextvars.ContextVar[bool] = contextvars.ContextVar("site_fetch_without_browser", default=False)


@contextmanager
def without_browser() -> Iterator[None]:
    """Fetches in this block use plain HTTP only; a challenge fails at once."""
    token = _WITHOUT_BROWSER.set(True)
    try:
        yield
    finally:
        _WITHOUT_BROWSER.reset(token)


def _remember_browser_origin(origin: str) -> None:
    with _LOCK:
        _BROWSER_ORIGINS[origin] = time.monotonic() + 600
        _BROWSER_ORIGINS.move_to_end(origin)
        while len(_BROWSER_ORIGINS) > 64:
            _BROWSER_ORIGINS.popitem(last=False)


def _forget_browser_origin(origin: str) -> None:
    with _LOCK:
        _BROWSER_ORIGINS.pop(origin, None)


def fetch_browser_text(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    allowed_origins: tuple[str, ...],
    headers: dict[str, str] | None = None,
) -> str:
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    if origin not in allowed_origins:
        raise FetchError("request URL is outside the configured source")
    deadline = time.monotonic() + timeout
    if not BROWSER_SLOTS.acquire(timeout=max(0, min(timeout, BROWSER_QUEUE_TIMEOUT_SECONDS))):
        raise FetchError("browser fetch capacity is busy")
    process = None
    try:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise FetchError("browser request timed out")
        process = subprocess.Popen(
            [sys.executable, "-m", "jav_pilot.net.browser_worker"],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", start_new_session=os.name != "nt",
        )
        request = dict(url=url, origin=origin, timeout=remaining, max_bytes=max_bytes,
                       allowed_origins=allowed_origins, headers=headers)
        try:
            output, _ = process.communicate(json.dumps(request), timeout=remaining)
        except subprocess.TimeoutExpired as exc:
            raise FetchError("browser verification timed out") from exc
        try:
            result = json.loads(output)
        except ValueError as exc:
            raise FetchError("browser runtime returned an invalid response") from exc
        if result.get("error"):
            raise FetchError(result["error"])
        html = result.get("html")
        if process.returncode or not isinstance(html, str):
            raise FetchError("browser runtime returned an invalid response")
    finally:
        try:
            if process is not None:
                # Also reap descendants after normal exit: browser shutdown can
                # leave a driver or Chromium process holding the session lock.
                if os.name != "nt":
                    try:
                        os.killpg(process.pid, signal.SIGKILL)
                    except ProcessLookupError:
                        pass
                elif process.poll() is None:
                    subprocess.run(["taskkill", "/PID", str(process.pid), "/T", "/F"],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                process.wait()
        finally:
            BROWSER_SLOTS.release()
    if len(html.encode("utf-8")) > max_bytes:
        raise FetchError(f"response exceeded {max_bytes} bytes")
    return html


def fetch_site_text(
    url: str,
    *,
    timeout: float,
    max_bytes: int,
    headers: dict[str, str] | None = None,
    allowed_origin: str | None = None,
    allowed_origins: tuple[str, ...] | None = None,
    data: bytes | None = None,
    http_fetch=None,
) -> str:
    parsed = urlsplit(url)
    origin = f"{parsed.scheme}://{parsed.netloc}"
    trusted = allowed_origins or (allowed_origin or origin,)
    deadline = time.monotonic() + timeout
    background = _WITHOUT_BROWSER.get()
    with _LOCK:
        warm = _BROWSER_ORIGINS.get(origin, 0) > time.monotonic()
    challenged = False
    if background or not warm or data is not None:
        try:
            html = (http_fetch or fetch_http_text)(
                url,
                timeout=timeout,
                max_bytes=max_bytes,
                headers=headers,
                allowed_origins=trusted,
                data=data,
            )
        except FetchError as exc:
            # Do not retry rate limits, outages, redirect rejections or arbitrary POSTs.
            if data is not None or str(exc) not in {"HTTP 403", "HTTP 503"}:
                raise
        else:
            if is_firewall_block(html):
                raise FetchError("HTTP 403: source firewall blocked this network")
            if not is_challenge(html) and not age_gate(html, url):
                if warm:
                    _forget_browser_origin(origin)  # The gate is gone; people can skip the browser again.
                return html
            if data is not None:
                raise FetchError(_CHALLENGE)
        challenged = True
        if background:
            raise FetchError(_CHALLENGE)
    remaining = deadline - time.monotonic()
    if remaining < 1:
        raise FetchError("source verification timed out")
    html = fetch_browser_text(
        url,
        timeout=remaining,
        max_bytes=max_bytes,
        allowed_origins=trusted,
        headers=headers,
    )
    if challenged:
        # The browser passes this gate; the next requests go there directly for a while.
        _remember_browser_origin(origin)
    return html
