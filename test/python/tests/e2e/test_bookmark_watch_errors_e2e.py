"""A watch error sent by the server in Chinese shows in the interface language."""
import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect, sync_playwright

pytestmark = pytest.mark.e2e

BROWSERS = os.environ.get("JAV_PILOT_E2E_BROWSERS", "chromium").split(",")
SHOTS = Path(os.environ.get("JAV_PILOT_E2E_SCREENSHOTS", "/tmp"))
BUSY = "另一个站点验证正在进行，请稍后重试"


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_a_busy_site_error_is_shown_in_english(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 800})
        page.add_init_script("localStorage.setItem('jav-pilot-locale', 'en')")
        page.route("**/api/watch/sites", lambda route: route.fulfill(content_type="application/json", body=json.dumps(
            {"sites": [{"id": "missav", "name": "MissAV", "enabled": True, "base_url": "https://missav.ws"}]})))
        page.route("**/api/watch/catalog*", lambda route: route.fulfill(
            status=502, content_type="application/json", body=json.dumps({"ok": False, "error": BUSY})))
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/watch?source=missav")
        notice = page.get_by_text("Another site check is running. Try again in a moment.")
        expect(notice.first).to_be_visible(timeout=15000)
        assert BUSY not in page.content()
        page.screenshot(path=SHOTS / f"{browser_name}-watch-busy-error-en.png")
        browser.close()
