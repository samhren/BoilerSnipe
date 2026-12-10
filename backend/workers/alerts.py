"""
Admin alerting for a sniper that has stopped working.

The sniper was dead from 2026-10-10 until the Banner 9 migration and nobody
was told: the logs said so loudly, but nobody reads logs. After every sweep
the worker evaluates the same health verdict that `/api/health/sniper` serves
and, on a transition into or out of "not functioning", emails ALERT_EMAIL once
per incident. The last alerted state lives in `app_state` so a restart does not
re-alert an incident that is already known.

A worker that is dead cannot email anyone, which is what HEALTHCHECK_PING_URL
is for: the worker pings it after every healthy sweep, and the external
service alarms when the pings stop.
"""

import html
import json
import logging
from datetime import datetime, timezone
from typing import Dict, Optional

import requests
from sqlalchemy.orm import Session

from app.config import settings
from app.health import compute_sniper_health
from app.models import AppState


logger = logging.getLogger(__name__)

ALERT_STATE_KEY = "sniper_alert_state"


def _load_alert_state(db: Session) -> Optional[Dict]:
    row = db.get(AppState, ALERT_STATE_KEY)
    if row is None or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def _save_alert_state(db: Session, healthy: bool, reasons) -> None:
    row = db.get(AppState, ALERT_STATE_KEY)
    if row is None:
        row = AppState(key=ALERT_STATE_KEY)
        db.add(row)
    row.value = json.dumps({
        "healthy": healthy,
        "reasons": list(reasons),
        "since": datetime.now(timezone.utc).isoformat(),
    })
    db.commit()


def _alert_html(health: Dict, healthy: bool) -> str:
    term = health.get("term") or {}
    reasons = "".join(f"<li>{html.escape(r)}</li>" for r in health.get("reasons") or [])
    heartbeat = health.get("heartbeat") or {}
    sweep = heartbeat.get("sweep") or {}
    rows = [
        ("Current term", f"{term.get('name')} ({term.get('code')}, {term.get('source')})"),
        ("Checked terms", ", ".join(term.get("checked_terms") or [])),
        ("Tracked courses", health.get("tracked_courses")),
        ("Last successful check", health.get("last_successful_check") or "never"),
        ("Oldest successful check", health.get("oldest_successful_check") or "never"),
        ("Last sweep outcomes", json.dumps(sweep.get("status_counts") or {})),
        ("Last sweep", f"{sweep.get('courses_refreshed')} course(s) refreshed with "
                       f"{sweep.get('requests')} request(s) in {sweep.get('duration_seconds')}s"),
        ("Pacer rate", heartbeat.get("pacer_rate")),
    ]
    table = "".join(
        f"<tr><td style='padding:4px 12px 4px 0;color:#555'>{html.escape(str(k))}</td>"
        f"<td style='padding:4px 0'>{html.escape(str(v))}</td></tr>"
        for k, v in rows
    )
    if healthy:
        lead = "<p>The seat sniper is checking seats again.</p>"
    else:
        lead = (
            "<p>The seat sniper is not functioning, so users are not getting "
            "seat-open alerts. Reasons:</p><ul>" + reasons + "</ul>"
        )
    return (
        "<div style='font-family:sans-serif;max-width:640px'>"
        f"{lead}<table>{table}</table>"
        "<p style='color:#888;font-size:12px'>Full details: GET /api/health/sniper. "
        "You get one email when an incident starts and one when it ends.</p></div>"
    )


def evaluate_and_alert(db: Session, health: Optional[Dict] = None) -> Optional[str]:
    """Email the admin on a health transition. Returns "down", "recovered" or None."""
    health = health or compute_sniper_health(db)
    healthy = bool(health["healthy"])
    previous = _load_alert_state(db)

    # First evaluation ever: record a healthy baseline silently, but an
    # unhealthy start is an incident worth hearing about.
    if previous is None and healthy:
        _save_alert_state(db, healthy, health["reasons"])
        return None
    if previous is not None and bool(previous.get("healthy")) == healthy:
        return None

    transition = "recovered" if healthy else "down"
    if healthy:
        logger.warning("Sniper health RECOVERED.")
    else:
        logger.critical("Sniper health DOWN: %s", "; ".join(health["reasons"]))

    if settings.ALERT_EMAIL:
        from .notifier import send_email_notification

        subject = (
            "BoilerSnipe sniper recovered" if healthy
            else "BoilerSnipe sniper NOT FUNCTIONING"
        )
        sent, error = send_email_notification(
            settings.ALERT_EMAIL, subject, _alert_html(health, healthy)
        )
        if not sent:
            # Leave the stored state alone so the next sweep retries.
            logger.error("Could not send the sniper %s alert: %s", transition, error)
            return None

    _save_alert_state(db, healthy, health["reasons"])
    return transition


def ping_healthcheck() -> bool:
    """GET the dead-man's-switch URL. Failures are logged, never raised."""
    url = settings.HEALTHCHECK_PING_URL
    if not url:
        return False
    try:
        response = requests.get(url, timeout=10, headers={"User-Agent": settings.USER_AGENT})
        if response.status_code >= 400:
            logger.warning("Healthcheck ping returned HTTP %d.", response.status_code)
            return False
        return True
    except requests.RequestException as e:
        logger.warning("Healthcheck ping failed: %s", e)
        return False


def report_sweep(db: Session) -> Dict:
    """After-sweep hook: alert on transitions and ping when healthy."""
    try:
        health = compute_sniper_health(db)
    except Exception as e:
        logger.exception("Could not compute sniper health: %s", e)
        db.rollback()
        return {}
    try:
        evaluate_and_alert(db, health)
    except Exception as e:
        logger.exception("Sniper alerting failed: %s", e)
        db.rollback()
    if health.get("healthy"):
        ping_healthcheck()
    return health
