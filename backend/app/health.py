"""
Sniper health, computed from the shared database.

The API and the worker are separate processes, so the database is the only
place the sniper's progress is visible from the API. Two kinds of evidence go
into the verdict:

- Seat data freshness. The number that matters is the *oldest* successful
  check across tracked courses, not the newest: a newest-check age of 20
  seconds is compatible with a queue that has starved half its courses for an
  hour, while the oldest age is exactly the "how out of date could my seat
  count be" that a user experiences.
- A worker heartbeat in `app_state`, written every sweep and at least once a
  minute. Freshness alone cannot tell "the worker is dead" from "nobody is
  tracking anything".

The worker uses the same function to decide when to email an alert, so the
endpoint and the alerts can never disagree about what "not functioning" means.
"""

import json
from datetime import datetime
from typing import Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import models
from .config import settings
from .sweep_plan import REQUESTS_PER_SINGLE_CHECK, plan_for_courses
from .terms import get_term_state
from .timeutil import seconds_since, utcnow


HEARTBEAT_KEY = "sniper_heartbeat"

# Floor on the staleness budget and on heartbeat age, so health does not flap
# on one slow or backed-off sweep (the breaker's backoff tops out at 300s).
STALENESS_FLOOR_SECONDS = 600.0

# Sweeps allowed to come and go before a tracked course counts as stale.
STALENESS_SWEEPS = 2


def _parse_iso(value) -> Optional[datetime]:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def heartbeat_stale_after_seconds() -> float:
    """How old the heartbeat may get before the worker counts as dead.

    The worker writes one after every sweep, and at least once a minute while
    a sweep runs, while it idles between sweeps and while it waits out a
    backoff, so the floor is ample.
    """
    return STALENESS_FLOOR_SECONDS


def expected_sweep_seconds(planned_requests: int) -> float:
    """How long one sweep may take: its planned requests at the pacer's floor
    rate, and never less than the configured gap between sweeps."""
    at_floor_rate = planned_requests / max(0.01, settings.SNIPER_PACER_MIN_RATE)
    return max(float(max(0, settings.SNIPER_MIN_SWEEP_SECONDS)), at_floor_rate)


def staleness_budget_seconds(planned_requests: int) -> float:
    """Oldest a tracked course's reading may be before health calls it stale."""
    return max(STALENESS_FLOOR_SECONDS, STALENESS_SWEEPS * expected_sweep_seconds(planned_requests))


def read_heartbeat(db: Session) -> Optional[Dict]:
    row = db.get(models.AppState, HEARTBEAT_KEY)
    if row is None or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def write_heartbeat(db: Session, payload: Dict) -> None:
    payload = dict(payload)
    payload.setdefault("written_at", utcnow().isoformat())
    row = db.get(models.AppState, HEARTBEAT_KEY)
    if row is None:
        row = models.AppState(key=HEARTBEAT_KEY)
        db.add(row)
    row.value = json.dumps(payload)
    db.commit()


def compute_sniper_health(db: Session, now: Optional[datetime] = None) -> Dict:
    """Whether the sniper is actually keeping tracked seat counts fresh."""
    now = now or utcnow()
    terms = get_term_state(db)
    checked_terms = terms.checked_term_codes
    reasons: List[str] = []

    rows = db.query(models.Course, func.min(models.Track.created_at)).join(
        models.Track, models.Track.course_id == models.Course.id
    ).filter(
        models.Track.is_active == True,
        models.Course.term_code.in_(checked_terms),
        models.Course.is_listed == True,
    ).group_by(models.Course.id).all()

    tracked_courses = [course for course, _ in rows]

    newest = None
    oldest = None
    never_checked = 0
    never_checked_overdue = 0
    pending_cancellation = 0
    for course, tracked_since in rows:
        if course.section_gone_streak:
            # Banner has stopped listing it and the sniper is counting the
            # misses toward a cancellation. It is being checked every sweep;
            # its last *reading* is old because there is nothing to read, and
            # it leaves this set within a few sweeps, relisted or delisted.
            pending_cancellation += 1
            continue
        if course.last_checked is None:
            never_checked += 1
            # Only a course that has been tracked long enough to have been
            # reached counts against health. A track created a minute ago has
            # not been starved; CRN 24805, tracked for weeks and never once
            # checked, had been.
            tracked_age = seconds_since(tracked_since, now)
            if tracked_age is not None and tracked_age > STALENESS_FLOOR_SECONDS:
                never_checked_overdue += 1
            continue
        if newest is None or course.last_checked > newest:
            newest = course.last_checked
        if oldest is None or course.last_checked < oldest:
            oldest = course.last_checked

    newest_age = seconds_since(newest, now)
    oldest_age = seconds_since(oldest, now)

    # Plan the sweep exactly as the worker does - the same grouping over the
    # same courses - and allow two sweeps at the pacer's floor rate before
    # calling a reading stale. ~650 tracked courses plan to a few dozen
    # requests, so this is minutes; the floor keeps one slow or backed-off
    # sweep from flapping the signal.
    plan, unplannable = plan_for_courses(db, tracked_courses)
    planned_requests = plan.estimated_requests + REQUESTS_PER_SINGLE_CHECK * len(unplannable)
    sweep_seconds = expected_sweep_seconds(planned_requests)
    stale_after = staleness_budget_seconds(planned_requests)

    if tracked_courses:
        # Courses with no reading at all are judged by `never_checked_overdue`
        # below, so a track created seconds ago cannot flap health.
        if newest_age is not None and newest_age > stale_after:
            reasons.append("no tracked course has been checked successfully within the staleness budget")
        elif oldest_age is not None and oldest_age > stale_after:
            reasons.append("some tracked courses have not been checked within the staleness budget")
        if never_checked_overdue:
            # A course tracked long enough to have been reached but never
            # successfully checked is unmonitored, which is the exact condition
            # CRN 24805 sat in for weeks.
            reasons.append(f"{never_checked_overdue} tracked course(s) never checked successfully")

    # "Zero tracked courses" is only healthy if the term setup is sane. A
    # misconfigured term would otherwise hide every track and read as idle.
    if terms.source == "fallback":
        reasons.append("terms have never been resolved from Banner")
    current_term_courses = db.query(func.count(models.Course.id)).filter(
        models.Course.term_code == terms.current_code,
        models.Course.is_listed == True,
    ).scalar() or 0
    if current_term_courses == 0:
        reasons.append(f"no listed courses for the current term {terms.current_code}")

    heartbeat = read_heartbeat(db)
    heartbeat_age = None
    heartbeat_stale_after = heartbeat_stale_after_seconds()
    if heartbeat is None:
        reasons.append("the worker has never written a heartbeat")
    else:
        heartbeat_age = seconds_since(_parse_iso(heartbeat.get("written_at")), now)
        if heartbeat_age is None or heartbeat_age > heartbeat_stale_after:
            reasons.append("the worker heartbeat is stale (worker down or stuck)")
        if heartbeat.get("systemic_failure"):
            reasons.append("the worker has paused after repeated unparseable Banner responses")

    unchecked_term_tracks = db.query(func.count(models.Track.id)).join(models.Course).filter(
        models.Track.is_active == True,
        models.Course.is_listed == True,
        ~models.Course.term_code.in_(checked_terms),
    ).scalar() or 0

    return {
        "healthy": not reasons,
        "reasons": reasons,
        "term": terms.as_dict(),
        "current_term_courses": current_term_courses,
        "tracked_courses": len(tracked_courses),
        "never_checked": never_checked,
        "never_checked_overdue": never_checked_overdue,
        "pending_cancellation": pending_cancellation,
        "tracks_in_unchecked_terms": unchecked_term_tracks,
        "last_successful_check": newest.isoformat() if newest else None,
        "last_successful_check_age_seconds": newest_age,
        "oldest_successful_check": oldest.isoformat() if oldest else None,
        "oldest_successful_check_age_seconds": oldest_age,
        "planned_listings": len(plan.groups),
        "planned_requests_per_sweep": planned_requests,
        "expected_sweep_seconds": sweep_seconds,
        "stale_after_seconds": stale_after,
        "heartbeat": heartbeat,
        "heartbeat_age_seconds": heartbeat_age,
        "heartbeat_stale_after_seconds": heartbeat_stale_after,
    }
