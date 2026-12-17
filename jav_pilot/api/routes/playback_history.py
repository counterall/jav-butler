"""Playback records for online works and local indexed videos."""
from __future__ import annotations

import sqlite3
from urllib.parse import urlsplit
from urllib.parse import urlencode

from ...watching.catalog import detail_url, sites
from ...watching.history import duration_value, exists, history_id, online_ids, record, records, remove_many
from ...watching.site_urls import bookmark_key
from ...core.selection import selected_ids
from ..base import BaseHandler
from ..request import query_params, single_param


def _work_url(source: str, url: str) -> str:
    """The address on the configured origin; raises ValueError for an unknown site or address."""
    site = next((site for site in sites() if site["id"] == source), None)
    if site is None:
        raise ValueError("Unknown source")
    return detail_url(source, site["base_url"].rstrip("/"), url)


def _same_work(source: str, url: str) -> set[str]:
    """Records of this work under any address the site had."""
    slug = bookmark_key("online", source, url)[1]
    return {item_id for item_id, stored in online_ids(source) if stored and bookmark_key("online", source, stored)[1] == slug}


class PlaybackHistoryRoutes(BaseHandler):
    def _handle_playback_history(self, query_string: str) -> None:
        try:
            params = query_params(query_string)
            items = records()
            for item in items:
                if item.get("kind") == "local" and item.get("entry"):
                    item["cover"] = "/api/library/artwork?" + urlencode({"entry": item["entry"], "kind": "landscape"})
            item_id = single_param(params, "id")
            source = single_param(params, "source")
            url = single_param(params, "url")
            wanted = {item_id} if item_id else set()
            if source and url:
                try:
                    url = _work_url(source, url)
                except ValueError:
                    wanted = {history_id("online", f"{source}:{url}")}
                else:
                    wanted = {history_id("online", f"{source}:{url}"), *_same_work(source, url)}
            # Newest first, so a work found under an old address resumes where it was left.
            self._send_json({"ok": True, "items": [item for item in items if not wanted or item["id"] in wanted]})
        except (ValueError, sqlite3.Error, OSError):
            self._send_json({"ok": False, "error": "Playback history is unavailable"}, 503)

    def _handle_playback_history_action(self) -> None:
        try:
            body = self._read_json_body(512 * 1024)
            if body.get("action") == "remove":
                remove_many(selected_ids(body.get("ids", [body.get("id", "")])))
            else:
                source = str(body.get("source", ""))
                url = _work_url(source, str(body.get("url", "")))
                item_id = history_id("online", f"{source}:{url}")
                # Progress arrives every few seconds; older addresses only matter for the first record.
                first = not exists(item_id)
                cover = str(body.get("cover", ""))[:2048]
                if urlsplit(cover).scheme != "https":
                    cover = ""
                record({"id": item_id, "kind": "online", "source": source, "url": url, "cover": cover, "title": str(body.get("title", ""))[:500], "code": str(body.get("code", ""))[:64], "position": duration_value(body.get("position")), "duration": duration_value(body.get("duration")), "completed": body.get("completed") is True})
                if first:
                    # One record per work, also when the site's address changed in between.
                    remove_many(sorted(_same_work(source, url) - {item_id}))
            self._send_json({"ok": True})
        except (ValueError, sqlite3.Error, OSError):
            self._send_json({"ok": False, "error": "Unable to update playback history"}, 400)
