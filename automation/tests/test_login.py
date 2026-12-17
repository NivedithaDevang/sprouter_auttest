import pytest
from playwright.sync_api import Page

from automation.config.settings import LOGIN_CSV_URL, LOGIN_URL
from automation.pages.login_page import LoginPage
from automation.testdata.csvreader import read_csv_data
from automation.utils.assertions import assert_login_result


@pytest.mark.parametrize(
    "data",
    read_csv_data(LOGIN_CSV_URL),
    ids=lambda data: data["TEST CASE"]
)
@pytest.mark.login
@pytest.mark.order(1)
def test_login(page: Page, data, capture_test_screenshot):
    login = LoginPage(page)
    login.open(LOGIN_URL)
    login.fill_login_form(data)

    submitted = login.submit()
    assert_login_result(login, data, submitted, capture_test_screenshot)