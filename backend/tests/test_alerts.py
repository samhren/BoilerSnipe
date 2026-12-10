"""Tests for admin alerting on sniper health transitions."""

import pytest

from app.config import settings
from workers import alerts


def health(healthy, reasons=None):
    return {
        "healthy": healthy,
        "reasons": [] if healthy else (reasons or ["the worker heartbeat is stale"]),
        "term": {"code": "202720", "name": "Spring 2027", "source": "banner", "checked_terms": ["202720"]},
        "tracked_courses": 3,
        "heartbeat": {"pacer_rate": 0.5, "segment": {"status_counts": {"parse_failed": 12}}},
    }


@pytest.fixture
def alert_email(monkeypatch):
    monkeypatch.setattr(settings, "ALERT_EMAIL", "admin@example.com")


def test_one_email_per_incident_and_one_on_recovery(db_session, alert_email, sent_emails):
    assert alerts.evaluate_and_alert(db_session, health(True)) is None
    assert sent_emails == [], "a healthy first look is silent"

    assert alerts.evaluate_and_alert(db_session, health(False)) == "down"
    for _ in range(3):
        assert alerts.evaluate_and_alert(db_session, health(False)) is None

    assert alerts.evaluate_and_alert(db_session, health(True)) == "recovered"
    assert alerts.evaluate_and_alert(db_session, health(True)) is None

    subjects = [subject for _, subject, _ in sent_emails]
    assert subjects == ["BoilerSnipe sniper NOT FUNCTIONING", "BoilerSnipe sniper recovered"]
    assert all(to == "admin@example.com" for to, _, _ in sent_emails)
    assert "heartbeat is stale" in sent_emails[0][2]


def test_an_unhealthy_start_alerts(db_session, alert_email, sent_emails):
    assert alerts.evaluate_and_alert(db_session, health(False)) == "down"
    assert len(sent_emails) == 1


def test_no_alert_email_configured_sends_nothing_but_tracks_state(db_session, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "ALERT_EMAIL", None)

    assert alerts.evaluate_and_alert(db_session, health(False)) == "down"
    assert alerts.evaluate_and_alert(db_session, health(False)) is None
    assert sent_emails == []


def test_a_failed_alert_email_is_retried(db_session, alert_email, monkeypatch):
    attempts = []
    outcome = {"ok": False}

    def fake_send(to, subject, html):
        attempts.append(subject)
        return (True, None) if outcome["ok"] else (False, "resend down")

    monkeypatch.setattr("workers.notifier.send_email_notification", fake_send)

    assert alerts.evaluate_and_alert(db_session, health(False)) is None
    outcome["ok"] = True
    assert alerts.evaluate_and_alert(db_session, health(False)) == "down"
    assert len(attempts) == 2


def test_healthcheck_ping_only_when_configured(monkeypatch):
    pinged = []

    class Response:
        status_code = 200

    monkeypatch.setattr(alerts.requests, "get", lambda url, **kw: pinged.append(url) or Response())

    monkeypatch.setattr(settings, "HEALTHCHECK_PING_URL", None)
    assert alerts.ping_healthcheck() is False

    monkeypatch.setattr(settings, "HEALTHCHECK_PING_URL", "https://hc.example/ping/abc")
    assert alerts.ping_healthcheck() is True
    assert pinged == ["https://hc.example/ping/abc"]


def test_report_segment_pings_only_when_healthy(db_session, monkeypatch):
    pings = []
    monkeypatch.setattr(alerts, "ping_healthcheck", lambda: pings.append(1))

    monkeypatch.setattr(alerts, "compute_sniper_health", lambda db: health(False))
    alerts.report_segment(db_session)
    assert pings == []

    monkeypatch.setattr(alerts, "compute_sniper_health", lambda db: health(True))
    alerts.report_segment(db_session)
    assert pings == [1]
