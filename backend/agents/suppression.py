"""Persistent email and domain suppression for CASL opt-out.

An unsubscribe is applied here as soon as it is recognised. CASL allows
10 business days. This store takes effect on the next send check, which
is immediate for any message that has not already left the process.
"""

import logging
import re
import sqlite3
from datetime import datetime, timezone

from db import get_connection, init_db, migrate_db

log = logging.getLogger(__name__)

_PHRASES = re.compile(
    r"\bun-?subscribe\b"
    r"|\bopt[\s-]?out\b"
    r"|\bremove[\s-]?me\b"
    r"|\bremove\s+us\b"
    r"|\btake\s+(me|us)\s+off\b"
    r"|\bdo\s+not\s+(email|contact|message|mail)\b"
    r"|\bdon'?t\s+(email|contact|message|mail)\b"
    r"|\bstop\s+(emailing|contacting|messaging|sending|all|this)\b"
    r"|\bplease\s+stop\b"
    r"|\bno\s+more\s+emails?\b",
    re.IGNORECASE,
)

# A message that is only one of these is an opt-out. The same words inside
# a longer sentence ("bus stop", "stop by") are not.
_EXACT = {
    "stop",
    "unsubscribe",
    "un subscribe",
    "remove me",
    "opt out",
    "optout",
}


def is_unsubscribe_request(text: str) -> bool:
    """True when a reply asks to stop commercial email."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    if _PHRASES.search(cleaned):
        return True
    compact = re.sub(r"[^a-z]+", " ", cleaned.casefold()).strip()
    return compact in _EXACT


def normalize_email(value: str) -> str:
    return (value or "").strip().casefold()


def normalize_domain(value: str) -> str:
    text = (value or "").strip().casefold()
    if text.startswith("@"):
        text = text[1:]
    if "@" in text:
        text = text.rsplit("@", 1)[-1]
    return text.strip(".")


def _owned_connection() -> sqlite3.Connection:
    init_db()
    return get_connection()


def add_suppression(
    kind: str,
    value: str,
    *,
    reason: str = "",
    source: str = "cli",
    conn: sqlite3.Connection | None = None,
) -> str:
    """Insert one suppression. Returns "added" or "exists"."""
    stored_kind = (kind or "").strip().casefold()
    if stored_kind == "email":
        stored = normalize_email(value)
        if "@" not in stored:
            raise ValueError("email suppression needs an email address")
    elif stored_kind == "domain":
        stored = normalize_domain(value)
        if not stored or "." not in stored:
            raise ValueError("domain suppression needs a domain")
    else:
        raise ValueError("kind must be email or domain")

    owned = conn is None
    db = _owned_connection() if owned else conn
    if not owned:
        migrate_db(db)
    try:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        db.execute("SAVEPOINT casl_add")
        try:
            db.execute(
                """
                INSERT INTO suppressions (kind, value, reason, source, created_at)
                VALUES (?, ?, ?, ?, ?)
                """,
                (stored_kind, stored, reason or "", source or "", now),
            )
        except sqlite3.IntegrityError:
            db.execute("ROLLBACK TO casl_add")
            db.execute("RELEASE casl_add")
            log.info("Suppression already present: %s %s.", stored_kind, stored)
            return "exists"
        db.execute("RELEASE casl_add")
        db.commit()
        log.info("Suppressed %s %s (source=%s).", stored_kind, stored, source or "unspecified")
        return "added"
    finally:
        if owned:
            db.close()


def remove_suppression(
    kind: str,
    value: str,
    conn: sqlite3.Connection | None = None,
) -> bool:
    """Delete one suppression. Returns True when a row was removed."""
    stored_kind = (kind or "").strip().casefold()
    if stored_kind == "email":
        stored = normalize_email(value)
    elif stored_kind == "domain":
        stored = normalize_domain(value)
    else:
        raise ValueError("kind must be email or domain")
    owned = conn is None
    db = _owned_connection() if owned else conn
    if not owned:
        migrate_db(db)
    try:
        cursor = db.execute(
            "DELETE FROM suppressions WHERE kind = ? AND value = ?",
            (stored_kind, stored),
        )
        db.commit()
        removed = cursor.rowcount > 0
        if removed:
            log.info("Removed suppression %s %s.", stored_kind, stored)
        return removed
    finally:
        if owned:
            db.close()


def list_suppressions(conn: sqlite3.Connection | None = None) -> list[dict]:
    owned = conn is None
    db = _owned_connection() if owned else conn
    if not owned:
        migrate_db(db)
    try:
        rows = db.execute(
            """
            SELECT kind, value, reason, source, created_at
            FROM suppressions
            ORDER BY kind, value
            """
        ).fetchall()
        return [
            {
                "kind": row[0],
                "value": row[1],
                "reason": row[2] or "",
                "source": row[3] or "",
                "created_at": row[4],
            }
            for row in rows
        ]
    finally:
        if owned:
            db.close()


def suppression_reason(email: str, conn: sqlite3.Connection | None = None) -> str | None:
    """Why this address must not be emailed, or None when it may be."""
    cleaned = normalize_email(email)
    if "@" not in cleaned:
        return None
    domain = cleaned.rsplit("@", 1)[1]
    owned = conn is None
    db = _owned_connection() if owned else conn
    if not owned:
        migrate_db(db)
    try:
        row = db.execute(
            "SELECT value FROM suppressions WHERE kind = 'email' AND value = ?",
            (cleaned,),
        ).fetchone()
        if row:
            return f"email {row[0]}"
        for (blocked,) in db.execute("SELECT value FROM suppressions WHERE kind = 'domain'"):
            if domain == blocked or domain.endswith("." + blocked):
                return f"domain {blocked}"
        return None
    finally:
        if owned:
            db.close()
