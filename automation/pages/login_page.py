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
        css = ", ".join(f"{s}:visible" for s in ERROR_SELECTORS)
        errors = self.page.locator(css).filter(has_text=re.compile(r"\S"))

        if expected_message:
            errors = errors.or_(
                self.page.get_by_text(expected_message, exact=False)
            )
        return errors

    def wait_for_result(
        self,
        expected_status="",
        expected_message="",
        timeout=DEFAULT_TIMEOUT_MS,
    ):
        """Passes if URL reaches /home; otherwise captures website error within 3s."""
        errors = self._error_locator(expected_message)

        try:
            errors.first.wait_for(state="visible", timeout=ERROR_TIMEOUT_MS)
            text = errors.first.inner_text(timeout=ERROR_READ_TIMEOUT_MS).strip()
            return LoginResult(success=False, error_text=text)
        except PlaywrightTimeoutError:
            pass

        try:
            self.page.wait_for_url("**/home*", timeout=timeout)
            return LoginResult(success=True)
        except PlaywrightTimeoutError:
            return LoginResult(success=False, error_text="")