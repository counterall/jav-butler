"""Actress names, groups and the grid in a real browser, against the fixture server (made-up sites and names).

Runs after the import test (file order), which leaves favorites that all have the same two names.
"""
import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e

BROWSERS = os.environ.get("JAV_PILOT_E2E_BROWSERS", "chromium").split(",")
SHOTS = Path(os.environ.get("JAV_PILOT_E2E_SCREENSHOTS", "/tmp"))
BASE = os.environ.get("JAV_PILOT_E2E_BASE_URL", "")
GRID_GROUPED = """localStorage.setItem('jav-pilot-favorites-view', '{"layout":"grid","grouped":true}')"""


def export(tag):
    """Two works of the same two actresses, one of one actress, one slow, one without any."""
    return f"""<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>
<DT><A HREF="https://jable.tv/videos/zed-{tag}1/" ADD_DATE="1700000100">ZED-{tag}1 First - Jable.TV</A>
<DT><A HREF="https://jable.tv/videos/zed-{tag}2/" ADD_DATE="1700000101">ZED-{tag}2 Second - Jable.TV</A>
<DT><A HREF="https://jable.tv/videos/solo-{tag}3/" ADD_DATE="1700000102">SOLO-{tag}3 Third - Jable.TV</A>
<DT><A HREF="https://missav.ws/en/late-{tag}4" ADD_DATE="1700000103">LATE-{tag}4 Fourth - MissAV</A>
<DT><A HREF="https://jable.tv/videos/nope-{tag}404/" ADD_DATE="1700000104">NOPE-{tag}404 Fifth - Jable.TV</A>
</DL>"""


def api(page, path):
    return page.request.get(BASE + path).json()


def menu(page):
    """Actress menu as {name: count}."""
    options = page.get_by_role("combobox", name="Actress").locator("option").all_text_contents()
    return {match[1]: int(match[2]) for text in options if (match := re.fullmatch(r"(.+) \((\d+)\)", text))}


def wait_for_names(page, codes):
    """Until the server has an answer for these codes."""
    for _ in range(60):
        items = [item for item in api(page, "/api/bookmarks")["items"] if item["code"] in codes]
        if len(items) == len(codes) and all(item["cast_state"] in ("ready", "unknown") for item in items):
            return items
        page.wait_for_timeout(500)
    raise AssertionError("names did not arrive")


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_import_names_arrive_groups_update_and_bulk_remove(browser_name, tmp_path):
    tag = {"chromium": "1", "firefox": "2", "webkit": "3"}[browser_name]
    file = tmp_path / "bookmarks.html"
    file.write_text(export(tag), encoding="utf-8")
    codes = {f"ZED-{tag}1", f"ZED-{tag}2", f"SOLO-{tag}3", f"LATE-{tag}4", f"NOPE-{tag}404"}
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        context = browser.new_context(locale="en-US", viewport={"width": 1280, "height": 900})
        context.add_init_script(GRID_GROUPED)
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto(BASE + "/favorites")
        expect(page.locator("article.watch-card").first).to_be_visible(timeout=15000)
        before = menu(page)
        assert {"佐藤花子", "鈴木桃"} <= set(before)

        page.get_by_role("button", name="Import browser bookmarks").click()
        dialog = page.get_by_role("dialog")
        dialog.locator("input[type=file]").set_input_files(file)
        expect(dialog).to_contain_text("5 bookmarks: 5 can be imported")
        dialog.get_by_role("button", name="Import 5").click()
        dialog.get_by_role("button", name="View imported favorites").click()
        cards = page.locator("article.watch-card")
        # Only the imported works, shown at once; their names are not known yet or arrive while looking.
        expect(page.get_by_text("Showing imported favorites: 5")).to_be_visible()
        page.screenshot(path=SHOTS / f"{browser_name}-names-1-just-imported.png")

        # The names arrive on their own; the groups wait until asked.
        update = page.get_by_role("button", name="Update groups")
        expect(update).to_be_visible(timeout=40000)
        update.click()
        expect(update).to_have_count(0)
        wait_for_names(page, codes)
        # Whatever has arrived since is offered again; "late" is the slowest.
        if update.count() or page.get_by_text("Looking up actresses in the background").count():
            expect(update).to_be_visible(timeout=40000)
            update.click()
        expect(page.get_by_text("Looking up actresses in the background")).to_have_count(0, timeout=40000)
        first = page.get_by_role("region", name="佐藤花子")
        second = page.get_by_role("region", name="鈴木桃")
        # Works of two actresses are shown in both sections: 3 of them (ZED x2 and LATE).
        expect(first.locator("article.watch-card")).to_have_count(3)
        expect(second.locator("article.watch-card")).to_have_count(3)
        expect(page.get_by_role("region", name="Actresses with one favorite").locator("article.watch-card")).to_have_count(1)
        unknown = page.get_by_role("region", name="Unknown actress")
        expect(unknown.locator("article.watch-card")).to_have_count(1)
        expect(unknown.get_by_role("button", name="Look up again")).to_be_visible()
        # The imported filter counts a work once although it is on screen twice.
        assert cards.count() == 3 + 3 + 1 + 1
        page.screenshot(path=SHOTS / f"{browser_name}-names-2-grouped-grid.png")

        # Bulk selection: a work shown twice is one item.
        page.get_by_role("button", name="Manage selection").click()
        first.get_by_role("checkbox", name=re.compile(f"Select ZED-{tag}1")).check()
        expect(second.get_by_role("checkbox", name=re.compile(f"Select ZED-{tag}1"))).to_be_checked()
        expect(page.get_by_role("status").filter(has_text="selected")).to_have_text("1 selected")
        page.screenshot(path=SHOTS / f"{browser_name}-names-3-selected-twice.png")
        page.get_by_label("Select loaded items").check()
        expect(page.get_by_role("status").filter(has_text="selected")).to_have_text("5 selected")
        page.get_by_label("Select loaded items").uncheck()
        expect(page.get_by_role("status").filter(has_text="selected")).to_have_text("0 selected")
        first.get_by_role("checkbox", name=re.compile(f"Select ZED-{tag}1")).check()
        page.get_by_role("checkbox", name=re.compile(f"Select SOLO-{tag}3")).check()
        page.get_by_role("button", name="Remove selected").click()
        page.get_by_role("button", name="Confirm removal").click()
        expect(first.locator("article.watch-card")).to_have_count(2, timeout=15000)
        expect(second.locator("article.watch-card")).to_have_count(2)
        expect(page.get_by_role("region", name="Actresses with one favorite")).to_have_count(0)
        assert {item["code"] for item in api(page, "/api/bookmarks")["items"]} & codes == codes - {f"ZED-{tag}1", f"SOLO-{tag}3"}
        assert not errors, errors

        # The menu counts every favorite once per name; the filter shows a flat list.
        page.get_by_role("button", name="Show all favorites").click()
        after = menu(page)
        assert after["佐藤花子"] == before["佐藤花子"] + 2 and after["鈴木桃"] == before["鈴木桃"] + 2
        assert not any(name.startswith("独り" + tag) for name in after)
        page.get_by_role("combobox", name="Actress").select_option("鈴木桃")
        expect(page.get_by_role("region")).to_have_count(0)
        expect(page.get_by_role("button", name="Group by actress")).to_be_disabled()
        assert page.locator("article.watch-card").count() == after["鈴木桃"]
        assert page.url.endswith("actress=%E9%88%B4%E6%9C%A8%E6%A1%83")

        # The unknown work can be looked up again; it stays unknown here but the request works.
        page.get_by_role("button", name="Show all actresses").click()
        page.get_by_role("button", name="Look up again").click()
        expect(page.get_by_role("region", name="Unknown actress")).to_be_visible(timeout=30000)
        context.close()
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_grid_selection_looks_the_same_opened_directly_and_after_the_watch_page(browser_name):
    probe = """() => {
        const rect = node => node.getBoundingClientRect()
        const card = document.querySelector('.favorite-grid .selection-poster'), box = card.querySelector('.selection-check')
        const outer = rect(card), inner = rect(box), art = card.querySelector('.watch-card')
        const style = getComputedStyle(art), check = getComputedStyle(box.querySelector('input'))
        return {dx: Math.round(Math.abs(inner.left - outer.left) * 10) / 10, dxRight: Math.round((outer.right - inner.right) * 10) / 10,
            dy: Math.round((inner.top - outer.top) * 10) / 10, width: inner.width, height: inner.height,
            border: style.borderColor, background: style.backgroundColor, radius: style.borderRadius, boxShadow: style.boxShadow,
            checkbox: [check.appearance, check.backgroundColor, check.borderColor, check.width], overflow: style.overflow, z: getComputedStyle(box).zIndex}}"""
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for locale, width, scheme in (("en", 1280, "light"), ("ar", 390, "dark")):
            results = []
            for via_watch in (False, True):
                context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
                context.add_init_script(f"localStorage.setItem('jav-pilot-locale', '{locale}'); localStorage.setItem('jav-pilot-favorites-view', '{{\"layout\":\"grid\",\"grouped\":false}}')")
                page = context.new_page()
                if via_watch:
                    page.goto(BASE + "/watch")
                    expect(page.get_by_role("heading", level=1)).to_be_visible(timeout=15000)
                    page.evaluate("document.querySelector(\"a[href='/favorites']\").click()")  # The menu is hidden on a phone.
                    expect(page).to_have_url(BASE + "/favorites")
                else:
                    page.goto(BASE + "/favorites")
                expect(page.locator("article.watch-card").first).to_be_visible(timeout=15000)
                page.locator(".selection-tools button").first.click()
                box = page.locator(".favorite-grid .selection-check input").first
                box.check()
                results.append(page.evaluate(probe))
                page.locator(".favorite-grid .selection-poster").first.scroll_into_view_if_needed()
                page.screenshot(path=SHOTS / f"{browser_name}-grid-selected-{locale}-{scheme}-{'after-watch' if via_watch else 'direct'}.png")
                context.close()
            assert results[0] == results[1], results
            assert results[0]["border"] != "rgba(0, 0, 0, 0)"
            assert results[0]["dy"] < 12 and (results[0]["dx"] < 12 if locale == "en" else results[0]["dxRight"] < 12), results[0]
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_many_names_show_two_in_the_grid_and_the_rest_on_request(browser_name):
    names = [f"名前{index}" for index in range(6)]
    item = {"id": "b" * 32, "kind": "work", "source": "jable", "url": "https://jable.tv/videos/many-001/", "title": "Made-up title",
            "code": "MANY-001", "cover": "", "editions": [], "created_at": 1_700_000_000, "cover_source": "", "cover_state": "failed",
            "cover_version": 0, "actresses": names, "cast_state": "ready"}
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 900})
        page.route("**/api/bookmarks", lambda route: route.fulfill(content_type="application/json", body=json.dumps({"items": [item], "revision": 1})))
        page.goto(BASE + "/favorites")
        page.get_by_role("button", name="Grid").click()
        card = page.locator("article.watch-card")
        shown = card.locator(".favorite-actresses button")
        expect(shown).to_have_count(3)  # two names and "+4"
        more = card.get_by_role("button", name="Show 4 more actresses")
        expect(more).to_have_text("+4")
        page.screenshot(path=SHOTS / f"{browser_name}-names-plus-n-grid.png")
        more.click()
        expect(shown).to_have_count(6)
        expect(shown.nth(2)).to_be_focused()
        # The list shows five names and "+1".
        page.reload()
        expect(page.get_by_role("button", name="Grid")).to_be_visible()
        page.get_by_role("button", name="List").click()
        expect(page.locator("article.watch-entry .favorite-actresses button")).to_have_count(6)
        expect(page.get_by_role("button", name="Show 1 more actresses")).to_have_text("+1")
        page.get_by_role("button", name="Show only 名前3").click()
        expect(page.get_by_role("button", name="Show all actresses")).to_be_focused()
        browser.close()
