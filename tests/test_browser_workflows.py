import threading
from http.server import ThreadingHTTPServer

import pytest

import web_app
from web_app import RogueCircuitRequestHandler, WebCommandCenter


@pytest.mark.parametrize("width,height", [(1280, 800), (390, 844)])
def test_live_readiness_and_equity_feedback_in_browser(tmp_path, monkeypatch, width, height):
    playwright = pytest.importorskip("playwright.sync_api")
    center = WebCommandCenter(
        tmp_path / "ledger.sqlite3",
        tmp_path / "vault.json",
        tmp_path / "vault.key",
    )
    monkeypatch.setattr(web_app, "APP_STATE", center)
    server = ThreadingHTTPServer(("127.0.0.1", 0), RogueCircuitRequestHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        with playwright.sync_playwright() as driver:
            browser = driver.chromium.launch(headless=True)
            try:
                page = browser.new_page(viewport={"width": width, "height": height})
                page.goto(f"http://127.0.0.1:{server.server_port}/")
                page.locator("#tab-readiness").click()
                assert page.locator("#view-readiness").is_visible()
                assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")
                assert page.locator("#readiness-checklist .readiness-group").count() == 4

                page.locator("#check-live-account-button").click()
                page.locator("#live-account-check-detail").get_by_text(
                    "Permissions unverified", exact=False
                ).wait_for()

                page.locator("#check-live-equity-button").click()
                playwright.expect(page.locator("#live-equity-check-result")).to_have_attribute(
                    "data-tone", "error"
                )
                assert "Kraken" in page.locator("#live-equity-check-result").inner_text()
                assert page.locator("#live-equity-check-result").get_attribute("data-tone") == "error"

                page.locator("#tab-portfolio").click()
                page.locator("#tab-readiness").click()
                assert page.locator("#live-equity-check-result").get_attribute("data-tone") == "error"
                playwright.expect(page.locator("#check-live-equity-button")).to_be_enabled()
            finally:
                browser.close()
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        center.daily_scheduler.stop()
        center.equity_scheduler.stop()
