"""Actress names of bookmarked works: where they are looked up and how they are written.

JavBus lists actresses only and writes every name the same way, so it decides
which favorites belong together. JavDB is not asked: it lists actors as well,
and answers a series of lookups with a login page, which would also lock the
user out.
"""
from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable
from urllib.parse import urlsplit

from ..core.catalog_code import canonical_catalog_code, normalize_catalog_code
from ..indexers.javbus import JavBusIndexer
from ..media_metadata.sources import MediaMetadataNotFound, resolve_media_metadata_snapshots
from ..search.engine import default_indexers
from .catalog import without_edition
from .site_urls import title_code

# Sites whose work pages give the Japanese name; 123AV only has romanized ones.
PAGE_SITES = ("jable", "missav")
_MAX_NAMES = 30
_MAX_NAME_LENGTH = 60
_CJK = r"[々-ヿ㐀-鿿]"
_CJK_SPACE = re.compile(rf"(?<={_CJK}) (?={_CJK})")
_BRACKETED = re.compile(r"(?P<outer>[^()]*?) ?\((?P<inner>[^()]*)\)")


def lookup_code(kind: str, url: str, code: str) -> str:
    """The complete code of a work, or an empty text.

    ``code`` is cut short for some works ("caribbeancom-010120-001") and empty
    for others ("300mium-123"), while the address of a video page has it all.
    """
    stored = normalize_catalog_code(code)
    if kind != "detail":
        slug = without_edition(urlsplit(url).path.rstrip("/").rsplit("/", 1)[-1])
        named = normalize_catalog_code(slug)
        # What follows a known code is part of it only when it is a number.
        if named and not (stored and re.fullmatch(rf"{re.escape(stored[0])}-[A-Z].*", named[0])):
            return named[0]
    return stored[0] if stored else ""


def clean_names(labels: Iterable[object]) -> list[str]:
    """One spelling per name, because favorites are grouped by comparing them."""
    names: dict[str, None] = {}
    for label in labels:
        text = " ".join(unicodedata.normalize("NFKC", str(label or "")).split())
        match = _BRACKETED.fullmatch(text)
        if match:
            # MissAV adds the Japanese name to its own: "三上悠亚 (三上悠亜)".
            text = match["inner"] if re.fullmatch(rf"(?:{_CJK}|[ ・])+", match["inner"]) else match["outer"]
        text = _CJK_SPACE.sub("", text).strip()
        if text.isascii():
            text = text.upper()
        if text and len(text) <= _MAX_NAME_LENGTH:
            names.setdefault(text)
    return list(names)[:_MAX_NAMES]


def javbus_indexers(settings: dict) -> dict[str, JavBusIndexer]:
    enabled = {str(site.get("id")) for site in settings["sites"] if site.get("enabled")}
    return {site: indexer for site, indexer in default_indexers(settings).items()
            if site in enabled and isinstance(indexer, JavBusIndexer)}


def javbus_names(code: str, settings: dict, indexers: dict[str, JavBusIndexer]) -> list[str]:
    """Names by exact code, empty when JavBus has none; raises when it cannot be asked."""
    try:
        # Naming the indexers also keeps the resolver from asking other sites.
        snapshots = resolve_media_metadata_snapshots(code, settings=settings, indexers=indexers)
    except MediaMetadataNotFound:
        return []
    return clean_names(name for snapshot in snapshots for name in snapshot.actors)


def page_shows(code: str, title: str) -> bool:
    """Whether a page opened by a guessed address is about this work."""
    return canonical_catalog_code(title_code(title)) == canonical_catalog_code(code)
