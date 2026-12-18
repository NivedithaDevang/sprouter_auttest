import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from automation.config.settings import (
    ERROR_READ_TIMEOUT_MS,
    ERROR_SELECTORS,
    ERROR_TIMEOUT_MS,
)


@dataclass
class ResetPasswordResult:
    success: bool
    error_text: str = ""
    invalid_fields: bool = False


class ResetPasswordPage:
    def __init__(self, page: Page):
        self.page = page

    def open(self, url):
        self.page.goto(url)

    def fill_email(self, email):
        self.page.locator('input[name="email"]:visible').fill(email)

    def fill_reset_password_form(self, data):
        self.page.locator("#password:visible").fill(data.get("PASSWORD", ""))
        self.page.locator("#confirmPassword:visible").fill(
            data.get("CONFIRM PASSWORD", "")
        )

    def submit(self):
        submit_button = self.page.locator('button[type="submit"]:visible')
        if not submit_button.is_enabled():
            return False

        if self.has_invalid_fields():
            self.page.locator("form:visible").first.evaluate(
                "(form) => form.reportValidity()"
            )
            return False

        submit_button.click(no_wait_after=True)
        return True

    def has_invalid_fields(self):
        return self.page.locator("input:visible:invalid").count() > 0

    def validation_error_text(self):
        return "\n".join(
            self.page.locator("input:visible:invalid").evaluate_all(
                "(inputs) => inputs.map((input) => input.validationMessage).filter(Boolean)"
            )
        )

    def _visible_error_locator(self):
        selectors = ", ".join(f"{selector}:visible" for selector in ERROR_SELECTORS)
        return self.page.locator(selectors).filter(has_text=re.compile(r"\S"))

    def wait_for_result(self, login_url, timeout=ERROR_TIMEOUT_MS):
        expected = urlsplit(login_url)

        def reached_login(url):
            actual = urlsplit(str(url))
            return (
                actual.scheme == expected.scheme
                and actual.netloc.casefold() == expected.netloc.casefold()
                and actual.path.rstrip("/") == expected.path.rstrip("/")
            )

        try:
            self.page.wait_for_url(reached_login, timeout=timeout)
            return ResetPasswordResult(success=True)
        except PlaywrightTimeoutError:
            pass

        error_text = ""
        errors = self._visible_error_locator()
        try:
            errors.first.wait_for(state="visible", timeout=ERROR_READ_TIMEOUT_MS)
            error_text = errors.first.inner_text().strip()
        except PlaywrightTimeoutError:
            error_text = self.validation_error_text()

        return ResetPasswordResult(
            success=False,
            error_text=error_text,
            invalid_fields=self.has_invalid_fields(),
        )