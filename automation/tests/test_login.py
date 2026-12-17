
import pytest

from automation.pages.login_page import LoginPage
from automation.testdata.testdata import get_login_test_data


# Fetch test cases from Google Sheets
login_test_cases = get_login_test_data()


@pytest.mark.parametrize(
    "test_data",
    login_test_cases,
    ids=[row["TEST CASE"] for row in login_test_cases]
)
def test_login(page, test_data):

    login_page = LoginPage(page)

    # Open Sprouter login page
    login_page.open()

    # Enter data from Google Sheets
    login_page.login(
        test_data["USERNAME"],
        test_data["PASSWORD"]
    )

    # Verify expected result
    expected_message = test_data["EXPECTED MESSAGE"]

    if expected_message == "REDIRECT TO HOME PAGE":
        assert "/login" not in page.url
    else:
        assert expected_message.lower() in page.locator("body").inner_text().lower()
