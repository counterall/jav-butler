"""Recognize work links of supported sites in browser bookmarks.

Recognition never opens a link. A video-site link is rebuilt from the
configured origin and a validated slug, so an alternate address only tells
which site a bookmark belongs to and is never requested.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import quote, unquote, urlsplit

from ..config.source_catalog import METADATA_PROFILES
from ..core.catalog_code import canonical_catalog_code, normalize_catalog_code, parse_code_pattern
from .catalog import PROVIDERS, detail_url, identity

# Public addresses under which the sites are, or were, reachable. The address
# configured in the site settings is always accepted as well.
HOST_ALIASES = {
    "jable": ("jable.tv", "fs1.app"),
    "missav": ("missav.ai", "missav.ws", "missav.live", "missav.com", "missav123.com"),
    "av123": ("123av.com", "123av.ws"),
    "javbus": ("javbus.com",),
    "javdb": ("javdb.com",),
    "fc2": ("adult.contents.fc2.com", "ppvdatabank.com"),
    "fanza": ("video.dmm.co.jp",),
    "mgs": ("mgstage.com",),
    "avbase": ("avbase.net",),
    "fc2db": ("fc2db.net",),
}

_LOCALE = r"(?:cn|zh|tw|en|ja|jp|ko|ms|th|de|fr|vi|id|fil|pt|es|ru)"
_SLUG = r"(?P<slug>[a-z0-9][a-z0-9._-]{1,150})"
# Whole paths: the last segment alone would also accept searches and actors.
_VIDEO_PATHS = {
    "jable": re.compile(rf"/(?:{_LOCALE}/)?videos/{_SLUG}/?", re.I),
    "missav": re.compile(rf"/(?:dm\d*/)?(?:{_LOCALE}/)?{_SLUG}/?", re.I),
    "av123": re.compile(rf"/(?:{_LOCALE}/)?(?:dm\d*/)?v/{_SLUG}/?", re.I),
}
_VIDEO_TARGETS = {"jable": "/videos/{}/", "missav": "/cn/{}", "av123": "/cn/v/{}"}
_FC2_ARTICLE = re.compile(r"/(?:article|work)/(?P<number>\d{2,9})/?")
# A path with a "code" group names the work itself; for the others the code has
# to come from the title.
_DETAIL_PATHS = {
    "javbus": re.compile(rf"/(?:{_LOCALE}/)?(?P<code>[a-z0-9][a-z0-9._-]{{2,60}})/?", re.I),
    "javdb": re.compile(r"/v/[a-z0-9]{3,16}/?", re.I),
    "fc2": re.compile(rf"/(?:{_LOCALE}/)?(?:movie|article)/[a-z0-9_-]+/?", re.I),
    "fanza": re.compile(r"/[a-z]+/content/?", re.I),
    "mgs": re.compile(r"/product/product_detail/(?P<code>[a-z0-9_-]+)/?", re.I),
    "avbase": re.compile(r"/works/(?:[^/:]+:)?(?P<code>[a-z0-9._-]+)/?", re.I),
    "fc2db": _FC2_ARTICLE,
}
_LEADING_CODE = re.compile(r"[a-z0-9]+(?:[-_][a-z0-9]+)+(?![a-z0-9])", re.I)
_JAVBUS_DATE = re.compile(r"_\d{4}-\d{2}-\d{2}$")
_TITLE_SUFFIX = re.compile(
    r"\s*[-|–—]\s*(?:jable(?:\.tv|tv)?|missav|javbus|javdb|123av|mgs動画|avbase|fanza)(?![a-z0-9]).*$",
    re.I | re.S,
)


@dataclass(frozen=True)
class SiteHost:
    site_id: str
    name: str
    profile: str
    origin: str
    enabled: bool


@dataclass(frozen=True)
class Recognized:
    kind: str
    source: str
    site_name: str
    url: str
    title: str
    code: str
    editions: tuple[str, ...]


class Unrecognized(ValueError):
    """Why a link cannot become a bookmark; ``reason`` is shown by the frontend."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def _with_www(host: str) -> tuple[str, str]:
    bare = host.removeprefix("www.")
    return bare, f"www.{bare}"


def supported_hosts(settings: dict) -> dict[str, SiteHost]:
    """Exact host names of every supported site, configured addresses first."""
    entries = []
    for site in settings.get("sites", []):
        site_id = str(site.get("id") or "")
        profile = site_id if site_id in PROVIDERS else str(site.get("parser_profile") or "")
        if profile not in PROVIDERS and profile not in METADATA_PROFILES:
            continue
        base = urlsplit(str(site.get("base_url") or ""))
        entries.append((base.hostname, SiteHost(
            site_id, str(site.get("name") or site_id), profile,
            f"{base.scheme}://{base.netloc}", bool(site.get("enabled")),
        )))
    hosts: dict[str, SiteHost] = {}
    for configured, site in entries:
        for host in _with_www(configured.lower()) if configured else ():
            hosts.setdefault(host, site)
    for _configured, site in entries:
        for alias in HOST_ALIASES.get(site.profile, ()):
            for host in _with_www(alias):
                hosts.setdefault(host, site)
    return hosts


def clean_title(value: object) -> str:
    text = " ".join(str(value or "").split())
    return _TITLE_SUFFIX.sub("", text).strip()[:500]


def title_code(title: str) -> str:
    leading = _LEADING_CODE.match(title)
    normalized = normalize_catalog_code(leading.group(0).replace("_", "-")) if leading else None
    return normalized[0] if normalized else identity(title)[0]


def detail_path(code: str) -> str:
    """The in-app detail link, as the frontend writes it."""
    return f"/works/{quote(f'code:{code}', safe='')}?code={quote(code, safe='')}"


def bookmark_key(kind: str, source: str, url: str, code: str = "") -> tuple[str, str]:
    """Identity of the work behind a bookmark.

    The same work is reachable through several addresses (language and mirror
    prefixes, search parameters of a detail page), so URLs cannot be compared.
    ``bookmarkKey`` in the frontend follows the same rules.
    """
    path = urlsplit(url).path
    if kind == "detail":
        work = unquote(path.rsplit("/", 1)[-1])
        named = next((value for value in (code, work.removeprefix("code:") if work.startswith("code:") else "")
                      if canonical_catalog_code(value)), "")
        pattern = parse_code_pattern(named)
        if pattern and pattern.number is not None:
            return "", f"{pattern.prefix}:{pattern.number}"
        return "", canonical_catalog_code(named) or work
    return source, path.rstrip("/").rsplit("/", 1)[-1].lower()


def recognize(url: object, title: object, hosts: dict[str, SiteHost]) -> Recognized:
    raw = str(url or "")
    if len(raw) > 4096 or any(ord(char) < 32 or char == "\\" for char in raw):
        raise Unrecognized("invalid")
    try:
        parsed = urlsplit(raw)
        host, port = (parsed.hostname or "").lower(), parsed.port
    except ValueError as exc:
        raise Unrecognized("invalid") from exc
    site = hosts.get(host)
    if site is None or parsed.scheme not in {"http", "https"} or port not in {None, 80, 443}:
        raise Unrecognized("unsupported_host")
    text = clean_title(title)
    if site.profile in PROVIDERS:
        return _recognize_video(site, parsed.path, text)
    return _recognize_detail(site, parsed.path, text)


def _recognize_video(site: SiteHost, path: str, title: str) -> Recognized:
    match = _VIDEO_PATHS[site.profile].fullmatch(path)
    if match is None:
        raise Unrecognized("not_work")
    slug = match["slug"].lower()
    code, editions = identity(f"{slug} {title}")
    target = site.origin + _VIDEO_TARGETS[site.profile].format(slug)
    try:
        target = detail_url(site.site_id, site.origin, target)
    except ValueError as exc:
        looks_like_work = "-" in slug and any(char.isdigit() for char in slug)
        raise Unrecognized("code_unrecognized" if looks_like_work else "not_work") from exc
    # Opening it needs the site, unlike detail links below.
    if not site.enabled:
        raise Unrecognized("site_disabled")
    return Recognized("work", site.site_id, site.name, target, title or code or slug, code, tuple(editions))


def _recognize_detail(site: SiteHost, path: str, title: str) -> Recognized:
    article = _FC2_ARTICLE.fullmatch(path) if site.profile in {"fc2", "fc2db"} else None
    match = article or _DETAIL_PATHS[site.profile].fullmatch(path)
    if match is None:
        raise Unrecognized("not_work")
    if article:
        raw = f"FC2-PPV-{article['number']}"
    elif "code" in match.re.groupindex:
        raw = _JAVBUS_DATE.sub("", match["code"])
        if not any(char.isdigit() for char in raw):
            raise Unrecognized("not_work")
    else:
        raw = title_code(title)
    normalized = normalize_catalog_code(raw)
    if normalized is None:
        raise Unrecognized("code_unrecognized")
    code = normalized[0]
    return Recognized("detail", "", site.name, detail_path(code), title or code, code, ())
