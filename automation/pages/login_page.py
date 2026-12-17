
import os
from dotenv import load_dotenv

load_dotenv()


class LoginPage:

    def __init__(self, page):
        self.page = page
        self.login_url = os.getenv("LOGIN_URL")

        # Login form locators
        self.email_input = self.page.locator("#email:visible")
        self.password_input = self.page.locator("#password:visible")
        self.login_button = self.page.locator('button[type="submit"]:visible')

    def open(self):
        self.page.goto(self.login_url)

    def login(self, username, password):
        self.email_input.fill(username)
        self.password_input.fill(password)
        self.login_button.click()
