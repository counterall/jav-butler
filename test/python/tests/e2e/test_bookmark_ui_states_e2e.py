"""Favorites and the watch page in a real browser: long lists, keyboard, themes, RTL, mobile, infinite scroll."""
import base64
import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e

PIXEL = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==")
BROWSERS = os.environ.get("JAV_PILOT_E2E_BROWSERS", "chromium").split(",")
SHOTS = Path(os.environ.get("JAV_PILOT_E2E_SCREENSHOTS", "/tmp"))
STATES = ("ready", "pending", "waiting", "failed")


def bookmarks(count):
    return [{"id": f"{index:032x}", "kind": ("work", "detail", "playback")[index % 3], "source": "" if index % 3 == 1 else "jable",
             "url": f"/works/code%3AABC-{index}?code=ABC-{index}" if index % 3 == 1 else f"https://fs1.app/videos/abc-{index}/",
             "title": f"Made-up title number {index}", "code": f"ABC-{index}", "cover": "", "editions": [],
             "created_at": 1_700_000_000 - index, "cover_source": "", "cover_state": STATES[index % 4],
             "cover_version": 1 if index % 4 == 0 else 0} for index in range(count)]


def mock_bookmarks(page, count):
    page.route("**/api/bookmarks", lambda route: route.fulfill(
        content_type="application/json", body=json.dumps({"items": bookmarks(count), "revision": 1})))
    page.route("**/api/bookmarks/cover-status*", lambda route: route.fulfill(
        content_type="application/json", body=json.dumps({"items": [], "revision": 1})))
    page.route("**/api/bookmarks/cover?*", lambda route: route.fulfill(content_type="image/png", body=PIXEL))


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_five_thousand_favorites_render_in_steps_in_every_theme_and_direction(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for label, options, locale in (("dark", {"color_scheme": "dark", "locale": "en-US"}, "en"),
                                       ("rtl-ar", {"locale": "ar"}, "ar")):
            context = browser.new_context(viewport={"width": 1280, "height": 900}, **options)
            context.add_init_script(f"localStorage.setItem('jav-pilot-locale', '{locale}')")
            page = context.new_page()
            mock_bookmarks(page, 5000)
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
            rows = page.locator("article.watch-entry")
            expect(rows.first).to_be_visible(timeout=15000)
            assert rows.count() == 60  # rendered in steps, not all 5000 at once
            assert page.evaluate("document.documentElement.dir") == ("rtl" if locale == "ar" else "ltr")
            if label == "dark":
                assert page.evaluate("matchMedia('(prefers-color-scheme: dark)').matches")
            page.screenshot(path=SHOTS / f"{browser_name}-favorites-{label}-5000.png")
            for _ in range(3):
                page.locator(".catalog-load-boundary").last.scroll_into_view_if_needed()
                page.wait_for_timeout(300)
            assert rows.count() > 60
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            assert not errors, errors
            context.close()
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_import_dialog_by_keyboard_in_arabic_on_a_phone(browser_name, tmp_path):
    export = tmp_path / "b.html"
    export.write_text('<DL><DT><A HREF="https://jable.tv/videos/abc-1/">ABC-1</A><DT><A HREF="https://bank.example/">Bank</A></DL>',
                      encoding="utf-8")
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        context = browser.new_context(viewport={"width": 390, "height": 844}, locale="ar", color_scheme="dark")
        context.add_init_script("localStorage.setItem('jav-pilot-locale', 'ar')")
        page = context.new_page()
        mock_bookmarks(page, 3)
        page.route("**/api/bookmarks/import", lambda route: route.fulfill(content_type="application/json", body=json.dumps(
            {"hosts": ["jable.tv"], "max_items": 20000} if route.request.method == "GET" else
            {"accepted": 1, "ids": [], "items": [{"id": "x", "kind": "work", "site": "Jable", "code": "ABC-1", "title": "ABC-1"}],
             "skipped": []})))
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
        trigger = page.get_by_role("button").filter(has=page.locator("svg.lucide-file-up")).first
        expect(trigger).to_be_visible(timeout=15000)
        trigger.focus()
        page.keyboard.press("Enter")
        dialog = page.get_by_role("dialog")
        expect(dialog).to_be_visible()
        assert page.evaluate("document.documentElement.dir") == "rtl"
        # Focus never lands on the page behind the modal (past the last control it may leave to the browser itself).
        for _ in range(8):
            page.keyboard.press("Tab")
            assert page.evaluate("document.activeElement === document.body || document.activeElement.closest('dialog') !== null")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.screenshot(path=SHOTS / f"{browser_name}-dialog-ar-dark-mobile-empty.png")
        with page.expect_file_chooser() as chooser:
            dialog.locator("footer button").first.focus()
            page.keyboard.press("Enter")
        chooser.value.set_files(export)
        expect(dialog.locator(".bookmark-import-summary")).to_be_visible(timeout=10000)
        page.screenshot(path=SHOTS / f"{browser_name}-dialog-ar-dark-mobile-preview.png")
        page.keyboard.press("Escape")
        expect(dialog).to_have_count(0)
        expect(trigger).to_be_focused()
        browser.close()


def catalog_page(number):
    return {"items": [{"source": "jable", "url": f"https://fs1.app/videos/abc-{number * 100 + index}/", "code": f"ABC-{number * 100 + index}",
                       "title": f"Made-up work {number}-{index}", "cover": "", "editions": []} for index in range(24)],
            "has_more": number < 3, "source": "jable", "page": number}


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_watch_page_scrolls_on_and_saves_and_removes_a_bookmark(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 800})
        requested = []
        saved = []
        page.route("**/api/watch/sites", lambda route: route.fulfill(content_type="application/json", body=json.dumps(
            {"sites": [{"id": "jable", "name": "Jable", "enabled": True, "base_url": "https://fs1.app"}]})))

        def answer_catalog(route):
            number = int(route.request.url.split("page=")[-1].split("&")[0])
            requested.append(number)
            route.fulfill(content_type="application/json", body=json.dumps(catalog_page(number)))

        page.route("**/api/watch/catalog*", answer_catalog)
        page.route("**/api/watch/recommendations*", lambda route: route.fulfill(content_type="application/json", body='{"items": []}'))

        def answer_bookmarks(route):
            request = route.request
            if request.method == "POST":
                body = request.post_data_json
                if body["action"] == "save":
                    saved.append({"id": "a" * 32, "kind": body["kind"], "url": body["url"], "title": body["title"], "code": body["code"],
                                  "source": body["source"], "cover": "", "editions": [], "created_at": 1, "cover_source": "",
                                  "cover_state": "pending", "cover_version": 0})
                else:
                    saved.clear()
                return route.fulfill(content_type="application/json", body='{"ok": true, "id": "' + "a" * 32 + '"}')
            route.fulfill(content_type="application/json", body=json.dumps({"items": saved, "revision": 1}))

        page.route("**/api/bookmarks", answer_bookmarks)
        page.route("**/api/bookmarks/action", answer_bookmarks)
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/watch?source=jable")
        cards = page.get_by_text("Made-up work")
        expect(cards.first).to_be_visible(timeout=15000)
        for _ in range(12):
            if 3 in requested:
                break
            page.mouse.wheel(0, 3000)
            page.locator(".catalog-load-boundary").last.scroll_into_view_if_needed()
            page.wait_for_timeout(300)
        assert requested[:3] == [1, 2, 3], requested
        assert len(set(requested)) == len(requested), "a page was requested twice"
        page.screenshot(path=SHOTS / f"{browser_name}-watch-infinite-scroll.png")
        # Saving from a card, then removing it again, through the real bookmark button.
        page.evaluate("scrollTo(0, 0)")
        card = page.locator("article").filter(has_text="Made-up work 1-0").first
        expect(card).to_be_visible()
        card.get_by_role("button", name="Save site work").click()
        expect(card.get_by_role("button", name="Saved")).to_be_visible()
        assert [item["url"] for item in saved] == ["https://fs1.app/videos/abc-100/"]
        card.get_by_role("button", name="Saved").click()
        expect(card.get_by_role("button", name="Save site work")).to_be_visible()
        assert saved == []
        browser.close()
