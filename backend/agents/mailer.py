"""Outbound email with a safe test-mode redirect and configurable SMTP.

TEST_MODE defaults to on. While it is on, every message is sent to
TEST_RECIPIENT and the prospect address is only printed in the subject
and body. Real recipients are used only when TEST_MODE is explicitly off.
DRY_RUN never reaches this module's send function.

Every message this module sends gets the same CASL footer and unsubscribe
headers. Live commercial mail is refused when sender identification is
missing. Test mode still redirects and still shows the footer.
"""

import logging
import os
import smtplib
from dataclasses import dataclass
from email.mime.text import MIMEText

from agents.suppression import suppression_reason

log = logging.getLogger(__name__)

_IDENTITY_VARS = ("SENDER_NAME", "SENDER_BUSINESS", "SENDER_ADDRESS", "SENDER_CONTACT")


def _raw(name: str) -> str:
    return os.getenv(name, "").strip()


def _enabled(name: str, *, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def dry_run_enabled() -> bool:
    return _enabled("DRY_RUN", default=False)


def test_mode_enabled() -> bool:
    """Blank or unset TEST_MODE stays on so a first run cannot email prospects."""
    return _enabled("TEST_MODE", default=True)


def test_recipient() -> str:
    return _raw("TEST_RECIPIENT")


def missing_identity() -> list[str]:
    """CASL sender-identification settings that are blank or unset."""
    return [name for name in _IDENTITY_VARS if not _raw(name)]


def _identity_refusal(missing: list[str]) -> str:
    return (
        "Refusing to send commercial email because sender identification is incomplete. "
        "Missing " + ", ".join(missing) + ". "
        "Set SENDER_NAME, SENDER_BUSINESS, SENDER_ADDRESS, and SENDER_CONTACT. "
        "CASL requires the sender's name, business name, mailing address, and a contact email or phone."
    )


def describe_outbound_policy() -> str:
    if dry_run_enabled():
        return "Outbound policy: DRY_RUN. No email will be sent."
    if test_mode_enabled():
        recipient = test_recipient() or "(missing TEST_RECIPIENT — sends will be refused)"
        return (
            "Outbound policy: TEST_MODE. Every message is redirected to "
            f"{recipient}. Prospects are not emailed."
        )
    text = (
        "Outbound policy: LIVE. TEST_MODE is explicitly off, so messages "
        "go to the prospect."
    )
    gaps = missing_identity()
    if gaps:
        text += (
            " Refusing commercial email until sender identification is set. Missing "
            + ", ".join(gaps)
            + "."
        )
    return text


def assert_outbound_allowed() -> None:
    """Raise before a stage sends, so a bad setup cannot leak a real email."""
    if dry_run_enabled():
        return
    if test_mode_enabled():
        if not test_recipient():
            raise EnvironmentError(
                "TEST_MODE is on but TEST_RECIPIENT is empty. "
                "Refusing to email prospects."
            )
        return
    missing = [
        name
        for name in ("EMAIL_ADDRESS", "EMAIL_APP_PASSWORD", "SMTP_HOST")
        if not _raw(name)
    ]
    gaps = missing_identity()
    problems = []
    if missing:
        problems.append("Cannot send email. Missing " + ", ".join(missing) + ".")
    if gaps:
        problems.append(_identity_refusal(gaps))
    if problems:
        message = " ".join(problems)
        log.error("%s", message)
        raise EnvironmentError(message)


class SuppressedRecipient(Exception):
    """The intended recipient is on the suppression list. Nothing was sent."""

    def __init__(self, email: str, reason: str):
        self.email = email
        self.reason = reason
        super().__init__(f"Not sending to {email}: suppressed ({reason}).")


def _looks_like_email(value: str) -> bool:
    if value.count("@") != 1:
        return False
    local, domain = value.split("@")
    return bool(local) and "." in domain and _header_safe(value)


def _header_safe(value: str) -> bool:
    return "\n" not in value and "\r" not in value and " " not in value


def _opt_out_line(contact: str) -> str:
    line = 'To stop these emails, reply to this message with the word "unsubscribe"'
    if _looks_like_email(contact):
        line += f', or email {contact} with the subject "unsubscribe"'
    line += ". Opt-out requests are honoured immediately, within the 10 business days CASL allows."
    return line


def compliance_footer() -> str:
    """Identification and opt-out text appended to every outbound message."""
    name = _raw("SENDER_NAME")
    business = _raw("SENDER_BUSINESS")
    address = _raw("SENDER_ADDRESS")
    contact = _raw("SENDER_CONTACT")
    lines = ["--"]
    if name:
        lines.append(name)
    if business:
        lines.append(business)
    if address:
        lines.append(address)
    if contact:
        lines.append(f"Contact: {contact}")
    if name and business:
        lines.append(f"This message is from {name} on behalf of {business}.")
    missing = missing_identity()
    if missing:
        lines.append(
            "Sender identification is incomplete for a live commercial send. Missing "
            + ", ".join(missing)
            + "."
        )
    lines.append(_opt_out_line(contact))
    return "\n".join(lines)


def _with_footer(body: str) -> str:
    footer = compliance_footer()
    text = body or ""
    if text.rstrip().endswith(footer):
        return text
    return text.rstrip() + "\n\n" + footer


def unsubscribe_headers() -> dict[str, str]:
    """List-Unsubscribe, plus the one-click header when an https URL is set.

    List-Unsubscribe-Post is only valid for an https URI (RFC 8058). A mailto
    link does not get that header. There is no hosted endpoint unless
    UNSUBSCRIBE_URL is set to one.
    """
    headers: dict[str, str] = {}
    parts: list[str] = []
    https = _raw("UNSUBSCRIBE_URL")
    one_click = False
    if https:
        if https.lower().startswith("https://") and _header_safe(https):
            parts.append(f"<{https}>")
            one_click = True
        else:
            log.warning(
                "UNSUBSCRIBE_URL is not an https URL, so it was left off "
                "List-Unsubscribe and List-Unsubscribe-Post was not added. "
                "One-click unsubscribe needs a hosted https endpoint."
            )
    mailbox = _raw("EMAIL_ADDRESS")
    if _looks_like_email(mailbox):
        parts.append(f"<mailto:{mailbox}?subject=unsubscribe>")
    if parts:
        headers["List-Unsubscribe"] = ", ".join(parts)
    if one_click:
        headers["List-Unsubscribe-Post"] = "List-Unsubscribe=One-Click"
    return headers


@dataclass(frozen=True)
class Delivery:
    to: str
    subject: str
    body: str
    intended_to: str


def prepare_delivery(
    to_email: str,
    subject: str,
    body: str,
    *,
    lead_name: str = "",
    business: str = "",
) -> Delivery:
    """Return the message that should actually be handed to SMTP."""
    intended = to_email.strip()
    body = _with_footer(body)
    if not test_mode_enabled():
        return Delivery(to=intended, subject=subject, body=body, intended_to=intended)
    recipient = test_recipient()
    if not recipient:
        raise EnvironmentError(
            "TEST_MODE is on but TEST_RECIPIENT is empty. "
            "Refusing to email prospects."
        )
    who = lead_name.strip() or "the contact"
    place = business.strip() or "their business"
    banner = (
        "TEST MODE - this message was NOT sent to the prospect.\n"
        f"Intended recipient: {who} <{intended}> at {place}\n"
        "----\n\n"
    )
    return Delivery(
        to=recipient,
        subject=f"[TEST for {intended}] {subject}",
        body=banner + body,
        intended_to=intended,
    )


def _port(name: str, default: int) -> int:
    raw = _raw(name)
    if not raw:
        return default
    return int(raw)


def send_email(
    to_email: str,
    subject: str,
    body: str,
    *,
    lead_name: str = "",
    business: str = "",
    commercial: bool = True,
) -> Delivery:
    """Send one message. Test mode rewrites the recipient first.

    `commercial` is true for prospect outreach and follow-ups. Live commercial
    mail is refused when CASL identification settings are missing. Owner
    notifications such as a weather heads-up pass commercial=False. They still
    get the footer, and a suppressed address is still skipped.
    """
    prepared = prepare_delivery(
        to_email,
        subject,
        body,
        lead_name=lead_name,
        business=business,
    )
    if not test_mode_enabled() and commercial:
        gaps = missing_identity()
        if gaps:
            message = _identity_refusal(gaps)
            log.error("%s", message)
            raise EnvironmentError(message)
    reason = suppression_reason(prepared.intended_to)
    if reason:
        log.info(
            "Not sending to %s. Recipient is suppressed (%s).",
            prepared.intended_to,
            reason,
        )
        raise SuppressedRecipient(prepared.intended_to, reason)
    host = _raw("SMTP_HOST")
    from_email = _raw("EMAIL_ADDRESS")
    password = _raw("EMAIL_APP_PASSWORD")
    from_name = _raw("SENDER_NAME") or "Chris"
    if not host or not from_email or not password:
        missing = [
            name
            for name, value in (
                ("SMTP_HOST", host),
                ("EMAIL_ADDRESS", from_email),
                ("EMAIL_APP_PASSWORD", password),
            )
            if not value
        ]
        raise EnvironmentError(
            "Cannot send email. Missing " + ", ".join(missing) + "."
        )
    message = MIMEText(prepared.body, "plain")
    message["Subject"] = prepared.subject
    message["From"] = f"{from_name} <{from_email}>"
    message["To"] = prepared.to
    for header, value in unsubscribe_headers().items():
        message[header] = value
    if prepared.intended_to != prepared.to:
        message["X-Fire-Sale-Intended-To"] = prepared.intended_to

    with smtplib.SMTP(host, _port("SMTP_PORT", 587), timeout=30) as server:
        server.ehlo()
        if _enabled("SMTP_STARTTLS", default=True):
            server.starttls()
            server.ehlo()
        server.login(from_email, password)
        server.send_message(message)
    return prepared
