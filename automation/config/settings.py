
import os
import time
import uuid
from dotenv import load_dotenv

load_dotenv()


def _required(name):
    """Fetch a mandatory variable from .env; stop immediately if missing."""
    value = os.getenv(name)

    if not value:
        raise ValueError(f"{name} is missing in .env")

    return value


def _int(name, default):
    """Fetch a numeric setting from .env as an integer, or use a fallback."""
    try:
        return int(os.getenv(name, default))
    except (ValueError, TypeError):
        return default


def new_mailosaur_email(prefix="test"):
    """Generate a unique Mailosaur catch-all email address."""

    if not MAILOSAUR_SERVER_ID:
        raise ValueError("MAILOSAUR_SERVER_ID is missing in .env")

    tag = f"{int(time.time())}_{uuid.uuid4().hex[:4]}"

    return f"{prefix}_{tag}@{MAILOSAUR_SERVER_ID}.mailosaur.net"

EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
EMAIL_HOST = "smtp.sendgrid.net"
EMAIL_HOST_USER = "apikey"
EMAIL_HOST_PASSWORD = os.getenv("SENDGRID_API_KEY")
EMAIL_PORT = 587
EMAIL_USE_TLS = True
DEFAULT_FROM_EMAIL = os.getenv("SENDGRID_FROM_EMAIL")

SIGNUP_URL = _required("SIGNUP_URL")
LOGIN_URL = _required("LOGIN_URL")

LOGIN_CSV_URL = _required("LOGIN_CSV_URL")
INDIVIDUAL_CSV_URL = _required("INDIVIDUAL_CSV_URL")
BUSINESS_CSV_URL = _required("BUSINESS_CSV_URL")

RESET_PASSWORD_CSV_URL = _required("RESET_PASSWORD_URL")
PASSWORD_RESET_URL = _required("PASSWORD_RESET_URL")

RESET_EMAIL = os.getenv("RESET_EMAIL", "").strip()

RESET_IMAP_USERNAME = os.getenv(
    "RESET_IMAP_USERNAME",
    RESET_EMAIL
).strip()

RESET_IMAP_PASSWORD = os.getenv(
    "RESET_IMAP_PASSWORD",
    ""
).strip()


MAILOSAUR_API_KEY = os.getenv("MAILOSAUR_API_KEY", "").strip()
MAILOSAUR_SERVER_ID = os.getenv("MAILOSAUR_SERVER_ID", "").strip()

MAILOSAUR_INDIVIDUAL_EMAIL = os.getenv(
    "MAILOSAUR_INDIVIDUAL_EMAIL", ""
).strip()

MAILOSAUR_BUSINESS_EMAIL = os.getenv(
    "MAILOSAUR_BUSINESS_EMAIL", ""
).strip()


if MAILOSAUR_SERVER_ID:

    MAILOSAUR_INDIVIDUAL_EMAIL = (
        MAILOSAUR_INDIVIDUAL_EMAIL
        or new_mailosaur_email("individual")
    )

    MAILOSAUR_BUSINESS_EMAIL = (
        MAILOSAUR_BUSINESS_EMAIL
        or new_mailosaur_email("business")
    )


IMAP_HOST = os.getenv(
    "IMAP_HOST",
    os.getenv("GMAIL_IMAP_HOST", "imap.gmail.com")
)

IMAP_PORT = _int(
    "IMAP_PORT", 993)


IMAP_FOLDER = os.getenv("IMAP_FOLDER", "INBOX")


SIGNUP_TEST_EMAIL = os.getenv(
    "SIGNUP_TEST_EMAIL", ""
).strip()

SIGNUP_TEST_GMAIL_PASSWORD = os.getenv(
    "SIGNUP_TEST_GMAIL_PASSWORD", ""
).strip()


BUSINESS_SIGNUP_TEST_EMAIL = os.getenv(
    "BUSINESS_SIGNUP_TEST_EMAIL", ""
).strip()

BUSINESS_SIGNUP_TEST_GMAIL_PASSWORD = os.getenv(
    "BUSINESS_SIGNUP_TEST_GMAIL_PASSWORD", ""
).strip()


RESET_MAIL_SENDER = os.getenv("RESET_MAIL_SENDER", "").strip()

RESET_MAIL_SUBJECT = os.getenv("RESET_MAIL_SUBJECT", "").strip()

RESET_LINK_TEXT_REGEX = os.getenv(
    "RESET_LINK_TEXT_REGEX",
    r"password/reset|reset-password|reset"
)

RESET_MAIL_TIMEOUT_SECONDS = _int(
    "RESET_MAIL_TIMEOUT_SECONDS",
    _int("GMAIL_IMAP_TIMEOUT_SECONDS", 45)
)

RESET_MAIL_POLL_INTERVAL = _int(
    "RESET_MAIL_POLL_INTERVAL", 3
)


DEFAULT_TIMEOUT_MS = _int("DEFAULT_TIMEOUT_MS", 30_000)

OTP_TIMEOUT_MS = _int("OTP_TIMEOUT_MS", 40_000)

ERROR_TIMEOUT_MS = _int("ERROR_TIMEOUT_MS", 8_000)

NO_SUBMIT_TIMEOUT_MS = _int("NO_SUBMIT_TIMEOUT_MS", 5_000)

ERROR_READ_TIMEOUT_MS = _int("ERROR_READ_TIMEOUT_MS", 8_000)



OTP_HEADING = "Please verify your Email ID"


DEFAULT_CATEGORY = {
    "individual": "Creator",
    "business": "Hospitality",
}


CATEGORIES = {
    "individual": [
        "Creator",
        "Music Artist",
        "Athlete",
        "Entrepreneur",
        "Student",
        "Other",
    ],

    "business": [
        "Hospitality",
        "Consumer Products",
        "Storefront",
        "Other",
    ],
}


ERROR_SELECTORS = [
    "[role='alert']",
    ".invalid-feedback",
    ".text-danger",
    ".error",
    ".error-message",
    ".alert-danger",
    ".toast-error",
]


REPORTS_DIR = "reports"
