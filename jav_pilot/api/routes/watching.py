"""Authenticated application browsing, bookmarks and same-origin playback."""
from __future__ import annotations

import math
import sqlite3
import threading
from http import HTTPStatus
from urllib.parse import parse_qs

from ...watching import catalog, playback, store
from ...watching.previews import fetch_preview
from ...net.http_client import FetchError
from ...web_download.media import SafeMediaError
from ...web_download.providers import WebDownloadProviderError
from ...core.migrations import MigrationError
from ...core.selection import selected_ids
from ..base import BaseHandler
from ..services.bookmark_covers import lift_bookmark_lookup_pauses, wake_bookmark_cover_worker

_CATALOG_SLOTS = threading.BoundedSemaphore(4)
_CAPTURE_SLOTS = threading.BoundedSemaphore(2)
_PREVIEW_SLOTS = threading.BoundedSemaphore(4)
_STORAGE_ERRORS = (OSError, sqlite3.Error, MigrationError)
_MAX_IMPORT_BYTES = 8 * 1024 * 1024


def _param(query: str, key: str, default: str = "") -> str:
    values = parse_qs(query).get(key, [default])
    if len(values) != 1:
        raise ValueError("请求参数重复")
    return values[0]


class WatchingRoutes(BaseHandler):
    def _watch_error(self, exc: Exception) -> None:
        if isinstance(exc, ValueError):
            message, status = str(exc), HTTPStatus.BAD_REQUEST
        elif isinstance(exc, _STORAGE_ERRORS):
            message, status = "收藏存储暂不可用，请稍后重试", HTTPStatus.SERVICE_UNAVAILABLE
        else:
            code = getattr(exc, "code", "")
            message = {
                "not_found": "此作品暂无可用播放线路，可返回结果选择其他版本或站点",
                "challenge_active": "站点验证尚未完成，请稍后重试",
                "media_forbidden": "视频源拒绝提供播放资源（HTTP 403），请稍后重试或切换站点",
                "rate_limited": "站点请求频繁，请稍后重试",
                "timeout": "站点响应超时，请稍后重试",
                "busy": "另一个站点验证正在进行，请稍后重试",
                "response_invalid": "站点页面暂时无法解析，请稍后重试",
            }.get(code, "站点或播放线路暂不可用，请重试或切换站点")
            status = HTTPStatus.BAD_GATEWAY
        self._send_json({"ok": False, "error": message}, status)

    def _handle_watch_sites(self) -> None:
        self._send_json({"sites": catalog.sites()})

    def _handle_watch_preview(self, query: str) -> None:
        if not _PREVIEW_SLOTS.acquire(blocking=False):
            self._send_json({"error": "预览请求繁忙"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            source = _param(query, "source")
            site = catalog.enabled_site(source)
            body, mime = fetch_preview(source, _param(query, "url"), site["base_url"])
            self._send_bytes(body, content_type=mime, cache_control="private, max-age=3600")
        except (ValueError, WebDownloadProviderError, FetchError) as exc:
            self._watch_error(exc)
        finally:
            _PREVIEW_SLOTS.release()

    def _handle_watch_detail(self, query: str) -> None:
        if not _CATALOG_SLOTS.acquire(blocking=False):
            self._send_json({"error": "站点请求繁忙，请稍后重试"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            self._send_json(catalog.describe(_param(query, "source"), _param(query, "url")))
        except Exception as exc:
            self._watch_error(exc)
        finally:
            _CATALOG_SLOTS.release()

    def _handle_watch_recommendations(self, query: str) -> None:
        if not _CATALOG_SLOTS.acquire(blocking=False):
            self._send_json({"error": "站点请求繁忙，请稍后重试"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            self._send_json({'items': catalog.recommendations(_param(query, 'source'), _param(query, 'url'))})
        except Exception as exc:
            self._watch_error(exc)
        finally:
            _CATALOG_SLOTS.release()

    def _handle_watch_catalog(self, query: str) -> None:
        if not _CATALOG_SLOTS.acquire(blocking=False):
            self._send_json({"error": "站点检索繁忙，请稍后重试"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            source = _param(query, "source")
            term = _param(query, "q").strip()
            page = int(_param(query, "page", "1"))
            if len(term) > 120 or not 1 <= page <= 9999 or any(ord(c) < 32 for c in term):
                raise ValueError("检索条件无效")
            result = catalog.browse(source, term, page)
            if term and page == 1:
                from ..services.search_history import record_search_history
                record_search_history("resource", term, {"source_id": source, "query": term})
            self._send_json(result)
        except Exception as exc:
            self._watch_error(exc)
        finally:
            _CATALOG_SLOTS.release()

    def _handle_watch_resolve(self) -> None:
        if not _CAPTURE_SLOTS.acquire(blocking=False):
            self._send_json({"error": "播放解析繁忙，请稍后重试"}, HTTPStatus.TOO_MANY_REQUESTS)
            return
        try:
            payload = self._read_json_body(8192)
            manifest = catalog.capture(str(payload.get("source") or ""), str(payload.get("url") or ""))
            self._send_json(playback.create_session(manifest))
        except Exception as exc:
            self._watch_error(exc)
        finally:
            _CAPTURE_SLOTS.release()

    def _handle_watch_close(self) -> None:
        try:
            payload = self._read_json_body(1024)
            playback.close_session(str(payload.get("session") or ""))
            self._send_json({"ok": True})
        except ValueError as exc:
            self._watch_error(exc)

    def _handle_watch_media(self, query: str) -> None:
        try:
            raw, content_type, status, headers = playback.media_resource(
                _param(query, "session"), _param(query, "resource"), self.headers.get("Range")
            )
            self._send_bytes(raw, content_type=content_type, status=HTTPStatus(status), headers=headers)
        except (ValueError, SafeMediaError, WebDownloadProviderError) as exc:
            self._watch_error(exc)
        except Exception:
            self._send_json({"error": "播放资源暂不可用，请重新解析"}, HTTPStatus.BAD_GATEWAY)

    def _handle_bookmarks(self) -> None:
        try:
            self._send_json(store.bookmark_list())
        except _STORAGE_ERRORS as exc:
            self._watch_error(exc)

    def _handle_bookmark_cover(self, query: str) -> None:
        try:
            jpeg = store.cover_image(_param(query, "id"))
        except (ValueError, *_STORAGE_ERRORS) as exc:
            self._watch_error(exc)
            return
        if jpeg is None:
            self._send_json({"error": "封面尚未保存"}, HTTPStatus.NOT_FOUND)
            return
        # The address carries the version of the image.
        self._send_bytes(jpeg, content_type="image/jpeg", cache_control="private, max-age=2592000, immutable")

    def _handle_bookmark_cover_status(self, query: str) -> None:
        try:
            since = float(_param(query, "since", "0"))
            if not math.isfinite(since):
                raise ValueError("请求参数无效")
            self._send_json(store.lookup_changes(since))
        except (ValueError, *_STORAGE_ERRORS) as exc:
            self._watch_error(exc)

    def _handle_bookmark_import_rules(self) -> None:
        self._send_json(store.import_rules())

    def _handle_bookmark_import(self) -> None:
        try:
            payload = self._read_json_body(_MAX_IMPORT_BYTES)
            dry_run = payload.get("dry_run")
            if not isinstance(dry_run, bool):
                raise ValueError("书签导入内容无效")
            result = store.import_bookmarks(payload.get("items"), dry_run=dry_run)
        except (ValueError, *_STORAGE_ERRORS) as exc:
            self._watch_error(exc)
            return
        if not dry_run:
            wake_bookmark_cover_worker()
        self._send_json({"ok": True, **result})

    def _handle_bookmark_action(self) -> None:
        try:
            payload = self._read_json_body(512 * 1024)
            action = payload.get("action")
            if action == "remove":
                store.remove_bookmarks(selected_ids(payload.get("ids", [payload.get("id", "")])))
                self._send_json({"ok": True})
            elif action == "save":
                result = store.save_bookmark(payload)
                wake_bookmark_cover_worker()
                self._send_json({"ok": True, **result})
            elif action == "retry_covers":
                ids = selected_ids(payload["ids"]) if "ids" in payload else None
                lift_bookmark_lookup_pauses()
                store.retry_covers(ids)
                wake_bookmark_cover_worker()
                self._send_json({"ok": True})
            elif action == "retry_actresses":
                ids = selected_ids(payload["ids"]) if "ids" in payload else None
                lift_bookmark_lookup_pauses(casts=True)
                store.retry_casts(ids)
                wake_bookmark_cover_worker()
                self._send_json({"ok": True})
            else:
                raise ValueError("收藏操作无效")
        except (ValueError, *_STORAGE_ERRORS) as exc:
            self._watch_error(exc)
