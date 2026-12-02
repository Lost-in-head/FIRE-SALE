"""CASL identification, unsubscribe, and suppression for every send path."""

import logging
import sqlite3
from datetime import datetime, timedelta
from email.message import EmailMessage

import pytest

from agents import mailer


class _FakeSMTP:
    last = None

    def __init__(self, host, port, timeout=30):
        self.host = host
        self.port = port
        self.timeout = timeout
        self.sent = None
        _FakeSMTP.last = self

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def ehlo(self):
        return None

    def starttls(self):
        return None

    def login(self, user, password):
        return None

    def send_message(self, message):
        self.sent = message


def _identity(monkeypatch, *, test_mode, tmp_path, recipient="owner@proton.test"):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "leads.sqlite3"))
    monkeypatch.setenv("TEST_MODE", test_mode)
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("TEST_RECIPIENT", recipient)
    monkeypatch.setenv("EMAIL_ADDRESS", "sender@proton.test")
    monkeypatch.setenv("EMAIL_APP_PASSWORD", "bridge-secret")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", "1025")
    monkeypatch.setenv("SMTP_STARTTLS", "false")
    monkeypatch.setenv("SENDER_NAME", "Chris Example")
    monkeypatch.setenv("SENDER_BUSINESS", "Example Tree Service")
    monkeypatch.setenv("SENDER_ADDRESS", "123 Main Street, Brampton, ON L6X 1A1")
    monkeypatch.setenv("SENDER_CONTACT", "chris@example.test")
    monkeypatch.delenv("UNSUBSCRIBE_URL", raising=False)
    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.last = None


def _payload(message) -> str:
    return message.get_payload()


def test_test_and_live_messages_include_sender_identity_and_opt_out(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="true", tmp_path=tmp_path)
    delivery = mailer.send_email(
        "prospect@shop.test",
        "Hello there",
        "UNIQUE-BODY",
        lead_name="Sam",
        business="Peel Golf Club",
    )
    sent = _FakeSMTP.last.sent
    body = _payload(sent)
    assert sent["To"] == "owner@proton.test"
    assert "[TEST for prospect@shop.test]" in sent["Subject"]
    assert body.index("UNIQUE-BODY") < body.index("Example Tree Service")
    for piece in (
        "Chris Example",
        "Example Tree Service",
        "123 Main Street, Brampton, ON L6X 1A1",
        "chris@example.test",
        "unsubscribe",
    ):
        assert piece in body
    assert "unsubscribe" in delivery.body
    assert sent["List-Unsubscribe"] == "<mailto:sender@proton.test?subject=unsubscribe>"
    assert sent["List-Unsubscribe-Post"] is None

    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    mailer.send_email("prospect@shop.test", "Hello", "UNIQUE-BODY")
    live = _FakeSMTP.last.sent
    assert live["To"] == "prospect@shop.test"
    assert "Example Tree Service" in _payload(live)
    assert "unsubscribe" in _payload(live).casefold()
    assert live["List-Unsubscribe"] == "<mailto:sender@proton.test?subject=unsubscribe>"


def test_https_unsubscribe_url_adds_one_click_header(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    monkeypatch.setenv("UNSUBSCRIBE_URL", "https://optout.example/unsub")
    mailer.send_email("prospect@shop.test", "Hello", "Body")
    sent = _FakeSMTP.last.sent
    header = sent["List-Unsubscribe"]
    assert "<https://optout.example/unsub>" in header
    assert "<mailto:sender@proton.test?subject=unsubscribe>" in header
    assert sent["List-Unsubscribe-Post"] == "List-Unsubscribe=One-Click"


def test_non_https_unsubscribe_url_is_ignored(monkeypatch, tmp_path, caplog):
    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    monkeypatch.setenv("UNSUBSCRIBE_URL", "http://optout.example/unsub")
    with caplog.at_level(logging.WARNING):
        mailer.send_email("prospect@shop.test", "Hello", "Body")
    sent = _FakeSMTP.last.sent
    assert "http://optout.example/unsub" not in (sent["List-Unsubscribe"] or "")
    assert sent["List-Unsubscribe-Post"] is None
    assert "https" in caplog.text.casefold()


def test_live_commercial_send_refuses_when_identity_is_missing(monkeypatch, tmp_path, caplog):
    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    monkeypatch.delenv("SENDER_BUSINESS", raising=False)
    monkeypatch.setenv("SENDER_ADDRESS", "   ")
    with caplog.at_level(logging.ERROR):
        with pytest.raises(EnvironmentError, match="SENDER_BUSINESS") as raised:
            mailer.send_email("prospect@shop.test", "Hello", "Body")
    message = str(raised.value)
    assert "SENDER_ADDRESS" in message
    assert "Refusing" in message
    assert _FakeSMTP.last is None
    assert "SENDER_BUSINESS" in caplog.text
    assert "SENDER_ADDRESS" in caplog.text
    with caplog.at_level(logging.ERROR):
        with pytest.raises(EnvironmentError, match="SENDER_ADDRESS"):
            mailer.assert_outbound_allowed()


def test_test_mode_still_sends_when_identity_is_missing(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="true", tmp_path=tmp_path)
    for name in ("SENDER_NAME", "SENDER_BUSINESS", "SENDER_ADDRESS", "SENDER_CONTACT"):
        monkeypatch.delenv(name, raising=False)
    mailer.assert_outbound_allowed()
    mailer.send_email("prospect@shop.test", "Hello", "UNIQUE-BODY")
    sent = _FakeSMTP.last.sent
    body = _payload(sent)
    assert sent["To"] == "owner@proton.test"
    assert "UNIQUE-BODY" in body
    assert "unsubscribe" in body.casefold()
    assert "SENDER_ADDRESS" in body
    assert "SENDER_BUSINESS" in body


def test_non_commercial_live_send_still_works_without_identity(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    monkeypatch.delenv("SENDER_ADDRESS", raising=False)
    mailer.send_email(
        "owner@proton.test",
        "FIRE-SALE weather alert",
        "Wind warning",
        commercial=False,
    )
    sent = _FakeSMTP.last.sent
    assert sent["To"] == "owner@proton.test"
    assert "Wind warning" in _payload(sent)
    assert "unsubscribe" in _payload(sent).casefold()


def test_live_policy_names_missing_identity(monkeypatch):
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("TEST_MODE", "false")
    monkeypatch.delenv("SENDER_CONTACT", raising=False)
    text = mailer.describe_outbound_policy()
    assert "LIVE" in text
    assert "SENDER_CONTACT" in text


def test_suppressed_recipient_is_not_sent(monkeypatch, tmp_path):
    from agents.suppression import add_suppression

    _identity(monkeypatch, test_mode="true", tmp_path=tmp_path)
    add_suppression("email", "Prospect@Shop.test", reason="asked", source="cli")
    with pytest.raises(mailer.SuppressedRecipient, match="prospect@shop.test"):
        mailer.send_email("prospect@shop.test", "Hello", "Body")
    assert _FakeSMTP.last is None

    _identity(monkeypatch, test_mode="false", tmp_path=tmp_path)
    add_suppression("domain", "@Example.com", source="cli")
    with pytest.raises(mailer.SuppressedRecipient, match="domain"):
        mailer.send_email("person@mail.example.com", "Hello", "Body")
    assert _FakeSMTP.last is None
    mailer.send_email("person@notexample.com", "Hello", "Body")
    assert _FakeSMTP.last.sent["To"] == "person@notexample.com"


def test_suppression_store_and_cli(monkeypatch, tmp_path, capsys):
    import importlib
    import db as db_module
    import suppress

    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "leads.sqlite3"))
    importlib.reload(db_module)
    importlib.reload(suppress)
    from agents.suppression import list_suppressions, suppression_reason

    db_module.init_db()
    conn = db_module.get_connection()
    conn.execute(
        "INSERT INTO leads (name, email, business_name) VALUES ('Ada', 'ada@example.com', 'Ada Studio')"
    )
    conn.commit()
    tables = {
        row[0]
        for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")
    }
    conn.close()
    assert "suppressions" in tables

    assert suppress.main(["add", "--email", "Ada@Example.com", "--reason", "asked"]) == 0
    assert suppress.main(["add", "--domain", "blocked.test"]) == 0
    assert suppress.main(["add", "--email", "ada@example.com"]) == 0
    listed = list_suppressions()
    values = {(row["kind"], row["value"]) for row in listed}
    assert ("email", "ada@example.com") in values
    assert ("domain", "blocked.test") in values
    assert suppression_reason("ADA@example.com")
    assert suppression_reason("a@sub.blocked.test")
    assert suppression_reason("a@other.test") is None

    suppress.main(["list"])
    output = capsys.readouterr().out
    assert "ada@example.com" in output
    assert "blocked.test" in output

    assert suppress.main(["remove", "--email", "ada@example.com"]) == 0
    assert suppression_reason("ada@example.com") is None
    assert suppress.main(["remove", "--email", "ada@example.com"]) == 1
    assert suppress.main(["add"]) == 2
    preserved = db_module.get_connection().execute("SELECT email FROM leads").fetchone()
    assert preserved[0] == "ada@example.com"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Please unsubscribe me", True),
        ("UNSUBSCRIBE", True),
        ("remove-me from this list", True),
        ("please opt out", True),
        ("do not email me again", True),
        ("don't contact me", True),
        ("STOP", True),
        ("stop!!!", True),
        ("please stop emailing", True),
        ("Can we stop by Thursday?", False),
        ("The bus stop is nearby.", False),
        ("Yes, Tuesday works.", False),
        ("", False),
    ],
)
def test_unsubscribe_phrases(text, expected):
    from agents.suppression import is_unsubscribe_request

    assert is_unsubscribe_request(text) is expected


def _rfc822(sender: str, subject: str, body: str) -> bytes:
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "sender@proton.test"
    message["Subject"] = subject
    message.set_content(body)
    return message.as_bytes()


class _FetchingIMAP:
    def __init__(self, messages):
        self.messages = {addr.casefold(): messages[addr] for addr in messages}
        self.logged_out = False

    def select(self, folder, readonly=False):
        return "OK", [b"1"]

    def search(self, charset, *criteria):
        blob = " ".join(str(part) for part in criteria).casefold()
        for addr in self.messages:
            if addr in blob:
                return "OK", [b"10"]
        return "OK", [b""]

    def fetch(self, msg_id, what):
        del msg_id, what
        raw = next(iter(self.messages.values()))
        return "OK", [(b"10 (BODY[] {1}", raw), b")"]

    def logout(self):
        self.logged_out = True
        return "BYE", [b""]


def test_imap_unsubscribe_suppresses_immediately_and_stops_followups(monkeypatch, tmp_path):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "leads.sqlite3"))
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("IMAP_HOST", "imap.test")
    monkeypatch.setenv("IMAP_USER", "owner@proton.test")
    monkeypatch.setenv("IMAP_PASSWORD", "secret")
    import importlib
    import db as db_module
    import agents.reply_detector as detector

    importlib.reload(db_module)
    importlib.reload(detector)
    db_module.init_db()
    last = (datetime.utcnow() - timedelta(hours=30)).isoformat()
    conn = db_module.get_connection()
    conn.execute(
        """
        INSERT INTO leads (name, email, business_name, status, last_outreach_at, follow_up_count)
        VALUES ('Sam', 'prospect@shop.test', 'Shop', 'contacted', ?, 0)
        """,
        (last,),
    )
    conn.commit()
    fake = _FetchingIMAP({
        "prospect@shop.test": _rfc822(
            "prospect@shop.test",
            "Re: hello",
            "Please unsubscribe me from these emails.",
        ),
    })
    result = detector.detect_replies(conn, client_factory=lambda _settings: fake)
    conn.close()
    assert result["replied"] == 1
    row = db_module.get_connection().execute(
        "SELECT status, notes FROM leads WHERE email='prospect@shop.test'"
    ).fetchone()
    assert row[0] == "replied"
    assert "unsubscribe" in (row[1] or "").casefold()
    from agents.suppression import suppression_reason

    assert suppression_reason("prospect@shop.test")

    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("TEST_RECIPIENT", "owner@proton.test")
    monkeypatch.setenv("EMAIL_ADDRESS", "sender@proton.test")
    monkeypatch.setenv("EMAIL_APP_PASSWORD", "secret")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("FOLLOWUP_DELAY", "0")
    monkeypatch.setenv("OUTREACH_DELAY", "0")
    import agents.followup_agent as followup
    import agents.outreach_agent as outreach

    importlib.reload(followup)
    importlib.reload(outreach)
    conn = db_module.get_connection()
    conn.execute(
        "UPDATE leads SET status='qualified', last_outreach_at=NULL WHERE email='prospect@shop.test'"
    )
    conn.commit()
    conn.close()
    from unittest.mock import patch

    with patch.object(outreach, "complete") as mock_complete:
        outreach_result = outreach.OutreachAgent().run()
    assert outreach_result["suppressed"] == 1
    assert outreach_result["sent"] == 0
    assert mock_complete.call_count == 0
    status = db_module.get_connection().execute(
        "SELECT status FROM leads WHERE email='prospect@shop.test'"
    ).fetchone()[0]
    assert status == "qualified"


def test_plain_reply_does_not_suppress(monkeypatch, tmp_path):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "leads.sqlite3"))
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("IMAP_HOST", "imap.test")
    monkeypatch.setenv("IMAP_USER", "owner@proton.test")
    monkeypatch.setenv("IMAP_PASSWORD", "secret")
    import importlib
    import db as db_module
    import agents.reply_detector as detector

    importlib.reload(db_module)
    importlib.reload(detector)
    db_module.init_db()
    conn = db_module.get_connection()
    conn.execute(
        """
        INSERT INTO leads (name, email, business_name, status, last_outreach_at, follow_up_count)
        VALUES ('Sam', 'prospect@shop.test', 'Shop', 'contacted', '2026-01-01T00:00:00', 0)
        """
    )
    conn.commit()
    fake = _FetchingIMAP({
        "prospect@shop.test": _rfc822(
            "prospect@shop.test",
            "Re: hello",
            "The bus stop is nearby. Tuesday works.",
        ),
    })
    detector.detect_replies(conn, client_factory=lambda _settings: fake)
    conn.close()
    from agents.suppression import suppression_reason

    assert suppression_reason("prospect@shop.test") is None
    status = db_module.get_connection().execute(
        "SELECT status FROM leads WHERE email='prospect@shop.test'"
    ).fetchone()[0]
    assert status == "replied"


def test_followup_skips_a_suppressed_contacted_lead(monkeypatch, tmp_path):
    monkeypatch.setenv("LEADS_DB_PATH", str(tmp_path / "leads.sqlite3"))
    monkeypatch.setenv("DRY_RUN", "false")
    monkeypatch.setenv("TEST_MODE", "true")
    monkeypatch.setenv("TEST_RECIPIENT", "owner@proton.test")
    monkeypatch.setenv("EMAIL_ADDRESS", "sender@proton.test")
    monkeypatch.setenv("EMAIL_APP_PASSWORD", "secret")
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("FOLLOWUP_DELAY", "0")
    monkeypatch.delenv("IMAP_HOST", raising=False)
    monkeypatch.delenv("IMAP_USER", raising=False)
    monkeypatch.delenv("IMAP_PASSWORD", raising=False)
    import importlib
    import db as db_module
    import agents.followup_agent as followup

    importlib.reload(db_module)
    importlib.reload(followup)
    db_module.init_db()
    last = (datetime.utcnow() - timedelta(hours=30)).isoformat()
    conn = db_module.get_connection()
    conn.execute(
        """
        INSERT INTO leads (name, email, business_name, status, last_outreach_at, follow_up_count)
        VALUES ('Sam', 'prospect@shop.test', 'Shop', 'contacted', ?, 0)
        """,
        (last,),
    )
    conn.commit()
    conn.close()
    from agents.suppression import add_suppression

    add_suppression("email", "prospect@shop.test", reason="cli", source="cli")
    from unittest.mock import patch

    monkeypatch.setattr(mailer.smtplib, "SMTP", _FakeSMTP)
    _FakeSMTP.last = None
    with patch.object(followup, "complete") as mock_complete:
        results = followup.FollowUpAgent().run()
    assert results["suppressed"] == 1
    assert results["sent"] == 0
    assert mock_complete.call_count == 0
    assert _FakeSMTP.last is None
    count = db_module.get_connection().execute(
        "SELECT follow_up_count FROM leads WHERE email='prospect@shop.test'"
    ).fetchone()[0]
    assert count == 0


def test_outreach_send_includes_the_footer(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="true", tmp_path=tmp_path)
    monkeypatch.setenv("LLM_PROVIDER", "anthropic")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test-key")
    monkeypatch.setenv("OUTREACH_DELAY", "0")
    monkeypatch.setenv("DRY_RUN", "false")
    import importlib
    import db as db_module
    import agents.outreach_agent as outreach

    importlib.reload(db_module)
    importlib.reload(outreach)
    db_module.init_db()
    conn = db_module.get_connection()
    conn.execute(
        """
        INSERT INTO leads (
            name, email, business_name, status, lead_type, consent, contact_channel
        ) VALUES ('Sam', 'sam@shop.test', 'Shop', 'qualified', 'business', 'none', 'email')
        """
    )
    conn.commit()
    conn.close()
    from unittest.mock import patch

    with patch.object(
        outreach,
        "complete",
        return_value='{"subject": "Quick question", "body": "UNIQUE-BODY"}',
    ):
        results = outreach.OutreachAgent().run()
    assert results["sent"] == 1
    body = _payload(_FakeSMTP.last.sent)
    assert "UNIQUE-BODY" in body
    assert "Example Tree Service" in body
    assert "unsubscribe" in body.casefold()
    assert _FakeSMTP.last.sent["To"] == "owner@proton.test"


def test_storm_notify_goes_through_the_shared_sender(monkeypatch, tmp_path):
    _identity(monkeypatch, test_mode="true", tmp_path=tmp_path)
    from agents.sources.outcome import SourceOutcome
    from agents.sources.runner import _notify

    outcome = SourceOutcome("working", "ok")
    _notify(
        [{
            "area": "brampton",
            "event_type": "wind",
            "title": "Wind warning",
            "url": "https://weather.example/wind",
        }],
        outcome,
    )
    assert outcome.errors == []
    body = _payload(_FakeSMTP.last.sent)
    assert "Wind warning" in body
    assert "Example Tree Service" in body
    assert "unsubscribe" in body.casefold()
    assert _FakeSMTP.last.sent["To"] == "owner@proton.test"


def test_workflow_and_docs_name_the_identity_settings():
    from pathlib import Path

    root = Path(__file__).resolve().parents[1]
    workflow = (root / ".github" / "workflows" / "run_pipeline.yml").read_text()
    guide = (root / "docs" / "first-internal-test-run.md").read_text()
    note = (root / "docs" / "casl-compliance.md").read_text()
    example = (root / ".env.example").read_text()
    for name in ("SENDER_BUSINESS", "SENDER_ADDRESS", "SENDER_CONTACT"):
        assert name in workflow
        assert name in guide
        assert name in note
        assert name in example
    assert "10 business day" in note.casefold()
    assert "suppress.py" in note
