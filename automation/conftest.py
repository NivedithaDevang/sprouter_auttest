
import pytest
from playwright.sync_api import sync_playwright


@pytest.fixture(scope="function")
def browser_page():
    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=False)
        page = browser.new_page()

        yield page

        browser.close()
