"""Optional IMAP check that stops follow-ups after a prospect replies.

Unconfigured IMAP is a no-op so the manual status_update.py path still
works. A connection or login failure is reported and does not raise.
"""

import email
import imaplib
import logging
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from email import policy

from agents.suppression import add_suppression, is_unsubscribe_request

log = logging.getLogger(__name__)

_REPLY_NOTE = "Reply detected via IMAP"
_UNSUB_NOTE = (
    "Unsubscribe request via IMAP. Added to the suppression list. "
    "Follow-ups stopped. Opt-out is effective immediately."
)


@dataclass(frozen=True)
class ImapSettings:
    host: str
    port: int
    user: str
    password: str
    use_ssl: bool
    folder: str


def _raw(name: str) -> str:
    return os.getenv(name, "").strip()


def imap_settings() -> ImapSettings | None:
    host = _raw("IMAP_HOST")
    user = _raw("IMAP_USER")
    password = os.getenv("IMAP_PASSWORD")
    password = "" if password is None else password.strip()
    if not host or not user or not password:
        return None
    port_raw = _raw("IMAP_PORT")
    port = int(port_raw) if port_raw else 993
    use_ssl = _raw("IMAP_SSL").lower() not in {"0", "false", "no", "off"} if _raw("IMAP_SSL") else True
    folder = _raw("IMAP_FOLDER") or "INBOX"
    return ImapSettings(host, port, user, password, use_ssl, folder)


def connect(settings: ImapSettings):
    if settings.use_ssl:
        client = imaplib.IMAP4_SSL(settings.host, settings.port)
    else:
        client = imaplib.IMAP4(settings.host, settings.port)
        client.starttls()
    client.login(settings.user, settings.password)
    return client


def _message_ids(client, address: str) -> list[str]:
    typ, data = client.search(None, "FROM", f'"{address}"')
    if typ != "OK" or not data or data[0] is None:
        return []
    raw = data[0]
    if isinstance(raw, bytes):
        text = raw.decode(errors="replace")
    else:
        text = str(raw)
    return [item for item in text.split() if item]


def _matching_text(client, address: str) -> tuple[bool, str]:
    """Return whether mail from this address exists, and the text we could read."""
    ids = _message_ids(client, address)
    if not ids:
        return False, ""
    fetch = getattr(client, "fetch", None)
    if fetch is None:
        log.info(
            "IMAP client cannot fetch message text for %s. "
            "The reply stops follow-ups, but unsubscribe wording was not read.",
            address,
        )
        return True, ""
    chunks: list[str] = []
    for msg_id in ids:
        try:
            typ, data = fetch(msg_id, "(BODY.PEEK[])")
        except Exception as exc:
            log.warning("IMAP fetch failed for %s: %s", address, exc)
            continue
        if typ != "OK":
            continue
        text = _text_from_fetch(data)
        if text:
            chunks.append(text)
    return True, "\n".join(chunks)


def _text_from_fetch(data) -> str:
    texts: list[str] = []
    for raw in _candidate_bytes(data):
        try:
            message = email.message_from_bytes(raw, policy=policy.default)
        except Exception:
            log.debug("IMAP payload was not a message", exc_info=True)
            continue
        subject = str(message.get("subject") or "")
        body = _plain_body(message)
        if not subject and not body and not message.keys():
            continue
        texts.append(f"{subject}\n{body}")
    return "\n".join(texts)


def _candidate_bytes(data) -> list[bytes]:
    found: list[bytes] = []
    for item in data or []:
        parts = item if isinstance(item, tuple) else (item,)
        for part in parts:
            if isinstance(part, (bytes, bytearray)) and (b"\n" in part or b"\r" in part):
                found.append(bytes(part))
    return found


def _plain_body(message) -> str:
    chunks: list[str] = []
    if message.is_multipart():
        for part in message.walk():
            kind = part.get_content_type()
            if kind not in {"text/plain", "text/html"}:
                continue
            chunks.append(_decode_part(part, html=kind == "text/html"))
        return "\n".join(chunk for chunk in chunks if chunk)
    kind = message.get_content_type()
    return _decode_part(message, html=kind == "text/html")


def _decode_part(part, *, html: bool) -> str:
    payload = part.get_payload(decode=True)
    if isinstance(payload, bytes):
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
    elif isinstance(payload, str):
        text = payload
    else:
        return ""
    if html:
        text = re.sub(r"<[^>]+>", " ", text)
    return text.strip()


def detect_replies(conn: sqlite3.Connection, client_factory=None) -> dict:
    """Mark contacted leads as replied when their address appears in IMAP.

    Returns a result dict. `configured` is false when IMAP is unset.
    `error` is set when a configured mailbox could not be read. Neither
    case raises.
    """
    settings = imap_settings()
    if settings is None:
        log.info(
            "IMAP is not configured. Reply detection skipped. "
            "Mark replies with status_update.py."
        )
        return {
            "configured": False,
            "checked": 0,
            "replied": 0,
            "note": "IMAP not configured. Use status_update.py to mark replies.",
        }

    factory = client_factory or connect
    try:
        client = factory(settings)
    except Exception as exc:
        log.warning("IMAP connection failed: %s", exc)
        return {"configured": True, "checked": 0, "replied": 0, "error": str(exc)}

    try:
        return _scan(conn, client, settings.folder)
    except Exception as exc:
        log.warning("IMAP scan failed: %s", exc)
        return {"configured": True, "checked": 0, "replied": 0, "error": str(exc)}
    finally:
        try:
            client.logout()
        except Exception:
            log.debug("IMAP logout failed", exc_info=True)


def _scan(conn: sqlite3.Connection, client, folder: str) -> dict:
    conn.row_factory = sqlite3.Row
    client.select(folder, readonly=True)
    rows = conn.execute(
        """
        SELECT id, email FROM leads
        WHERE email IS NOT NULL AND trim(email) != ''
          AND status IN ('contacted', 'ghosted')
        """
    ).fetchall()
    checked = 0
    replied = 0
    addresses: list[str] = []
    dry_run = os.getenv("DRY_RUN", "").strip().lower() in {"1", "true", "yes", "on"}
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    for row in rows:
        address = str(row["email"]).strip()
        checked += 1
        found, text = _matching_text(client, address)
        if not found:
            continue
        addresses.append(address)
        replied += 1
        unsubscribe = is_unsubscribe_request(text)
        if dry_run:
            if unsubscribe:
                log.info("DRY RUN would suppress %s and stop follow-ups.", address)
            else:
                log.info("DRY RUN would mark %s replied.", address)
            continue
        note = _REPLY_NOTE
        if unsubscribe:
            add_suppression(
                "email",
                address,
                reason="IMAP unsubscribe request",
                source="imap",
                conn=conn,
            )
            note = _UNSUB_NOTE
            log.info(
                "Unsubscribe request from %s. Address suppressed and follow-ups stopped.",
                address,
            )
        conn.execute(
            """
            UPDATE leads
            SET status = 'replied',
                replied_at = ?,
                notes = CASE
                    WHEN notes IS NULL OR notes = '' THEN ?
                    ELSE notes
                END
            WHERE id = ?
            """,
            (now, note, row["id"]),
        )
        if not unsubscribe:
            log.info("Reply detected from %s. Follow-ups stopped.", email)
    if not dry_run:
        conn.commit()
    return {
        "configured": True,
        "checked": checked,
        "replied": replied,
        "addresses": addresses,
        "dry_run": dry_run,
    }
