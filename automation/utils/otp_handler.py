import os
import re
from datetime import datetime, timezone
from email.utils import parseaddr
from html.parser import HTMLParser

from mailosaur import MailosaurClient
from mailosaur.models import SearchCriteria

from automation.config.settings import MAILOSAUR_SERVER_ID, OTP_TIMEOUT_MS

DEFAULT_OTP_PATTERN = (
    r"(?:verification[\s-]+code|one[\s-]?time[\s-]+password|otp|code)"
    r"[^0-9]{0,80}(\d{6})\b"
)


class _VisibleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self._ignored_depth = 0

    def handle_starttag(self, tag, _attrs):
        if tag in {"script", "style"}:
            self._ignored_depth += 1

    def handle_endtag(self, tag):
        if tag in {"script", "style"} and self._ignored_depth:
            self._ignored_depth -= 1

    def handle_data(self, data):
        if not self._ignored_depth and data.strip():
            self.parts.append(data.strip())


def _get_client():
    api_key = os.getenv("MAILOSAUR_API_KEY")
    if not api_key:
        raise ValueError("Missing environment variable: MAILOSAUR_API_KEY")
    if not MAILOSAUR_SERVER_ID:
        raise ValueError("Missing environment variable: MAILOSAUR_SERVER_ID")
    return MailosaurClient(api_key)


def get_otp_checkpoint():
    return datetime.now(timezone.utc)


def validate_inbox_connection():
    client = _get_client()
    client.servers.get(MAILOSAUR_SERVER_ID)


def get_otp(recipient, received_after):
    if not recipient:
        raise ValueError("A Mailosaur recipient address is required")
    if received_after.tzinfo is None or received_after.utcoffset() is None:
        raise ValueError("The OTP checkpoint must be timezone-aware")

    expected_sender = os.getenv("OTP_SENDER", "").strip()
    expected_sender = parseaddr(expected_sender)[1].lower() or expected_sender.lower()
    expected_subject = os.getenv("OTP_SUBJECT", "").strip().lower()
    pattern = re.compile(
        os.getenv("OTP_REGEX", DEFAULT_OTP_PATTERN),
        re.IGNORECASE,
    )

    criteria = SearchCriteria()
    criteria.sent_to = recipient
    if expected_sender:
        criteria.sent_from = expected_sender
    if expected_subject:
        criteria.subject = expected_subject

    client = _get_client()
    message = client.messages.get(
        MAILOSAUR_SERVER_ID,
        criteria,
        timeout=OTP_TIMEOUT_MS,
        received_after=received_after,
    )

    sender_addresses = [
        (address.email or "").lower() for address in (message.sender or [])
    ]
    subject = (message.subject or "").lower()
    if expected_sender and not any(
        expected_sender in sender for sender in sender_addresses
    ):
        raise ValueError("OTP email sender did not match OTP_SENDER")
    if expected_subject and expected_subject not in subject:
        raise ValueError("OTP email subject did not match OTP_SUBJECT")

    visible_text = message.text.body if message.text and message.text.body else ""
    if not visible_text and message.html and message.html.body:
        parser = _VisibleTextParser()
        parser.feed(message.html.body)
        visible_text = "\n".join(parser.parts)

    clean_body = re.sub(r"(?<=\d)\s+(?=\d)", "", visible_text)
    match = pattern.search(clean_body)
    if not match:
        raise ValueError("OTP email arrived, but no code matched OTP_REGEX.")

    return match.group(1) if match.lastindex else match.group(0)
