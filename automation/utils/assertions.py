import re
#any : Allows a variable to accept any data type.
#callable : Represents something that can be called like a function.
# optional : Indicates that a variable can be of a specified type or None.
from typing import Any, Callable, Optional
from automation.config.settings import ERROR_TIMEOUT_MS, OTP_TIMEOUT_MS

# Type alias for a function that captures a screenshot. It describes an optional screenshot function.
ScreenshotFn = Optional[Callable[[Any, str], None]]


# Cleans a value and converts it into a string.
def _clean(value: Any) -> str:
    return str(value or "").strip()

# Normalizes text by removing non-alphanumeric characters and converting it to lowercase.
def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9\s]", "", _clean(text).lower())

# Extracts the expected signup message from the expected result.
def _extract_expected_signup_message(expected_result: str) -> str:
    match = re.search(r"\((.+)\)", expected_result)
    return match.group(1).strip() if match else ""

# Decides whether a login test is expected to succeed or fail.
def _resolve_login_outcome(data: dict[str, str]) -> str:
    expected_msg = _clean(data.get("EXPECTED MESSAGE")).upper()
    if "REDIRECT TO HOME PAGE" in expected_msg:
        return "SUCCESS"
    if expected_msg:
        return "FAILURE"
    return _clean(data.get("EXPECTED STATUS")).upper()

# Decides whether a signup test is expected to succeed or fail.
def _resolve_signup_outcome(data: dict[str, str]) -> str:
    expected_res = _clean(data.get("EXPECTED RESULT")).casefold()
    if expected_res.startswith(("allow signup", "go to the verify email")):
        return "SUCCESS"
    if expected_res.startswith("throw an error"):
        return "FAILURE"
    return _clean(data.get("EXPECTED STATUS")).upper()


# Common Assertion & Screenshot Helpers
# Captures a screenshot if a screenshot function is available.
def _take_screenshot(capture_fn: ScreenshotFn, page: Any, error_msg: str = "") -> None:
    if capture_fn:
        capture_fn(page, error_msg)

# Asserts that the observed error message matches the expected message.
def _assert_message_matches(test_case: str, expected_msg: str, observed_error: str) -> None:
    if not expected_msg:
        return

    norm_expected = _normalize_text(expected_msg)
    norm_observed = _normalize_text(observed_error)

    assert norm_expected in norm_observed, (
        f"[{test_case}] Expected error '{expected_msg}', "
        f"but got '{observed_error or 'No error message displayed'}'"
    )


# Login Assertions
def assert_login_result(
    login: Any,
    data: dict[str, str],
    submitted: bool,
    capture_test_screenshot: ScreenshotFn = None,
) -> None:
    test_case = data["TEST CASE"]
    expected_outcome = _resolve_login_outcome(data)
    expected_msg = _clean(data.get("EXPECTED MESSAGE"))

    # Case A: Login button was disabled
    if not submitted:
        error_msg = login.validation_error_text()
        _take_screenshot(capture_test_screenshot, login.page, error_msg)

        assert expected_outcome == "FAILURE", (
            f"[{test_case}] Login button was disabled for expected SUCCESS."
        )
        assert login.has_invalid_fields() or error_msg, (
            f"[{test_case}] No login validation error was found."
        )
        return

    # Case B: Form was submitted
    result = login.wait_for_result(expected_message=expected_msg)
    _take_screenshot(capture_test_screenshot, login.page, result.error_text)

    if expected_outcome == "SUCCESS":
        assert result.success, (
            f"[{test_case}] Login failed (did not reach /home). "
            f"Website error: '{result.error_text or 'No error message displayed'}'"
        )
    else:
        assert not result.success, (
            f"[{test_case}] Expected login failure, but user was logged in."
        )
        _assert_message_matches(test_case, expected_msg, result.error_text)


# Signup Assertions
def assert_signup_result(
    signup: Any,
    data: dict[str, str],
    submitted: bool,
    capture_test_screenshot: ScreenshotFn = None,
) -> None:
    test_case = data["TEST CASE"]
    expected_outcome = _resolve_signup_outcome(data)
    expected_res = _clean(data.get("EXPECTED RESULT"))
    expected_msg = _clean(data.get("EXPECTED MESSAGE")) or _extract_expected_signup_message(expected_res)

    assert expected_outcome in {"SUCCESS", "FAILURE"}, (
        f"[{test_case}] Unsupported signup expected result '{expected_res}'."
    )

    # Case A: Signup succeeded (form submitted & expected SUCCESS)
    if submitted and expected_outcome == "SUCCESS":
        result = signup.wait_for_result(expected_msg, timeout=OTP_TIMEOUT_MS)
        observed_error = result.error_text or signup.validation_error_text()

        assert result.otp_shown, (
            f"[{test_case}] Expected 'Please verify your Email ID' screen, "
            f"but got error: '{observed_error or 'No error message displayed'}'"
        )
        signup.page.locator("input:visible").first.wait_for(state="visible", timeout=3_000)
        _take_screenshot(capture_test_screenshot, signup.page)
        return

    # Case B: Signup failed (either submit button was disabled OR submitted with expected FAILURE)
    result = signup.wait_for_result(expected_msg, timeout=ERROR_TIMEOUT_MS)
    has_invalid = signup.has_invalid_fields()
    observed_error = result.error_text or signup.validation_error_text()

    if not submitted and not observed_error and has_invalid:
        observed_error = "Invalid form field"

    _take_screenshot(capture_test_screenshot, signup.page, observed_error)

    if not submitted:
        assert expected_outcome == "FAILURE", (
            f"[{test_case}] Submit button disabled for expected SUCCESS."
        )

    assert not result.otp_shown, (
        f"[{test_case}] Expected signup failure, but OTP screen appeared."
    )
    assert observed_error or has_invalid, (
        f"[{test_case}] Expected error '{expected_msg}', "
        f"but no error message was displayed on screen."
    )

    if observed_error and observed_error != "Invalid form field":
        _assert_message_matches(test_case, expected_msg, observed_error)