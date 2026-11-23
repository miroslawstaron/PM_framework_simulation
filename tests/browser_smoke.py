"""Exercise the app through its normal UI using real, cached AIDev records.

Run a server on localhost:8000 first. Initial data downloads require internet.
Screenshots and downloaded CSVs are written under ignored test-results/.
"""

import csv
from pathlib import Path
import re

from playwright.sync_api import sync_playwright, expect

RESULTS = Path(__file__).resolve().parent.parent / "test-results"


def seek(page, value):
    page.locator("#seek").evaluate("(element, value) => { element.value = value; element.dispatchEvent(new Event('input', { bubbles: true })); }", str(value))


def main():
    RESULTS.mkdir(exist_ok=True)
    errors = []
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch()
        page = browser.new_page(viewport={"width": 1440, "height": 1100}, device_scale_factor=1)
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.goto("http://127.0.0.1:8000")
        expect(page.locator("#play")).to_be_enabled(timeout=180000)
        expect(page.locator("#position")).to_have_text("4 / 200")
        expect(page.locator(".pr-card")).to_have_count(4)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")

        page.locator("#reset").click()
        expect(page.locator("#position")).to_have_text("0 / 200")
        page.locator("#step").click()
        expect(page.locator("#position")).to_have_text("1 / 200")
        page.locator("#speed").select_option("10")
        page.locator("#play").click()
        page.wait_for_function("Number(document.querySelector('#seek').value) >= 10")
        page.locator("#play").click()
        assert page.locator("#play").inner_text() == "▶ Play"

        seek(page, 200)
        expect(page.locator("#replay-status")).to_contain_text("Complete")
        assert int(page.locator("#stat-control").inner_text()) > 0
        assert int(page.locator("#stat-held").inner_text()) > 0
        expect(page.locator("#next-page")).to_be_enabled()
        page.locator("#next-page").click()
        expect(page.locator("#ledger-page")).to_have_text("2 / 25")
        page.locator("#previous-page").click()

        original_penalty = page.locator("#stat-penalty").inner_text()
        page.locator("#weight").fill("1")
        assert page.locator("#stat-penalty").inner_text() != original_penalty
        expect(page.locator("#execution-weight")).to_have_text("0.00")
        page.locator("#gate").uncheck()
        expect(page.locator("#stat-held")).to_have_text("0")
        expect(page.locator("#chart-saving")).to_contain_text("0.000")
        page.locator("#defaults").click()
        assert int(page.locator("#stat-held").inner_text()) > 0

        page.locator(".pr-card").first.click()
        expect(page.locator("#pr-dialog")).to_be_visible()
        expect(page.locator("#pr-detail")).to_contain_text("Governance flags")
        assert page.locator("#pr-detail a").get_attribute("href").startswith("https://github.com/")
        page.keyboard.press("Escape")

        with page.expect_download() as download:
            page.locator("#export").click()
        download.value.save_as(RESULTS / "scores.csv")
        with (RESULTS / "scores.csv").open(encoding="utf-8-sig", newline="") as stream:
            scores = list(csv.DictReader(stream))
        assert len(scores) == 200
        assert len(scores[0]["revision"]) == 40
        assert {"governance_weight", "scope", "decision", "penalty"} <= scores[0].keys()

        page.locator('[data-scope="control"]').click()
        assert page.locator("#position").inner_text().startswith("0 /")
        page.locator("#step").click()
        expect(page.locator("#stat-control")).to_have_text("1")
        page.locator('[data-scope="all"]').click()
        seek(page, 85)
        page.wait_for_timeout(400)
        page.screenshot(path=str(RESULTS / "desktop.png"), full_page=True)

        page.locator("#method-button").click()
        expect(page.locator("#method-dialog")).to_be_visible()
        expect(page.locator("#method-dialog")).to_contain_text("30 days")
        page.keyboard.press("Escape")

        # Load the latest release through the same controls used in a classroom.
        page.locator("#data-button").click()
        page.locator("#source").select_option("latest")
        page.locator("#load").click()
        expect(page.locator("#play")).to_be_enabled(timeout=180000)
        expect(page.locator("#stat-source")).to_contain_text("Latest AIDev")
        expect(page.locator("#position")).to_have_text("4 / 200")

        # Reload its exact window with every external network request blocked in
        # the browser. The server cache is separately covered by offline tests.
        page.route(re.compile(r"https://.*"), lambda route: route.abort())
        page.locator("#data-button").click()
        page.locator("#load").click()
        expect(page.locator("#play")).to_be_enabled(timeout=60000)
        expect(page.locator("#notice")).to_contain_text("Opened from local cache")

        page.set_viewport_size({"width": 390, "height": 844})
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")
        page.wait_for_timeout(400)
        page.screenshot(path=str(RESULTS / "mobile.png"), full_page=True)
        page.locator("#data-button").click()
        expect(page.locator("#data-dialog")).to_be_visible()
        assert page.locator("#data-dialog").bounding_box()["width"] < 390
        page.keyboard.press("Escape")
        browser.close()
    assert not errors, errors
    print("Browser checks passed on real paper/latest AIDev windows, including desktop and mobile layouts.")


if __name__ == "__main__":
    main()
