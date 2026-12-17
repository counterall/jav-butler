"""Rankings as a list or a grid in a real browser, with made-up boards (no ranking site is contacted)."""
import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e

BROWSERS = os.environ.get("JAV_PILOT_E2E_BROWSERS", "chromium").split(",")
SHOTS = Path(os.environ.get("JAV_PILOT_E2E_SCREENSHOTS", "/tmp"))


def board(board_id, group, kind):
    return {"id": board_id, "label": board_id.title(), "group": group, "item_kind": kind, "source": "Made-up",
            "periods": [{"value": "daily", "label": "Daily"}], "categories": [], "dynamic_categories": False, "note": ""}


BOARDS = [board("works", "works", "work"), board("actors", "actors", "actor")]


def item(rank, kind):
    person = kind != "work"
    return {"rank": rank, "code": None if person else f"ABC-{rank:03d}", "work_id": None,
            "title": f"Made-up actress {rank}" if person else f"A made-up and rather long work title number {rank} " * 2,
            "subtitle": "Made-up studio", "release_date": "2026-01-01", "detail_url": f"https://example.invalid/{rank}",
            "cover": None, "rating": None if person else 4.5, "votes": None if person else 12, "source_id": "made-up"}


def mock(page):
    def rankings(route):
        board_id = parse_qs(urlsplit(route.request.url).query).get("board", ["works"])[0]
        kind = next(entry["item_kind"] for entry in BOARDS if entry["id"] == board_id)
        route.fulfill(content_type="application/json", body=json.dumps({
            "ok": True, "board": board_id, "period": "daily", "category": "", "item_kind": kind, "fetched_at": 1,
            "items": [item(rank, kind) for rank in range(1, 25)]}))
    page.route("**/api/rankings/boards", lambda route: route.fulfill(
        content_type="application/json", body=json.dumps({"ok": True, "boards": BOARDS})))
    page.route("**/api/rankings?*", rankings)
    page.route("**/api/translate", lambda route: route.fulfill(content_type="application/json", body='{"ok":true,"translations":[]}'))
    page.route("**/api/ai-translat*", lambda route: route.fulfill(status=404, body="{}"))


def overflowing(page):
    return page.evaluate("""[...document.querySelectorAll('.ranking-row, .ranking-actions > *, .rankings-selectors > *')]
        .filter(node => node.scrollWidth > node.clientWidth + 2).map(node => node.className)""")


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_rankings_switch_between_list_and_grid_on_every_screen(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        # Phones two columns, tablets three, desktops four.
        for locale, width, expected in (("en", 1280, 4), ("ru", 1280, 4), ("en", 390, 2), ("ar", 390, 2),
                                        ("ru", 320, 2), ("ja", 768, 3), ("fr", 1024, 3)):
            context = browser.new_context(viewport={"width": width, "height": 900})
            context.add_init_script(f"localStorage.setItem('jav-pilot-locale', '{locale}')")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            mock(page)
            page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/rankings")
            rows = page.locator("li.ranking-row")
            expect(rows.first).to_be_visible(timeout=15000)
            toggle = page.locator(".rankings-layout button")
            toggle.nth(1).click()
            expect(page.locator("ol.rankings-grid")).to_be_visible()
            assert rows.count() == 24
            boxes = [rows.nth(index).bounding_box() for index in range(expected + 1)]
            assert len({round(box["y"]) for box in boxes[:expected]}) == 1, (width, boxes)
            assert boxes[expected]["y"] > boxes[0]["y"], (width, boxes)
            assert page.evaluate("getComputedStyle(document.querySelector('ol.rankings-grid')).gridTemplateColumns.split(' ').length") == expected
            # The rank sits on the cover.
            rank, cover = rows.first.locator(".ranking-rank").bounding_box(), rows.first.locator(".ranking-cover").bounding_box()
            assert cover["y"] <= rank["y"] < cover["y"] + cover["height"]
            assert overflowing(page) == [] and page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=SHOTS / f"{browser_name}-rankings-grid-{locale}-{width}.png")
            page.locator(".rankings-segmented").first.locator("button").nth(1).click()  # Actresses
            expect(page.locator("li.ranking-person").first).to_be_visible()
            expect(page.locator("ol.rankings-grid")).to_be_visible()
            assert overflowing(page) == []
            page.screenshot(path=SHOTS / f"{browser_name}-rankings-grid-actresses-{locale}-{width}.png")
            page.reload()
            expect(page.locator("ol.rankings-grid")).to_be_visible(timeout=15000)
            toggle.first.click()
            expect(page.locator("ol.rankings-list:not(.rankings-grid)")).to_be_visible()
            assert overflowing(page) == []
            assert not errors, errors
            context.close()
        browser.close()
