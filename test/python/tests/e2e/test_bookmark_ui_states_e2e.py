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
             "cover_version": 1 if index % 4 == 0 else 0, "actresses": names(index),
             "cast_state": "ready" if names(index) else ("unknown", "pending")[index % 2]} for index in range(count)]


def names(index):
    """A few actresses with many favorites, some with one, and favorites without names."""
    if index % 10 < 6:
        return [f"佐藤花子{index % 7}", "鈴木桃"][:1 + (index % 5 == 0)]
    return [f"一人{index}"] if index % 10 == 6 else []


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
                                  "cover_state": "pending", "cover_version": 0, "actresses": [], "cast_state": "pending"})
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


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_grid_and_groups_fit_every_screen_and_language(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for locale, width, scheme in (("en", 1280, "light"), ("en", 1280, "dark"), ("ru", 390, "light"), ("ar", 390, "light"), ("fr", 768, "light")):
            context = browser.new_context(viewport={"width": width, "height": 900}, color_scheme=scheme)
            context.add_init_script(f"""localStorage.setItem('jav-pilot-locale', '{locale}');
                localStorage.setItem('jav-pilot-favorites-view', '{{"layout":"grid","grouped":true}}')""")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            mock_bookmarks(page, 5000)
            page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
            cards = page.locator("article.watch-card")
            expect(cards.first).to_be_visible(timeout=15000)
            assert cards.count() == 60
            # The card hides what does not fit, so every button is measured by itself.
            assert page.evaluate("""[...document.querySelectorAll('.watch-card, .watch-card-actions > *, .favorite-view > *')]
                .filter(node => node.scrollWidth > node.clientWidth + 2).map(node => node.className + node.textContent.slice(0, 40))""") == []
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            heights = page.evaluate("[...document.querySelectorAll('.watch-card-cover')].map(node => node.offsetWidth / node.offsetHeight)")
            assert all(1.7 < ratio < 1.85 for ratio in heights), heights[:5]
            page.screenshot(path=SHOTS / f"{browser_name}-grid-grouped-{locale}-{width}-{scheme}.png")
            assert not errors, errors
            context.close()
        browser.close()


# Phones two columns, tablets three, desktops four, with the sidebar open or folded.
GRID_WIDTHS = ((390, False, 2), (720, False, 2), (721, False, 3), (901, False, 3), (1024, True, 3),
               (1279, False, 3), (1280, False, 4), (1280, True, 4), (1920, False, 4))


def columns(page, selector):
    return page.evaluate(f"getComputedStyle(document.querySelector('{selector}')).gridTemplateColumns.split(' ').length")


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_grid_has_two_three_or_four_columns_by_screen(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for locale in ("ru", "fr"):
            for width, folded, expected in GRID_WIDTHS:
                context = browser.new_context(viewport={"width": width, "height": 900})
                context.add_init_script(f"""localStorage.setItem('jav-pilot-locale', '{locale}');
                    localStorage.setItem('jav-pilot-navigation-collapsed', '{str(folded).lower()}');
                    localStorage.setItem('jav-pilot-favorites-view', '{{"layout":"grid","grouped":false}}')""")
                page = context.new_page()
                mock_bookmarks(page, 200)
                page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
                cards = page.locator("article.watch-card")
                expect(cards.first).to_be_visible(timeout=15000)
                assert columns(page, ".favorite-grid") == expected, (locale, width, folded)
                tops = [cards.nth(index).bounding_box()["y"] for index in range(expected + 1)]
                assert len(set(tops[:expected])) == 1 and tops[expected] > tops[0], (locale, width, tops)
                assert page.evaluate("""[...document.querySelectorAll('.watch-card, .watch-card-actions > *, .favorite-view > *')]
                    .filter(node => node.scrollWidth > node.clientWidth + 2).map(node => node.className + node.textContent.slice(0, 40))""") == []
                assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
                # On phones the main button takes the whole row (elsewhere it may, when the icons do not fit beside it).
                full = page.evaluate("""(() => { const button = document.querySelector('.watch-card-actions .button')
                    const row = button.parentElement, style = getComputedStyle(row)
                    return button.offsetWidth >= row.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 1 })()""")
                assert full or width > 720, (locale, width)
                # Labels may wrap between words, never inside one.
                assert page.evaluate("""[...document.querySelectorAll('.watch-card-actions .button')].filter(button => {
                    const words = button.textContent.trim().split(/\\s+/).length, lines = new Set()
                    const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT)
                    while (walker.nextNode()) {
                        const range = document.createRange(); range.selectNodeContents(walker.currentNode)
                        for (const rect of range.getClientRects()) if (rect.width > 0) lines.add(Math.round(rect.top))
                    }
                    return lines.size > words
                }).map(button => button.textContent)""") == []
                page.screenshot(path=SHOTS / f"{browser_name}-grid-columns-{locale}-{width}{'-folded' if folded else ''}.png")
                context.close()
        browser.close()


def check_card_grid(page, selector, expected, width, label):
    """Column count, one row of equal tops, no overflow and a full-width main button on phones."""
    assert columns(page, selector) == expected, (label, width)
    cards = page.locator(f"{selector} article.watch-card")
    tops = [cards.nth(index).bounding_box()["y"] for index in range(expected + 1)]
    assert len({round(top) for top in tops[:expected]}) == 1 and tops[expected] > tops[0], (label, width, tops)
    assert page.evaluate("""[...document.querySelectorAll('.watch-card, .watch-card-actions > *')]
        .filter(node => node.scrollWidth > node.clientWidth + 2).map(node => node.className + node.textContent.slice(0, 40))""") == []
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    widths = page.evaluate("""(() => { const row = document.querySelector('.watch-card-actions'), style = getComputedStyle(row)
        return [document.querySelector('.watch-card-actions .button').offsetWidth,
                row.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight)] })()""")
    assert width > 720 or widths[0] >= widths[1] - 1, (label, width, widths)
    # A label wraps only when its button already has a row to itself.
    assert page.evaluate("""[...document.querySelectorAll('.watch-card-actions .button')].filter(button => {
        const row = button.parentElement, style = getComputedStyle(row), lines = new Set()
        const walker = document.createTreeWalker(button, NodeFilter.SHOW_TEXT)
        while (walker.nextNode()) {
            const range = document.createRange(); range.selectNodeContents(walker.currentNode)
            for (const rect of range.getClientRects()) if (rect.width > 0) lines.add(Math.round(rect.top))
        }
        return lines.size > 1 && button.offsetWidth < row.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 1
    }).map(button => button.textContent)""") == [], (label, width)


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_watch_online_grids_have_two_three_or_four_columns(browser_name):
    related = [{"source": "missav", "url": f"https://missav.ws/en/rel-{index}", "code": f"REL-{index}",
                "title": f"Made-up recommendation {index}", "cover": "", "editions": []} for index in range(12)]
    work = {"source": "missav", "url": "https://missav.ws/en/abc-1", "code": "ABC-1", "title": "Made-up main work",
            "cover": "", "editions": [], "description": "", "recommendations": related}
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for locale in ("en", "ar"):
            for width, expected in ((390, 2), (720, 2), (721, 3), (1024, 3), (1280, 4), (1440, 4)):
                context = browser.new_context(viewport={"width": width, "height": 900})
                context.add_init_script(f"localStorage.setItem('jav-pilot-locale', '{locale}')")
                page = context.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.route("**/api/watch/sites", lambda route: route.fulfill(content_type="application/json", body=json.dumps(
                    {"sites": [{"id": "jable", "name": "Jable", "enabled": True, "base_url": "https://fs1.app"},
                               {"id": "missav", "name": "MissAV", "enabled": True, "base_url": "https://missav.ws"}]})))
                page.route("**/api/watch/catalog*", lambda route: route.fulfill(
                    content_type="application/json", body=json.dumps(catalog_page(3))))
                page.route("**/api/watch/detail*", lambda route: route.fulfill(content_type="application/json", body=json.dumps(work)))
                page.route("**/api/watch/recommendations*", lambda route: route.fulfill(content_type="application/json", body='{"items": []}'))
                page.route("**/api/bookmarks", lambda route: route.fulfill(
                    content_type="application/json", body=json.dumps({"items": [], "revision": 1})))
                page.route("**/api/bookmarks/cover-status*", lambda route: route.fulfill(
                    content_type="application/json", body=json.dumps({"items": [], "revision": 1})))
                base = os.environ["JAV_PILOT_E2E_BASE_URL"]
                page.goto(base + "/watch?source=jable")
                expect(page.locator(".watch-grid article.watch-card").first).to_be_visible(timeout=15000)
                check_card_grid(page, ".watch-grid", expected, width, ("browse", locale))
                page.evaluate("document.querySelector('.watch-grid').scrollIntoView({behavior: 'instant'})")
                page.wait_for_timeout(200)
                page.screenshot(path=SHOTS / f"{browser_name}-watch-grid-columns-{locale}-{width}.png")
                page.goto(base + "/watch?source=missav&url=" + "https%3A%2F%2Fmissav.ws%2Fen%2Fabc-1")
                expect(page.get_by_text("Made-up recommendation 0").first).to_be_visible(timeout=15000)
                check_card_grid(page, ".watch-site-results .watch-grid", expected, width, ("recommendations", locale))
                page.evaluate("document.querySelector('.watch-site-results .watch-grid').scrollIntoView({behavior: 'instant'})")
                page.wait_for_timeout(200)
                page.screenshot(path=SHOTS / f"{browser_name}-watch-recommendations-columns-{locale}-{width}.png")
                assert not errors, errors
                context.close()
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_favorites_grid_in_arabic_has_the_same_columns(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for width, expected in ((1280, 4), (390, 2)):
            context = browser.new_context(viewport={"width": width, "height": 900})
            context.add_init_script("""localStorage.setItem('jav-pilot-locale', 'ar');
                localStorage.setItem('jav-pilot-favorites-view', '{"layout":"grid","grouped":false}')""")
            page = context.new_page()
            mock_bookmarks(page, 200)
            page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
            expect(page.locator("article.watch-card").first).to_be_visible(timeout=15000)
            assert page.evaluate("document.documentElement.dir") == "rtl"
            check_card_grid(page, ".favorite-grid", expected, width, "favorites-ar")
            first, second = (page.locator("article.watch-card").nth(index).bounding_box()["x"] for index in (0, 1))
            assert first > second, (first, second)  # RTL: the first card is on the right
            page.evaluate("document.querySelector('.favorite-grid').scrollIntoView({behavior: 'instant'})")
            page.wait_for_timeout(200)
            page.screenshot(path=SHOTS / f"{browser_name}-grid-columns-ar-{width}.png")
            context.close()
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_actress_menu_lists_the_most_favorited_first(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 900})
        mock_bookmarks(page, 200)
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
        menu = page.get_by_role("combobox", name="Actress")
        expect(menu).to_be_visible(timeout=15000)
        options = menu.locator("option").all_text_contents()
        assert options[0] == "All actresses"
        counts = [int(text.rsplit("(", 1)[1].rstrip(")")) for text in options[1:]]
        assert counts == sorted(counts, reverse=True) and counts[0] > counts[-1], options[:5]
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_actress_filter_by_keyboard_survives_going_back(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        page = browser.new_page(locale="en-US", viewport={"width": 1280, "height": 900})
        mock_bookmarks(page, 200)
        page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
        toggle = page.get_by_role("button", name="Group by actress")
        toggle.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("region", name="鈴木桃")).to_be_visible()
        page.screenshot(path=SHOTS / f"{browser_name}-list-grouped.png")
        name = page.get_by_role("button", name="Show only 鈴木桃").first
        name.focus()
        page.keyboard.press("Enter")
        clear = page.get_by_role("button", name="Show all actresses")
        expect(clear).to_be_focused()
        expect(page.get_by_role("region")).to_have_count(0)
        page.screenshot(path=SHOTS / f"{browser_name}-one-actress.png")
        page.locator("article.watch-entry h3 a").first.click()
        expect(page.locator("article.watch-entry")).to_have_count(0)
        page.go_back()
        expect(page.get_by_role("combobox", name="Actress")).to_have_value("鈴木桃", timeout=15000)
        clear.focus()
        page.keyboard.press("Enter")
        expect(page.get_by_role("combobox", name="Actress")).to_be_focused()
        expect(page.get_by_role("region", name="鈴木桃")).to_be_visible()
        browser.close()


@pytest.mark.parametrize("browser_name", BROWSERS)
def test_favorites_sort_by_date_added_on_phones_and_in_rtl(browser_name):
    with sync_playwright() as playwright:
        browser = getattr(playwright, browser_name).launch()
        for locale, width, newest, oldest in (("en", 390, "Newest first", "Oldest first"), ("ar", 390, "الأحدث أولاً", "الأقدم أولاً"),
                                              ("en", 1280, "Newest first", "Oldest first")):
            context = browser.new_context(viewport={"width": width, "height": 900})
            context.add_init_script(f"localStorage.setItem('jav-pilot-locale', '{locale}')")
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            mock_bookmarks(page, 200)
            page.goto(os.environ["JAV_PILOT_E2E_BASE_URL"] + "/favorites")
            titles = page.locator("article.watch-entry h3")
            expect(titles.first).to_have_text("Made-up title number 0", timeout=15000)
            sort = page.locator(".favorite-view select").last
            expect(sort.locator("option:checked")).to_have_text(newest)
            sort.select_option(label=oldest)
            expect(titles.first).to_have_text("Made-up title number 199")
            assert titles.count() == 60
            assert page.evaluate("""[...document.querySelectorAll('.favorite-view > *')]
                .filter(node => node.scrollWidth > node.clientWidth + 2).map(node => node.className)""") == []
            assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
            page.screenshot(path=SHOTS / f"{browser_name}-favorites-oldest-{locale}-{width}.png")
            page.reload()
            expect(titles.first).to_have_text("Made-up title number 199", timeout=15000)
            assert not errors, errors
            context.close()
        browser.close()
