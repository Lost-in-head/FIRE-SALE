"""
Database layer for FIRE-SALE.

Handles connection, initialization, and safe schema migrations.
All agent modules call get_connection() and run migrate_db() independently,
so the schema evolves gracefully regardless of run order.
"""

import sqlite3
import os
import logging
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH  = os.getenv("LEADS_DB_PATH", str(BASE_DIR / "data" / "fire_sale_leads.sqlite3"))

log = logging.getLogger(__name__)


def database_path() -> str:
    """Resolve the sqlite file at call time so tests can point LEADS_DB_PATH elsewhere."""
    return os.getenv("LEADS_DB_PATH", str(BASE_DIR / "data" / "fire_sale_leads.sqlite3"))


def get_connection() -> sqlite3.Connection:
    path = database_path()
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")   # safer for concurrent access
    return conn


def init_db() -> None:
    """Create the leads table if it doesn't exist, then run migrations."""
    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("""
    CREATE TABLE IF NOT EXISTS leads (
        id             INTEGER PRIMARY KEY AUTOINCREMENT,
        name           TEXT,
        email          TEXT UNIQUE,
        business_name  TEXT,
        status         TEXT DEFAULT 'new',
        created_at     TIMESTAMP DEFAULT CURRENT_TIMESTAMP
    )
    """)

    conn.commit()
    migrate_db(conn)
    conn.close()


def migrate_db(conn: sqlite3.Connection) -> None:
    """
    Idempotent: add any missing columns to the leads table.
    Safe to call multiple times — skips columns that already exist.
    """
    cursor = conn.cursor()
    cursor.execute("PRAGMA table_info(leads)")
    existing = {row[1] for row in cursor.fetchall()}

    additions = {
        # Qualification columns (Lead Gen Agent)
        "website_url":      "TEXT",
        "qualify_score":    "INTEGER",
        "qualify_verdict":  "TEXT",
        "qualify_flags":    "TEXT",
        "qualify_action":   "TEXT",
        "qualify_summary":  "TEXT",
        "qualified_at":     "TIMESTAMP",

        # Outreach columns (Outreach + Follow-Up Agents)
        "email_subject":    "TEXT",
        "email_body":       "TEXT",
        "last_outreach_at": "TIMESTAMP",
        "follow_up_count":  "INTEGER DEFAULT 0",

        # Closer columns
        "call_brief_path":  "TEXT",
        "call_brief_at":    "TIMESTAMP",

        # Notes
        "notes":            "TEXT",

        # Prospector identity. email stays nullable so a business can be
        # stored before a contact address is known. SQLite UNIQUE allows
        # multiple NULLs, so leads without an email do not collide.
        "source":           "TEXT",
        "source_id":        "TEXT",
        "city":             "TEXT",
        "phone":            "TEXT",
        "address":          "TEXT",
        "prospected_at":    "TIMESTAMP",

        # Which campaign and named area produced the lead, and which
        # configured target it matched. replied_at stops follow-ups.
        "business_type":    "TEXT",
        "campaign":         "TEXT",
        "area":             "TEXT",
        "replied_at":       "TIMESTAMP",

        # How the lead may be contacted. Consumers and intent posts are
        # never cold-emailed. inbound_quote is consent to reply.
        "contact_channel":  "TEXT",
        "lead_type":        "TEXT",
        "consent":          "TEXT",
        "external_url":     "TEXT",
        "excerpt":          "TEXT",
        "website_score":    "INTEGER",
        "website_flags":    "TEXT",
        "lat":              "REAL",
        "lon":              "REAL",

        # Set when a stored lead is kept but must not be scored or contacted.
        # The row stays so the reason is visible. filter_reason is a short code.
        "filter_reason":    "TEXT",
        "filtered_at":      "TIMESTAMP",
    }

    for col, dtype in additions.items():
        if col not in existing:
            cursor.execute(f"ALTER TABLE leads ADD COLUMN {col} {dtype}")
            log.debug("Migration: added column '%s %s'", col, dtype)

    # Same OSM object (or the same id from another provider) is one lead.
    cursor.execute("""
        CREATE UNIQUE INDEX IF NOT EXISTS idx_leads_source_identity
        ON leads(source, source_id)
        WHERE source IS NOT NULL AND source_id IS NOT NULL
    """)

    # CASL opt-out. kind is "email" or "domain". value is stored casefolded.
    cursor.execute("""
        CREATE TABLE IF NOT EXISTS suppressions (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            kind        TEXT NOT NULL,
            value       TEXT NOT NULL,
            reason      TEXT,
            source      TEXT,
            created_at  TEXT NOT NULL,
            UNIQUE(kind, value)
        )
    """)

    cursor.execute("""
        CREATE TABLE IF NOT EXISTS alerts (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            source      TEXT NOT NULL,
            source_id   TEXT NOT NULL,
            area        TEXT,
            event_type  TEXT,
            title       TEXT,
            summary     TEXT,
            url         TEXT,
            issued_at   TEXT,
            recorded_at TEXT,
            UNIQUE(source, source_id)
        )
    """)

    conn.commit()


def checkpoint_db() -> None:
    """Fold the WAL into the main file so a later cache save is complete."""
    conn = get_connection()
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    init_db()
    print(f"Database initialised at: {database_path()}")
    
