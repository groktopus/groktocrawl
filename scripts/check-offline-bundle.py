"""Open the extracted hostile fixture with Playwright and observe network attempts."""

import os
import sys
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

from playwright.sync_api import sync_playwright

root = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(root), str(root / "agent-svc")]
from tests.unit.test_offline_bundle import FIRST, SECOND, offline


def main() -> None:
    with TemporaryDirectory() as directory, sync_playwright() as driver:
        with ZipFile(BytesIO(offline.build_bundle([FIRST, SECOND]))) as bundle:
            bundle.extractall(directory)
        browser = driver.chromium.launch(channel=os.getenv("CHROME_CHANNEL"))
        page = browser.new_page()
        attempts = []
        page.on(
            "request",
            lambda req: (
                attempts.append(req.url) if not req.url.startswith("file:") else None
            ),
        )
        page.on(
            "dialog", lambda dialog: (attempts.append(dialog.message), dialog.dismiss())
        )
        page.route("https://**/*", lambda route: route.abort())
        page.route("http://**/*", lambda route: route.abort())
        page.goto((Path(directory) / "index.html").as_uri())
        page.locator("li a").first.click(timeout=3000)
        page.get_by_text("Read next", exact=True).click(timeout=3000)
        page.wait_for_load_state("networkidle")
        assert page.url.endswith("/sources/0002/index.html")
        assert "Next" in page.locator("body").inner_text()
        assert not attempts, attempts
        browser.close()
        print("Offline navigation passed with zero network requests or dialogs")


if __name__ == "__main__":
    main()
