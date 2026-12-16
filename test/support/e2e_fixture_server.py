"""The real server on temporary data, with made-up sites instead of the internet."""
import argparse
import io
import json
import os
import sqlite3
import sys
import tempfile
import time
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--static-root", required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as data:
        os.environ.update(JAV_PILOT_DATA_DIR=data, JAV_PILOT_STATIC_DIR=args.static_root, JAV_PILOT_AUTH_ENABLED="0",
                          JAV_PILOT_WEB_DOWNLOAD_ENABLED="0")
        # A database of the previous release, including a detail page whose image never worked.
        with sqlite3.connect(Path(data) / "bookmarks.sqlite3") as db:
            db.execute("""CREATE TABLE bookmarks (id TEXT PRIMARY KEY, kind TEXT NOT NULL, url TEXT NOT NULL,
                title TEXT NOT NULL, code TEXT NOT NULL, source TEXT NOT NULL, cover TEXT NOT NULL,
                editions TEXT NOT NULL, created_at REAL NOT NULL)""")
            db.execute("INSERT INTO bookmarks VALUES (?,?,?,?,?,?,?,?,?)", (
                "a" * 32, "detail", "/works/code%3AOLD001?code=OLD-001", "Existing bookmark", "OLD-001", "",
                "https://www.javbus.com/pics/cover/old.jpg", json.dumps([]), 1.0))

        from PIL import Image

        from jav_pilot.api.handler import JavPilotHandler
        from jav_pilot.api.services.bookmark_covers import start_bookmark_cover_worker
        from jav_pilot.search.cover_proxy import CoverImage, CoverRequestError
        from jav_pilot.watching import covers

        def fetch_cover(source, url, *, settings):
            # "abc-404" has no cover anywhere; detail pages only have the saved JavBus image.
            if "404" in url or ("javbus.com" in url) != (source == "javbus") or "old-001" in url:
                raise CoverRequestError("not found")
            output = io.BytesIO()
            Image.new("RGB", (640, 400), "steelblue").save(output, format="PNG")
            return CoverImage(output.getvalue(), "image/png", url)

        covers.fetch_cover = fetch_cover
        covers.page_metadata = lambda source, url: {
            "title": "", "actresses": [],
            "cover": "https://assets.fs1.app/contents/videos_screenshots/1/404/preview.jpg" if "404" in url
            else "https://assets.fs1.app/contents/videos_screenshots/1/2/preview.jpg"}
        # "abc-404" has no known names; every other work has the same two made-up ones.
        # "solo" works have one name of their own and "late" ones are slow, so that names arrive while the page is open.
        def javbus_names(code, settings, indexers):
            if "404" in code:
                return []
            if "SOLO" in code:
                return ["独り" + code.rsplit("-", 1)[-1]]
            if "LATE" in code:
                time.sleep(2)
            return ["佐藤花子", "鈴木桃"]

        covers.javbus_names = javbus_names
        covers._PAGE_INTERVAL = covers._CAST_INTERVAL = 0
        covers._RETRY_DELAYS = (0.1, 0.1, 0.1, 0.1)
        start_bookmark_cover_worker()
        ThreadingHTTPServer(("127.0.0.1", args.port), JavPilotHandler).serve_forever()


if __name__ == "__main__":
    main()
