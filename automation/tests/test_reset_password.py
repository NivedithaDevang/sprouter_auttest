import pytest
from playwright.sync_api import BrowserContext, Page

from automation.config.settings import (
    DEFAULT_TIMEOUT_MS,
    LOGIN_URL,
    PASSWORD_RESET_URL,
    RESET_EMAIL,
    RESET_PASSWORD_CSV_URL,
)
from automation.pages.login_page import LoginPage
from automation.pages.reset_password_page import ResetPasswordPage
from automation.testdata.csvreader import read_csv_data
from automation.utils.gmail_imap import GmailIMAPInbox


def _expects_reset_success(data):
    expected_result = data.get("EXPECTED RESULT", "").strip().casefold()
    if expected_result:
        if any(
            phrase in expected_result
            for phrase in ("not redirect", "does not redirect", "not successful")
        ):
            return False
        return "redirect" in expected_result or "success" in expected_result

    status = data.get("EXPECTED STATUS", "").strip().casefold()
    if status in {"success", "successful", "true", "positive", "200", "201"}:
        return True
    if status in {
        "fail", "failed", "failure", "false", "negative", "error", "400", "422"
    }:
        return False
    raise ValueError(
        f"[{data.get('TEST CASE', 'reset password')}] "
        f"Unsupported expected status/result: "
        f"{data.get('EXPECTED STATUS', '')!r} / {data.get('EXPECTED RESULT', '')!r}"
    )


_RESET_PASSWORD_CASES = sorted(
    read_csv_data(RESET_PASSWORD_CSV_URL), key=_expects_reset_success
)


def _email_from(data):
    email = data.get("EMAIL", data.get("EMAIL ADDRESS", "")).strip() or RESET_EMAIL
    if not email:
        raise ValueError(
            "Reset test email is missing: add an EMAIL column to the reset CSV "
            "or set RESET_EMAIL in .env."
        )
    return email


@pytest.fixture(scope="module")
def page(context: BrowserContext):
    email = _email_from(_RESET_PASSWORD_CASES[0])
    page = context.new_page()
    page.set_default_timeout(DEFAULT_TIMEOUT_MS)
    try:
        login = LoginPage(page)
        login.open(LOGIN_URL)
        login.click_forgot_password()
        page.wait_for_url(PASSWORD_RESET_URL)

        reset_password = ResetPasswordPage(page)
        reset_password.fill_email(email)

        with GmailIMAPInbox(email) as inbox:
            latest_uid = inbox.latest_uid()
            request_submitted = reset_password.submit()
            assert request_submitted, "The reset-link request could not be submitted."
            reset_link = inbox.wait_for_reset_link(latest_uid, PASSWORD_RESET_URL)

        reset_password.open(reset_link)
        yield page
    finally:
        page.close()


@pytest.mark.parametrize(
    "data",
    _RESET_PASSWORD_CASES,
    ids=lambda data: data["TEST CASE"],
)
@pytest.mark.reset
@pytest.mark.reset_password
@pytest.mark.order(3)
def test_reset_password(page: Page, data, capture_test_screenshot):
    expects_reset_success = _expects_reset_success(data)
    reset_password = ResetPasswordPage(page)
    reset_password.fill_reset_password_form(data)
    submitted = reset_password.submit()
    if submitted:
        result = reset_password.wait_for_result(LOGIN_URL)
    else:
        result = reset_password.wait_for_result(LOGIN_URL, timeout=1_000)

    capture_test_screenshot(page, result.error_text)
    assert result.success is expects_reset_success, (
        f"[{data['TEST CASE']}] Expected reset completion "
        f"{'to redirect to login' if expects_reset_success else 'to remain unsuccessful'}, "
        f"but observed success={result.success}. Error: "
        f"{result.error_text or 'No error message displayed'}"
    )
    if not expects_reset_success:
        assert result.error_text or result.invalid_fields, (
            f"[{data['TEST CASE']}] Reset failed without a visible validation error."
        )