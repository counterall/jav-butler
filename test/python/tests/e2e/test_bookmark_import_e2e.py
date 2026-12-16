"""Import a browser export in a real browser and see every thumbnail appear."""
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e

EXPORT = """<!DOCTYPE NETSCAPE-Bookmark-file-1><DL><p>
<DT><A HREF="https://missav.ws/en/abc-101" ADD_DATE="1700000000">ABC-101 One - MissAV</A>
<DT><A HREF="https://missav.ai/abc-101" ADD_DATE="1700000000">Same work</A>
<DT><A HREF="https://jable.tv/videos/abc-102/" ADD_DATE="1700000001">ABC-102 Two - Jable.TV</A>
<DT><A HREF="https://123av.com/en/v/abc-103" ADD_DATE="1700000002">ABC-103 Three</A>
<DT><A HREF="https://www.javbus.com/ABC-104" ADD_DATE="1700000003">ABC-104 Four - JavBus</A>
<DT><A HREF="https://jable.tv/videos/abc-404/" ADD_DATE="1700000004">ABC-404 No cover</A>
<DT><A HREF="https://www.javbus.com/OLD-001">Already there</A>
<DT><A HREF="https://bank.example/account">Bank</A>
</DL>"""


@pytest.mark.parametrize("browser_name", os.environ.get("JAV_PILOT_E2E_BROWSERS", "chromium").split(","))
def test_import_and_thumbnails(browser_name, tmp_path):
    export = tmp_path / "bookmarks.html"
    export.write_text(EXPORT, encoding="utf-8")
    shots = Path(os.environ.get("JAV_PILOT_E2E_SCREENSHOTS", tmp_path))
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 900})
        sent = []
        page.on("request", lambda request: sent.append(request.post_data or ""))
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
        rows = page.locator("article.watch-entry")
        loaded = page.locator("article.watch-entry img")

        # The bookmark saved by the previous release gets its image.
        old = rows.filter(has_text="Existing bookmark").locator("img")
        expect(old).to_have_attribute("src", f"/api/bookmarks/cover?id={'a' * 32}&v=" + (old.get_attribute("src", timeout=15000) or "").split("v=")[-1])
        expect(old).to_have_js_property("naturalWidth", 480)
        existing = rows.count()

        trigger = page.get_by_role("button", name="Import browser bookmarks")
        trigger.click()
        dialog = page.get_by_role("dialog")
        dialog.locator("input[type=file]").set_input_files(export)
        if existing == 1:
            expect(dialog).to_contain_text("8 bookmarks: 5 can be imported and 3 will be skipped")
            page.screenshot(path=shots / f"{browser_name}-preview.png")
            dialog.get_by_role("button", name="Import 5").click()
            expect(dialog).to_contain_text("Imported: 5. Skipped: 3.")
            dialog.get_by_role("button", name="View imported favorites").click()
            expect(rows).to_have_count(5)
            page.get_by_role("button", name="Show all favorites").click()
        else:  # An earlier browser of this run has imported the file.
            expect(dialog).to_contain_text("nothing new to import")
            page.keyboard.press("Escape")
            expect(trigger).to_be_focused()
        expect(dialog).to_have_count(0)
        assert not any("bank.example" in body for body in sent)

        # Five of six have an image; the sixth says so and can be retried.
        expect(rows).to_have_count(6)
        expect(loaded).to_have_count(5, timeout=20000)
        for index in range(5):
            loaded.nth(index).scroll_into_view_if_needed()
            expect(loaded.nth(index)).to_have_js_property("naturalWidth", 480)
        missing = rows.filter(has_text="No cover")
        expect(missing).to_contain_text("No cover found")
        page.evaluate("scrollTo(0, 0)")
        page.screenshot(path=shots / f"{browser_name}-favorites.png", full_page=True)
        missing.get_by_role("button", name="Retry cover").click()
        expect(missing).to_contain_text("No cover found")

        # Each kind opens its page in the app.
        for title, target in (("Two", "/watch?source=jable"), ("Four", "/works/code")):
            href = rows.filter(has_text=title).locator("h3 a").get_attribute("href")
            assert href and href.startswith(target)

        page.set_viewport_size({"width": 390, "height": 844})
        page.screenshot(path=shots / f"{browser_name}-mobile.png")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        trigger.click()
        dialog.locator("input[type=file]").set_input_files(export)
        expect(dialog).to_contain_text("nothing new to import")
        page.screenshot(path=shots / f"{browser_name}-mobile-dialog.png")
        browser.close()
