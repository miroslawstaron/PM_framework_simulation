"""Exercise the app through its normal UI using real, cached AIDev records.

Run a server on localhost:8000 first. Initial data downloads require internet.
Screenshots and downloaded CSVs are written under ignored test-results/.
"""

import csv
from pathlib import Path
import re
import sys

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
        expect(page.locator("#penalty-chart circle[data-pr]")).to_have_count(4)
        assert not page.evaluate("document.documentElement.scrollWidth > innerWidth")

        page.locator("#reset").click()
        expect(page.locator("#position")).to_have_text("0 / 200")
        expect(page.locator("#penalty-chart circle[data-pr]")).to_have_count(0)
        page.locator("#step").click()
        expect(page.locator("#position")).to_have_text("1 / 200")
        point = page.locator("#penalty-chart circle[data-pr]").first
        point.hover(force=True)
        expect(page.locator("#penalty-chart .chart-tooltip")).to_be_visible()
        expect(page.locator("#penalty-chart .chart-tooltip")).to_contain_text("P(M)")
        page.locator("#speed").select_option("10")
        page.locator("#play").click()
        page.wait_for_function("Number(document.querySelector('#seek').value) >= 10")
        page.locator("#play").click()
        assert page.locator("#play").inner_text() == "▶ Play"

        seek(page, 200)
        expect(page.locator("#penalty-chart circle[data-pr]")).to_have_count(200)
        expect(page.locator("#replay-status")).to_contain_text("Complete")
        assert int(page.locator("#stat-control").inner_text()) > 0
        assert int(page.locator("#stat-held").inner_text()) > 0
        expect(page.locator("#next-page")).to_be_enabled()
        page.locator("#next-page").click()
        expect(page.locator("#ledger-page")).to_have_text("2 / 25")
        page.locator("#previous-page").click()

        original_penalty = page.locator("#stat-penalty").inner_text()
        original_path = page.locator("#penalty-chart path").get_attribute("d")
        page.locator("#weight").fill("1")
        assert page.locator("#stat-penalty").inner_text() != original_penalty
        assert page.locator("#penalty-chart path").get_attribute("d") != original_path
        expect(page.locator("#execution-weight")).to_have_text("0.00")
        page.locator("#gate").uncheck()
        expect(page.locator("#stat-held")).to_have_text("0")
        expect(page.locator("#chart-saving")).to_contain_text("0.000")
        expect(page.locator("#penalty-chart [data-threshold]")).to_have_count(0)
        page.locator("#defaults").click()
        assert int(page.locator("#stat-held").inner_text()) > 0
        expect(page.locator('#penalty-chart [data-threshold="0.6"]')).to_have_count(1)

        for control, phrase in [("weight", "Execution weight"), ("kappa", "Structural premium"), ("gate", "historically merged"), ("threshold", "Lower values")]:
            page.locator(f"#{control}").hover()
            expect(page.locator("#parameter-tooltip")).to_be_visible()
            expect(page.locator("#parameter-tooltip")).to_contain_text(phrase)
        page.locator("#kappa").focus()
        expect(page.locator("#parameter-tooltip")).to_contain_text("Structural premium")

        page.locator("#method-button").click()
        expect(page.locator("#framework-scenarios")).to_contain_text("Prioritize delivery speed")
        page.locator('[data-scenario="speed"]').click()
        expect(page.locator("#weight-value")).to_have_text("0.20")
        expect(page.locator("#gate")).not_to_be_checked()
        page.locator("#method-button").click()
        page.locator('[data-scenario="governance"]').click()
        expect(page.locator("#weight-value")).to_have_text("0.80")
        expect(page.locator("#threshold-value")).to_have_text("0.40")
        expect(page.locator("#gate")).to_be_checked()
        page.locator("#defaults").click()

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

        # Repository selection queries the release, then recalculates a model
        # from that repository's PRs with independently retained settings.
        page.locator("#repository-button").click()
        expect(page.locator(".repository-list button").first).to_be_visible(timeout=180000)
        expect(page.locator("#all-repositories")).to_have_attribute("aria-pressed", "true")
        expect(page.locator("#all-repositories-count")).to_contain_text("932,791 PRs")
        counts = lambda: [int(text.split()[0].replace(",", "")) for text in page.locator(".repository-count").all_text_contents()]
        assert counts() == sorted(counts(), reverse=True)
        page.locator("#repository-sort").select_option("prs_asc")
        expect(page.locator(".repository-count").first).to_have_text("1 PR")
        assert counts() == sorted(counts())
        page.locator("#repository-sort").select_option("name")
        expect(page.locator(".repository-list button").first).to_be_visible(timeout=60000)
        names = page.locator(".repository-choice-name").all_text_contents()
        assert names == sorted(names, key=str.lower)
        page.locator("#repository-sort").select_option("prs_desc")
        expect(page.locator(".repository-list button").first).to_be_visible(timeout=60000)
        page.locator("#repository-next").click()
        expect(page.locator("#repository-range")).to_contain_text("51–100")
        page.locator("#repository-search").fill("no-such-repository-zzzzzzzzz")
        expect(page.locator("#repository-results-status")).to_have_text("No repositories match this search.")
        page.locator("#repository-search").fill("bolt-foundry/bolt-foundry")
        repository = page.locator('.repository-list [data-repository="bolt-foundry/bolt-foundry"]')
        expect(repository).to_be_visible(timeout=60000)
        expect(repository.locator(".repository-count")).to_have_text("582 PRs")
        repository.click()
        expect(page.locator("#play")).to_be_enabled(timeout=180000)
        expect(page.locator("#repository-name")).to_have_text("bolt-foundry/bolt-foundry")
        expect(page.locator("#model-scope")).to_have_text("bolt-foundry/bolt-foundry")
        seek(page, 200)
        assert all("bolt-foundry/bolt-foundry" in text for text in page.locator(".repo-line").all_text_contents())
        page.locator("#weight").fill("0.85")
        page.locator("#kappa").fill("0.4")
        with page.expect_download() as download:
            page.locator("#export").click()
        download.value.save_as(RESULTS / "repository-scores.csv")
        with (RESULTS / "repository-scores.csv").open(encoding="utf-8-sig", newline="") as stream:
            repo_scores = list(csv.DictReader(stream))
        assert len(repo_scores) == 200
        assert {row["model_repository"] for row in repo_scores} == {"bolt-foundry/bolt-foundry"}
        assert {row["repo_url"] for row in repo_scores} == {"https://api.github.com/repos/bolt-foundry/bolt-foundry"}
        page.wait_for_timeout(400)
        page.screenshot(path=str(RESULTS / "repository-desktop.png"), full_page=True)

        page.locator("#repository-button").click()
        page.locator("#all-repositories").click()
        expect(page.locator("#play")).to_be_enabled(timeout=60000)
        expect(page.locator("#repository-name")).to_have_text("All repositories")
        expect(page.locator("#weight-value")).to_have_text("0.60")
        expect(page.locator("#kappa-value")).to_have_text("0.25")
        page.locator("#repository-button").click()
        page.locator("#repository-search").fill("bolt-foundry/bolt-foundry")
        repository.click()
        expect(page.locator("#play")).to_be_enabled(timeout=60000)
        expect(page.locator("#weight-value")).to_have_text("0.85")
        expect(page.locator("#kappa-value")).to_have_text("0.40")
        expect(page.locator("#notice")).to_contain_text("Opened from local cache")
        page.locator("#repository-button").click()
        page.locator("#all-repositories").click()
        expect(page.locator("#play")).to_be_enabled(timeout=60000)

        if "--full-download" in sys.argv:
            # Verify that the full-data option persists all 932,791 paper PRs,
            # then reads additional replay pages from that complete local file.
            page.locator("#data-button").click()
            page.locator("#limit").select_option("all")
            page.locator("#load").click()
            expect(page.locator("#play")).to_be_enabled(timeout=600000)
            expect(page.locator("#notice")).to_contain_text("Entire release cached")
            expect(page.locator("#position")).to_have_text("4 / 2,000")
            page.locator("#next-window").click()
            expect(page.locator("#play")).to_be_enabled(timeout=60000)
            expect(page.locator("#notice")).to_contain_text("source rows 2,000–3,999 of 932,791")
            page.locator("#data-button").click()
            expect(page.locator("#dataset-download-link")).to_be_visible()
            response = page.request.get("http://127.0.0.1:8000" + page.locator("#dataset-download-link").get_attribute("href"), headers={"Range": "bytes=0-3"})
            assert response.status == 206
            assert response.body() == b"PAR1"
            assert response.headers["content-range"].endswith("/330776130")
            page.locator("#limit").select_option("200")
            page.locator("#offset").fill("0")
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
        page.locator("#repository-button").click()
        expect(page.locator("#repository-dialog")).to_be_visible()
        expect(page.locator(".repository-list button").first).to_be_visible(timeout=180000)
        assert page.locator("#repository-dialog").bounding_box()["width"] < 390
        page.screenshot(path=str(RESULTS / "repository-mobile.png"))
        page.keyboard.press("Escape")
        # The prior server version returned strings. Loading that response while
        # updating the running app must still render a selectable repository.
        repository_route = re.compile(r"/api/repositories\?")
        page.route(repository_route, lambda route: route.fulfill(json={"repositories": ["legacy/repository"], "total": 1, "offset": 0, "limit": 50}))
        page.locator("#repository-button").click()
        expect(page.locator('.repository-choice[data-repository="legacy/repository"]')).to_be_visible()
        expect(page.locator(".repository-count")).to_have_text("Count unavailable")
        expect(page.locator("#repository-results-status")).not_to_contain_text("Cannot read")
        page.keyboard.press("Escape")
        page.unroute(repository_route)
        browser.close()
    assert not errors, errors
    print("Browser checks passed on real paper/latest AIDev windows, including desktop and mobile layouts.")


if __name__ == "__main__":
    main()
