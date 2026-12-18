import re
from dataclasses import dataclass

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeoutError, expect

from automation.config.settings import (
    DEFAULT_TIMEOUT_MS,
    ERROR_READ_TIMEOUT_MS,
    ERROR_SELECTORS,
    OTP_HEADING,
    OTP_TIMEOUT_MS,
)


@dataclass
class SignupResult:
    otp_shown: bool
    error_text: str = ""


class SignupPage:

    def __init__(self, page: Page):
        self.page = page

    def open(self, url):
        self.page.goto(url)

    def select_account_type(self, account_type):
        self.page.get_by_text(account_type, exact=True).click()

    def select_category(self, category):
        matches = self.page.get_by_text(
            category,
            exact=True,
        )

        for index in range(matches.count()):
            match = matches.nth(index)
            if match.is_visible():
                match.click()
                return

        raise RuntimeError(f"Category '{category}' is not visible")

    def fill_individual_form(self, data):
        self.page.locator("#firstname:visible").fill(data["FIRST NAME"])
        self.page.locator("#lastname:visible").fill(data["LAST NAME"])
        self.page.locator("#username:visible").fill(data["USERNAME"])
        self.page.locator("#email:visible").fill(data["EMAIL ADDRESS"])
        self.page.locator("#password:visible").fill(data["PASSWORD"])
        self.page.locator("#password_confirmation:visible").fill(
            data["CONFIRM PASSWORD"]
        )

    def fill_business_form(self, data):
        self.page.locator("#first_name:visible").fill(data["BUSINESS NAME"])
        self.page.locator("#username:visible").fill(data["USERNAME"])
        self.page.locator("#email:visible").fill(data["EMAIL ADDRESS"])
        self.page.locator("#password:visible").fill(data["PASSWORD"])
        self.page.locator("#password_confirmation:visible").fill(
            data["CONFIRM PASSWORD"]
        )

    def submit(self, accept_terms: bool = True, wait_for_enabled: bool = False):
        terms = self.page.locator("#termscondition")
        if accept_terms:
            terms.check()
        else:
            terms.uncheck()

        submit_button = self.page.locator("#submitBtn")

        if wait_for_enabled:
            expect(submit_button).to_be_enabled(timeout=DEFAULT_TIMEOUT_MS)
        elif not submit_button.is_enabled():
            return False

        if self.has_invalid_fields():
            self.page.locator("input:visible").evaluate_all(
                "(elements) => elements.find((element) => !element.checkValidity())?.reportValidity()"
            )
            return False

        submit_button.click(no_wait_after=True)
        return True

    def has_invalid_fields(self):
        return self.page.locator("input:visible").evaluate_all(
            "(elements) => elements.some((element) => !element.checkValidity())"
        )

    def validation_error_text(self):
        return "\n".join(
            self.page.locator("input:visible:invalid").evaluate_all(
                "(inputs) => inputs.map((input) => input.validationMessage).filter(Boolean)"
            )
        )

    def _otp_heading(self):
        return self.page.get_by_text(
            re.compile(re.escape(OTP_HEADING), re.IGNORECASE)
        ).first

    def _error_locator(self, expected_text=""):
        css = ", ".join(f"{s}:visible" for s in ERROR_SELECTORS)
        errors = self.page.locator(css).filter(has_text=re.compile(r"\S"))

        if expected_text:
            errors = errors.or_(
                self.page.get_by_text(expected_text, exact=False)
            )
        return errors

    def wait_for_result(self, expected_text="", timeout=OTP_TIMEOUT_MS):
        """Returns as soon as the OTP screen OR an error message is visible and settled."""
        otp = self._otp_heading()
        errors = self._error_locator(expected_text)

        try:
            otp.or_(errors).first.wait_for(state="visible", timeout=timeout)
        except PlaywrightTimeoutError:
            return SignupResult(otp_shown=False)

        if otp.is_visible():
            try:
                self.page.wait_for_load_state("networkidle", timeout=3_000)
            except PlaywrightTimeoutError:
                pass
            self.page.wait_for_timeout(500)
            return SignupResult(otp_shown=True)

        try:
            text = errors.first.inner_text(timeout=ERROR_READ_TIMEOUT_MS).strip()
        except PlaywrightTimeoutError:
            text = ""
        return SignupResult(otp_shown=False, error_text=text)

    def enter_otp(self, otp):
        if not re.fullmatch(r"\d{6}", otp):
            raise ValueError("The signup OTP must contain exactly six digits")

        boxes = self.page.locator("#otpBoxes .otp-box")
        boxes.first.wait_for(state="visible", timeout=OTP_TIMEOUT_MS)
        if boxes.count() != len(otp):
            raise AssertionError(
                f"Expected {len(otp)} OTP boxes, found {boxes.count()}."
            )

        boxes.first.click()
        self.page.keyboard.type(otp)
        entered_digits = boxes.evaluate_all(
            "(boxes) => boxes.map((box) => "
            "'value' in box ? box.value : (box.textContent || '').trim())"
        )
        if "".join(entered_digits) != otp:
            raise AssertionError("The signup OTP was not entered correctly.")

        self.page.locator("#nextBtn").click()

    def _wait_for_guide_step(self, step):
        step_text = self.page.get_by_text(
            re.compile(rf"\b{step}\s+of\s+8(?:\s+steps)?\b", re.IGNORECASE)
        )
        step_text.wait_for(state="visible", timeout=OTP_TIMEOUT_MS)

    def complete_signup_onboarding(self):
        skip_button = self.page.locator("#skipButton")
        skip_button.wait_for(state="visible", timeout=OTP_TIMEOUT_MS)
        skip_button.click()

        self._wait_for_guide_step(1)
        next_button = self.page.get_by_role("button", name="Next", exact=True)
        for step in range(1, 8):
            next_button.wait_for(state="visible", timeout=OTP_TIMEOUT_MS)
            next_button.click()
            self._wait_for_guide_step(step + 1)

        done_button = self.page.get_by_role("button", name="Done", exact=True)
        done_button.wait_for(state="visible", timeout=OTP_TIMEOUT_MS)
        done_button.click()