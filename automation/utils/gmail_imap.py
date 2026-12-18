import html
import imaplib
import os
import re
import ssl
import time
from email import policy
from email.parser import BytesParser
from email.utils import getaddresses
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

import certifi

from automation.config.settings import (
    IMAP_FOLDER,
    IMAP_HOST,
    IMAP_PORT,
    RESET_LINK_TEXT_REGEX,
    RESET_IMAP_PASSWORD,
    RESET_IMAP_USERNAME,
    RESET_MAIL_POLL_INTERVAL,
    RESET_MAIL_SENDER,
    RESET_MAIL_SUBJECT,
    RESET_MAIL_TIMEOUT_SECONDS,
)

_RESET_LINK_TEXT = re.compile(RESET_LINK_TEXT_REGEX, re.IGNORECASE)
_URL_PATTERN = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.links = []
        self._href = None
        self._text = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            self._href = dict(attrs).get("href")
            self._text = []

    def handle_data(self, data):
        if self._href is not None:
            self._text.append(data)

    def handle_endtag(self, tag):
        if tag.lower() == "a" and self._href is not None:
            self.links.append((self._href, " ".join(self._text)))
            self._href = None
            self._text = []


def _decode_part(part):
    payload = part.get_payload(decode=True)
    if payload is None:
        payload = part.get_payload()
        return payload if isinstance(payload, str) else ""

    charset = part.get_content_charset() or "utf-8"
    try:
        return payload.decode(charset, errors="replace")
    except LookupError:
        return payload.decode("utf-8", errors="replace")


def _message_bodies(message):
    parts = message.walk() if message.is_multipart() else (message,)
    for part in parts:
        if part.get_content_type() in {"text/plain", "text/html"}:
            yield part.get_content_type(), _decode_part(part)


def _extract_reset_link(message, app_url):
    app_parts = urlsplit(app_url)
    if app_parts.scheme not in {"http", "https"} or not app_parts.netloc:
        raise ValueError("The password reset page URL must be an absolute HTTP(S) URL")

    app_origin = f"{app_parts.scheme}://{app_parts.netloc}"
    candidates = []
    for content_type, body in _message_bodies(message):
        if content_type == "text/html":
            parser = _AnchorParser()
            parser.feed(body)
            candidates.extend(
                href
                for href, label in parser.links
                if _RESET_LINK_TEXT.search(f"{href} {label}")
            )
        candidates.extend(_URL_PATTERN.findall(html.unescape(body)))

    for candidate in candidates:
        candidate = html.unescape(candidate).strip().rstrip(".,);]")
        link = urljoin(app_origin, candidate)
        link_parts = urlsplit(link)
        if (
            link_parts.scheme == app_parts.scheme
            and link_parts.netloc.casefold() == app_parts.netloc.casefold()
            and _RESET_LINK_TEXT.search(f"{link_parts.path} {link_parts.query}")
        ):
            return link
    return None


def _is_for_recipient(message, recipient):
    header_values = []
    for name in ("To", "Cc", "Delivered-To", "X-Original-To"):
        header_values.extend(message.get_all(name, []))
    addresses = {
        address.casefold()
        for _, address in getaddresses(header_values)
        if address
    }
    return recipient.strip().casefold() in addresses


def _is_reset_email(message, recipient):
    if not _is_for_recipient(message, recipient):
        return False

    if RESET_MAIL_SENDER:
        sender_headers = message.get_all("From", [])
        sender_addresses = {
            address.casefold()
            for _, address in getaddresses(sender_headers)
            if address
        }
        expected_sender = getaddresses([RESET_MAIL_SENDER])[0][1].casefold()
        if expected_sender:
            if expected_sender not in sender_addresses:
                return False
        elif RESET_MAIL_SENDER.casefold() not in " ".join(sender_headers).casefold():
            return False

    if (
        RESET_MAIL_SUBJECT
        and RESET_MAIL_SUBJECT.casefold()
        not in str(message.get("Subject", "")).casefold()
    ):
        return False

    return True


class GmailIMAPInbox:
    def __init__(self, email_address):
        self.email_address = email_address.strip()
        if not self.email_address:
            raise ValueError("The test case must provide an email address")

        username = RESET_IMAP_USERNAME or os.getenv("IMAP_USERNAME") or self.email_address
        password = RESET_IMAP_PASSWORD or os.getenv("IMAP_PASSWORD", "")
        if not password:
            raise RuntimeError(
                "RESET_IMAP_PASSWORD is required to read the reset email. "
                "Set it in your local .env file."
            )

        try:
            self.connection = imaplib.IMAP4_SSL(
                IMAP_HOST,
                IMAP_PORT,
                ssl_context=ssl.create_default_context(cafile=certifi.where()),
                timeout=RESET_MAIL_TIMEOUT_SECONDS,
            )
            status, _ = self.connection.login(username, password)
            if status != "OK":
                raise RuntimeError("Gmail IMAP authentication failed")
            status, _ = self.connection.select(IMAP_FOLDER, readonly=True)
            if status != "OK":
                raise RuntimeError(f"Could not select IMAP folder {IMAP_FOLDER!r}")
        except (imaplib.IMAP4.error, OSError) as exc:
            raise RuntimeError(
                "Could not connect to IMAP. Verify the host, username, and "
                "password in your local .env file."
            ) from exc

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_value, traceback):
        try:
            self.connection.logout()
        except (imaplib.IMAP4.error, OSError) as exc:
            if exc_type is None:
                raise RuntimeError("Could not close the Gmail IMAP connection") from exc
        return False

    def latest_uid(self):
        status, response = self.connection.uid("search", None, "ALL")
        if status != "OK":
            raise RuntimeError("Could not inspect Gmail inbox messages")
        uids = response[0].split() if response and response[0] else []
        return int(uids[-1]) if uids else 0

    def wait_for_reset_link(self, after_uid, app_url):
        deadline = time.monotonic() + RESET_MAIL_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            self.connection.noop()
            status, response = self.connection.uid(
                "search", None, "UID", f"{after_uid + 1}:*"
            )
            if status != "OK":
                raise RuntimeError("Could not search Gmail for the reset email")

            uids = response[0].split() if response and response[0] else []
            for uid in reversed(uids[-20:]):
                status, fetched = self.connection.uid(
                    "fetch", uid, "(BODY.PEEK[])"
                )
                if status != "OK":
                    raise RuntimeError("Could not read a new Gmail message")
                raw_message = next(
                    (
                        item[1]
                        for item in fetched
                        if isinstance(item, tuple) and isinstance(item[1], bytes)
                    ),
                    None,
                )
                if raw_message is None:
                    continue

                message = BytesParser(policy=policy.default).parsebytes(raw_message)
                if not _is_reset_email(message, self.email_address):
                    continue
                if reset_link := _extract_reset_link(message, app_url):
                    return reset_link

            time.sleep(
                min(
                    max(0.1, RESET_MAIL_POLL_INTERVAL),
                    max(0, deadline - time.monotonic()),
                )
            )

        raise TimeoutError(
            "No new password-reset email for the test address arrived in the "
            f"configured IMAP folder within {RESET_MAIL_TIMEOUT_SECONDS} seconds."
        )