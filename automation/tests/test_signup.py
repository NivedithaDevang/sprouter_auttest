import random
import sys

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
from automation.utils.otp_handler import (
    get_otp,
    get_otp_checkpoint,
    validate_inbox_connection,
)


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


@pytest.mark.parametrize(
    "account_type, category_key, expected_email, fill_method",
    [
        (
            "Individual",
            "individual",
            "individual@example.test",
            "fill_individual_form",
        ),
        (
            "Business",
            "business",
            "business@example.test",
            "fill_business_form",
        ),
    ],
)
def test_successful_signup_verifies_otp_before_finishing(
    monkeypatch,
    account_type,
    category_key,
    expected_email,
    fill_method,
):
    from types import SimpleNamespace

    from automation.pages.signup_page import SignupResult

    class FakeSignup:
        def __init__(self):
            self.calls = []

        def open(self, _url):
            self.calls.append("open")

        def select_account_type(self, _account_type):
            self.calls.append("select_account_type")

        def select_category(self, _category):
            self.calls.append("select_category")

        def fill_individual_form(self, _data):
            self.calls.append("fill_individual_form")

        def fill_business_form(self, _data):
            self.calls.append("fill_business_form")

        def submit(self, **kwargs):
            assert kwargs["wait_for_enabled"]
            self.calls.append("submit")
            return True

        def wait_for_result(self, **_kwargs):
            self.calls.append("wait_for_otp_screen")
            return SignupResult(otp_shown=True)

        def enter_otp(self, otp):
            assert otp == "123456"
            self.calls.append("enter_otp")

        def complete_signup_onboarding(self):
            self.calls.append("finish_onboarding")

    fake_signup = FakeSignup()
    events = []
    email_setting = (
        "MAILOSAUR_BUSINESS_EMAIL"
        if category_key == "business"
        else "MAILOSAUR_INDIVIDUAL_EMAIL"
    )
    module = sys.modules[__name__]
    monkeypatch.setattr(module, "SignupPage", lambda _page: fake_signup)
    monkeypatch.setattr(module, email_setting, expected_email)
    monkeypatch.setattr(
        module,
        "validate_inbox_connection",
        lambda: events.append(("validate",)),
    )
    monkeypatch.setattr(
        module,
        "get_otp_checkpoint",
        lambda: events.append(("checkpoint",)) or "checkpoint",
    )
    monkeypatch.setattr(
        module,
        "get_otp",
        lambda recipient, received_after: events.append(
            ("get_otp", recipient, received_after)
        )
        or "123456",
    )

    request = SimpleNamespace(node=SimpleNamespace(user_properties=[]))
    data = {
        "TEST CASE": "TC29",
        "EXPECTED RESULT": "Allow signup",
        "DESCRIPTION": "All valid credentials",
        "CATEGORY": "Hospitality" if category_key == "business" else "Creator",
        "USERNAME": "test-user",
        "EMAIL ADDRESS": "sheet@example.test",
        "PASSWORD": "ValidPassword1!",
        "CONFIRM PASSWORD": "ValidPassword1!",
        "FIRST NAME": "Test",
        "LAST NAME": "User",
        "BUSINESS NAME": "Test Business",
    }
    screenshots = []

    test_signup(
        request,
        object(),
        account_type,
        category_key,
        data,
        lambda *_args: screenshots.append("captured"),
    )

    assert data["EMAIL ADDRESS"] == expected_email
    assert fake_signup.calls == [
        "open",
        "select_account_type",
        "select_category",
        fill_method,
        "submit",
        "wait_for_otp_screen",
        "enter_otp",
        "finish_onboarding",
    ]
    assert events == [
        ("validate",),
        ("checkpoint",),
        ("get_otp", expected_email, "checkpoint"),
    ]
    assert screenshots == ["captured"]


class FakeLocator:
    def __init__(self, events, name):
        self.events = events
        self.name = name

    def wait_for(self, state, timeout):
        assert state == "visible"
        assert timeout > 0
        if self.name.startswith("step:"):
            self.events.append(self.name)

    def click(self):
        self.events.append(self.name)


class FakePage:
    def __init__(self):
        self.events = []

    def get_by_text(self, text):
        assert hasattr(text, "pattern")
        return FakeLocator(self.events, f"step:{text.pattern}")

    def locator(self, selector):
        return FakeLocator(self.events, selector)

    def get_by_role(self, _role, name, exact):
        assert exact
        return FakeLocator(self.events, name)


def test_onboarding_skips_suggestions_then_finishes_step_guide():
    page = FakePage()

    SignupPage(page).complete_signup_onboarding()

    steps = [rf"step:\b{step}\s+of\s+8(?:\s+steps)?\b" for step in range(1, 9)]
    expected_events = ["#skipButton", steps[0]]
    for next_step in steps[1:]:
        expected_events.extend(["Next", next_step])
    expected_events.append("Done")
    assert page.events == expected_events
