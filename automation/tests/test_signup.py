import random

import pytest
from playwright.sync_api import Page

from automation.config.settings import (
    BUSINESS_CSV_URL,
    CATEGORIES,
    INDIVIDUAL_CSV_URL,
    MAILOSAUR_BUSINESS_EMAIL,
    MAILOSAUR_INDIVIDUAL_EMAIL,
    NO_SUBMIT_TIMEOUT_MS,
    OTP_TIMEOUT_MS,
    SIGNUP_URL,
)
from automation.pages.signup_page import SignupPage
from automation.testdata.csvreader import read_csv_data
from automation.utils.assertions import assert_signup_result
from automation.utils.otp_handler import get_otp, get_otp_checkpoint, validate_inbox_connection


def _build_signup_params():
    params = []
    sources = [
        ("Individual", "individual", INDIVIDUAL_CSV_URL, pytest.mark.individual),
        ("Business", "business", BUSINESS_CSV_URL, pytest.mark.business),
    ]
    for account_type, key, csv_url, type_mark in sources:
        for row in read_csv_data(csv_url):
            params.append(
                pytest.param(
                    account_type,
                    key,
                    row,
                    id=f"{key}_{row['TEST CASE']}",
                    marks=[type_mark],
                )
            )
    return params


@pytest.mark.signup
@pytest.mark.order(2)
@pytest.mark.parametrize("account_type, category_key, data", _build_signup_params())
def test_signup(
    request,
    page: Page,
    account_type: str,
    category_key: str,
    data: dict,
    capture_test_screenshot,
):
    signup = SignupPage(page)

    signup.open(SIGNUP_URL)
    signup.select_account_type(account_type)

    category = (data.get("CATEGORY") or "").strip() or random.choice(
        CATEGORIES[category_key]
    )
    request.node.user_properties.append(("selected_category", category))
    signup.select_category(category)

    expected = data.get("EXPECTED RESULT", "").strip().casefold()
    wait_for_enabled = expected.startswith(
        ("allow signup", "go to the verify email screen")
    )
    test_email = ""
    if wait_for_enabled:
        if category_key == "business":
            test_email = MAILOSAUR_BUSINESS_EMAIL
            email_env = "MAILOSAUR_BUSINESS_EMAIL"
        else:
            test_email = MAILOSAUR_INDIVIDUAL_EMAIL
            email_env = "MAILOSAUR_INDIVIDUAL_EMAIL"

        if not test_email:
            raise ValueError(
                f"{email_env} is required, or set MAILOSAUR_SERVER_ID "
                "to use the default Mailosaur address."
            )

        data["EMAIL ADDRESS"] = test_email
        validate_inbox_connection()

    if category_key == "business":
        signup.fill_business_form(data)
    else:
        signup.fill_individual_form(data)

    if expected.startswith("not redirecting to next page"):
        original_url = page.url
        submitted = signup.submit()
        result = signup.wait_for_result(timeout=NO_SUBMIT_TIMEOUT_MS)
        capture_test_screenshot(
            page,
            result.error_text or signup.validation_error_text(),
        )
        assert submitted or signup.has_invalid_fields()
        assert page.url == original_url
        assert not result.otp_shown
        return

    accept_terms = "do not check t" not in data.get("DESCRIPTION", "").strip().casefold()
    if wait_for_enabled:
        otp_checkpoint = get_otp_checkpoint()

    submitted = signup.submit(
        accept_terms=accept_terms,
        wait_for_enabled=wait_for_enabled,
    )
    if not wait_for_enabled:
        assert_signup_result(signup, data, submitted, capture_test_screenshot)
        return

    if not submitted:
        error = signup.validation_error_text()
        capture_test_screenshot(page, error)
        raise AssertionError(
            f"[{data['TEST CASE']}] Valid signup form did not submit. "
            f"{error or 'No validation message was displayed.'}"
        )

    result = signup.wait_for_result(timeout=OTP_TIMEOUT_MS)
    if not result.otp_shown:
        capture_test_screenshot(page, result.error_text)
        raise AssertionError(
            "Expected the email verification screen after signup, but observed: "
            f"{result.error_text or 'no OTP screen or error message'}"
        )

    otp = get_otp(test_email, otp_checkpoint)
    signup.enter_otp(otp)
    signup.complete_signup_onboarding()
    capture_test_screenshot(page)
