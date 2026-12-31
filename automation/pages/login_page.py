import re
from dataclasses import dataclass

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError

from automation.config.settings import (
    DEFAULT_TIMEOUT_MS,
    ERROR_READ_TIMEOUT_MS,
    ERROR_SELECTORS,
    ERROR_TIMEOUT_MS,
    LOGIN_URL,
)
# Simple container to return whether login succeeded and any error message shown
@dataclass
class LoginResult:
    success: bool
    error_text: str = ""


class LoginPage:

    def __init__(self, page: Page):
        self.page = page

    def open(self, url):
        self.page.goto(
        url,
        wait_until="domcontentloaded",
        timeout=60000
    )

    def click_forgot_password(self):
        self.page.get_by_text(
            re.compile(r"forgot\s*password", re.IGNORECASE)
        ).first.click()

    def fill_login_form(self, data):
        self.page.locator("#email:visible").fill(data.get("USERNAME", ""))
        self.page.locator("#password:visible").fill(data.get("PASSWORD", ""))

    def submit(self):
        login_button = self.page.locator('button[type="submit"]:visible')

        # Stop if the submit button is disabled
        if not login_button.is_enabled():
            return False

    # If HTML5 validation fails (e.g., empty required fields), trigger browser tooltips and stop
        if self.has_invalid_fields():
            self.page.locator("form#login").evaluate(
                "(form) => form.reportValidity()"
            )
            #Asks the browser to check form validity and display its native validation message.
            return False
        
    # Click submit without waiting for a full page reload
        login_button.click(no_wait_after=True)
        return True
    
    # Return True if any input fails built-in 
    # browser validation (required, email format, etc.)
    def has_invalid_fields(self):
        return self.page.locator("input:invalid").count() > 0

#This function collects all the browser's validation messages 
# and returns them as readable text.
    def validation_error_text(self):
        return "\n".join(
            self.page.locator("input:invalid").evaluate_all(
                "(inputs) => inputs.map((input) => input.validationMessage).filter(Boolean)"
            )
        )

#The underscore in _error_locator indicates that this is intended as an internal helper function.
#This function prepares a locator that can identify website error messages, 
# even when the error is not inside your predefined error elements.
    def _error_locator(self, expected_message=""):
        base_selectors = list(ERROR_SELECTORS) + [
            '[role="alert"]',
            '[role="status"]',
            '.toast',
            '.toast-message',
            '[data-sonner-toast]',
            '.error',
            '.error-message',
            '.alert-danger',
        ]
        # Remove duplicates while keeping order
        unique_selectors = list(dict.fromkeys(base_selectors))
        css = ", ".join(f"{s}:visible" for s in unique_selectors)
        errors = self.page.locator(css).filter(has_text=re.compile(r"\S"))

        if expected_message:
            errors = errors.or_(
                self.page.get_by_text(
                    re.compile(re.escape(expected_message.strip()), re.IGNORECASE)
                )
            )
        return errors

    def wait_for_result(
        self,
        expected_status="",
        expected_message="",
        timeout=DEFAULT_TIMEOUT_MS,
    ):
        """Wait for either /home redirect or a visible website error message."""
        import time

        errors = self._error_locator(expected_message)
        deadline = time.monotonic() + (timeout / 1000.0)

        while time.monotonic() < deadline:
            # 1. Check if login succeeded and redirected
            if "/home" in self.page.url:
                return LoginResult(success=True)

            # 2. Check if any error element is now visible
            try:
                if errors.first.is_visible():
                    text = errors.first.inner_text(timeout=ERROR_READ_TIMEOUT_MS).strip()
                    if text:
                        return LoginResult(success=False, error_text=text)
            except PlaywrightTimeoutError:
                pass

            self.page.wait_for_timeout(250)

        return LoginResult(success=False, error_text="")