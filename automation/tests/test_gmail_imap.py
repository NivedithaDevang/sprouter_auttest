from email.message import EmailMessage

from automation.utils.gmail_imap import _extract_reset_link


def test_extract_reset_link_from_gmail_message():
    message = EmailMessage()
    message.set_content("Use this link to reset your password.")
    message.add_alternative(
        '<a href="/reset-password?token=test-token">Reset password</a>',
        subtype="html",
    )

    assert _extract_reset_link(
        message, "https://app.example.test/password/reset"
    ) == "https://app.example.test/reset-password?token=test-token"


def test_extract_reset_link_rejects_external_host():
    message = EmailMessage()
    message.set_content(
        "https://attacker.example.test/reset-password?token=test-token"
    )

    assert (
        _extract_reset_link(message, "https://app.example.test/password/reset")
        is None
    )
