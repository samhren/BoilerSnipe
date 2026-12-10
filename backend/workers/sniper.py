"""
Seat Sniper
Lightweight seat checker that walks a rotating queue of tracked CRNs
continuously, pacing itself against Purdue's rate limiter.

Data source
-----------
Seat counts come from Purdue's public Banner 9 class search through
`workers.purdue_banner.BannerClient`. The Banner 8 detail page this worker
used to scrape was retired on 2026-10-10, after which every check failed
with PARSE_FAILED for two months without anyone being told. Two guards exist
because of that: a run of PARSE_FAILED results now stops the worker
contacting Purdue (it probes occasionally instead), and the worker writes a
heartbeat and emails an admin when it stops functioning.

Rate limiting
-------------
The Banner 9 host sits behind an F5 BIG-IP whose limiter is undocumented and
deliberately unmeasured - probing it with bursts is exactly the behaviour it
exists to punish. Rather than hardcode a delay, `AdaptivePacer` starts at a
conservative rate and converges with AIMD: multiplicative decrease on a block,
additive increase after a clean run. Every HTTP request, not every check,
goes through the pacer, so its rate is the true request rate.

Scheduling
----------
There is no "cycle that must complete". A single long-lived loop walks the
tracked-course queue indefinitely, issuing each check as the pacer releases a
token, reloading the queue every few minutes so new tracks are picked up
without a restart. Courses that have never been checked go to the front of the
queue, and the walk polls for brand-new tracks between reloads, so a fresh
track gets its first reading within seconds without the API process ever
calling Purdue directly.

Cancelled sections
------------------
A valid Banner search session that finds no such CRN is `SECTION_GONE`. That
is distinct from a lost session (which Banner also answers with zero rows, but
`pathMode: null`) and from a parse failure, and a section is delisted only
after several consecutive such reads.
"""

import logging
import random
import statistics
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

from app.database import SessionLocal
from app.models import Course, Track, NotificationLog
from app.config import settings
from app.health import write_heartbeat
from app.terms import get_term_state
from app.timeutil import seconds_since as _seconds_since, utcnow
from workers.purdue_banner import BannerClient, CheckStatus, SectionSnapshot


logger = logging.getLogger(__name__)

__all__ = ["CheckStatus", "SeatCheckResult", "SeatSniper", "AdaptivePacer", "runtime_state"]

# A track whose last reading is older than this treats its next reading as a
# fresh baseline instead of a transition. After a long outage (the sniper was
# dead from 2026-10-10 to the Banner 9 migration) "0 seats two months ago, 3
# seats now" is not news, and alerting on it would spam every tracker at once.
TRACK_BASELINE_STALE_SECONDS = 24 * 60 * 60


@dataclass
class SeatCheckResult:
    """Result of one `check_seat_availability` call."""

    status: CheckStatus
    data: Optional[Dict] = None
    detail: str = ""
    section: Optional[SectionSnapshot] = None

    @property
    def ok(self) -> bool:
        return self.status is CheckStatus.OK

    @property
    def is_rate_limit_signal(self) -> bool:
        """Whether this outcome should count toward tripping the breaker.

        Read timeouts and dropped connections are how a throttle tends to
        manifest once it stops answering politely, so they count too.
        """
        return self.status in (CheckStatus.BLOCKED, CheckStatus.NETWORK_ERROR)


@dataclass
class SegmentSummary:
    """What one stretch of continuous queue-walking actually did.

    A segment is bounded by the course-list refresh interval, not by any
    notion of a completed sweep - it exists so the worker can pick up new
    tracks and report progress, and so tests can drive a bounded amount of
    work.
    """

    total_courses: int = 0
    attempted: int = 0
    checked: int = 0
    notifications_sent: int = 0
    sections_delisted: int = 0
    sections_relisted: int = 0
    breaker_tripped: bool = False
    systemic_failure: bool = False
    waited_for_backoff_seconds: float = 0.0
    status_counts: Dict[CheckStatus, int] = field(default_factory=dict)

    def record(self, status: CheckStatus) -> None:
        self.status_counts[status] = self.status_counts.get(status, 0) + 1

    @property
    def dominant_failure(self) -> Optional[CheckStatus]:
        """The most common non-OK outcome, for the summary line."""
        failures = {s: n for s, n in self.status_counts.items() if s is not CheckStatus.OK}
        if not failures:
            return None
        return max(failures.items(), key=lambda kv: kv[1])[0]

    def as_dict(self) -> Dict:
        return {
            "total_courses": self.total_courses,
            "attempted": self.attempted,
            "checked": self.checked,
            "notifications_sent": self.notifications_sent,
            "sections_delisted": self.sections_delisted,
            "sections_relisted": self.sections_relisted,
            "breaker_tripped": self.breaker_tripped,
            "systemic_failure": self.systemic_failure,
            "status_counts": {s.value: n for s, n in self.status_counts.items()},
        }


# --- Backoff --------------------------------------------------------------
#
# With the pacer holding us under the limit, backoff is a genuine safety net
# rather than the normal operating mode, so it starts in seconds.
BACKOFF_BASE_SECONDS = 15.0
BACKOFF_JITTER = 0.2  # +/- 20%
# Longest single sleep while waiting out a backoff, so the heartbeat keeps
# being written and the worker never looks dead just for being patient.
BACKOFF_HEARTBEAT_INTERVAL_SECONDS = 60.0

# Refilling the bucket multiplies a duration by a rate, so the token count
# lands a few ULPs short of a whole token: waiting 1/0.3 seconds at 0.3 req/s
# refills to 0.9999999999999999, not 1.0. Comparing exactly against 1.0 makes
# `acquire` spin, sleeping ever-shorter intervals and never releasing.
TOKEN_EPSILON = 1e-9
# Floor on any single wait, so no future rounding path can turn the pacer into
# a busy loop.
MIN_SLEEP_SECONDS = 1e-3


class AdaptivePacer:
    """AIMD token bucket converging on Purdue's undocumented request ceiling.

    Capacity is a single token and the bucket starts empty, so a process
    restart can never burst: the first request waits a full interval. On a
    block the rate is cut multiplicatively and the pacer idles for the
    configured recovery window; after a clean run of successes it creeps back
    up.

    `clock` and `sleeper` are injectable so tests can drive it on a virtual
    clock instead of waiting in real time.
    """

    CAPACITY = 1.0

    def __init__(
        self,
        start_rate: float,
        min_rate: float,
        max_rate: float,
        recovery_seconds: float,
        decrease_factor: float,
        increase_step: float,
        increase_after: int,
        clock=time.monotonic,
        sleeper=time.sleep,
    ):
        if min_rate <= 0:
            raise ValueError("min_rate must be positive")
        if max_rate < min_rate:
            raise ValueError("max_rate must be >= min_rate")

        self.min_rate = min_rate
        self.max_rate = max_rate
        self.recovery_seconds = max(0.0, recovery_seconds)
        self.decrease_factor = decrease_factor
        self.increase_step = increase_step
        self.increase_after = max(1, increase_after)
        self.clock = clock
        self.sleeper = sleeper

        self._lock = threading.Lock()
        self._rate = self._clamp(start_rate)
        self._tokens = 0.0
        self._last_refill: Optional[float] = None
        self._not_before: Optional[float] = None
        self._consecutive_ok = 0
        self.blocks_observed = 0

    def _clamp(self, rate: float) -> float:
        return max(self.min_rate, min(self.max_rate, rate))

    @property
    def rate(self) -> float:
        with self._lock:
            return self._rate

    @property
    def consecutive_successes(self) -> int:
        with self._lock:
            return self._consecutive_ok

    def acquire(self) -> float:
        """Block until one request may be issued. Returns seconds waited."""
        waited = 0.0
        while True:
            with self._lock:
                now = self.clock()
                if self._last_refill is None:
                    self._last_refill = now
                elapsed = max(0.0, now - self._last_refill)
                self._last_refill = now
                self._tokens = min(self.CAPACITY, self._tokens + elapsed * self._rate)

                wait = 0.0
                if self._not_before is not None:
                    if now >= self._not_before:
                        self._not_before = None
                    else:
                        wait = self._not_before - now

                if wait <= 0.0:
                    if self._tokens >= 1.0 - TOKEN_EPSILON:
                        self._tokens = max(0.0, self._tokens - 1.0)
                        return waited
                    wait = (1.0 - self._tokens) / self._rate

            wait = max(wait, MIN_SLEEP_SECONDS)
            self.sleeper(wait)
            waited += wait

    def record_success(self) -> Optional[Tuple[float, float]]:
        """Note a clean response. Returns (old, new) rate if it increased."""
        with self._lock:
            self._consecutive_ok += 1
            if self._consecutive_ok < self.increase_after:
                return None
            self._consecutive_ok = 0
            old = self._rate
            self._rate = self._clamp(self._rate + self.increase_step)
            return (old, self._rate) if self._rate != old else None

    def record_block(self) -> Tuple[float, float]:
        """Note a throttle. Cuts the rate and idles for the recovery window."""
        with self._lock:
            self.blocks_observed += 1
            self._consecutive_ok = 0
            old = self._rate
            self._rate = self._clamp(self._rate * self.decrease_factor)
            now = self.clock()
            self._tokens = 0.0
            self._last_refill = now
            self._not_before = now + self.recovery_seconds
            return old, self._rate

    def snapshot(self) -> Dict[str, float]:
        with self._lock:
            return {
                "rate": self._rate,
                "consecutive_successes": self._consecutive_ok,
                "blocks_observed": self.blocks_observed,
            }


def build_pacer(**overrides) -> AdaptivePacer:
    """An `AdaptivePacer` configured from settings."""
    kwargs = dict(
        start_rate=settings.SNIPER_PACER_START_RATE,
        min_rate=settings.SNIPER_PACER_MIN_RATE,
        max_rate=settings.SNIPER_PACER_MAX_RATE,
        recovery_seconds=settings.SNIPER_PACER_RECOVERY_SECONDS,
        decrease_factor=settings.SNIPER_PACER_DECREASE_FACTOR,
        increase_step=settings.SNIPER_PACER_INCREASE_STEP,
        increase_after=settings.SNIPER_PACER_INCREASE_AFTER,
    )
    kwargs.update(overrides)
    return AdaptivePacer(**kwargs)


# --- Cross-process-lifetime state ----------------------------------------
#
# `SeatSniper` is rebuilt periodically so its database session stays fresh, so
# per-instance state resets and buys nothing. The worker process is long-lived,
# so the pacer, backoff, rotation and sweep accounting live at module scope
# where they actually survive.
class _SniperRuntimeState:
    """Pacer, backoff, rotation and sweep state shared across SeatSnipers."""

    def __init__(self):
        self._lock = threading.Lock()
        self.pacer = build_pacer()
        self.backoff_until: Optional[datetime] = None
        self.backoff_level: int = 0
        self.rotation_offset: int = 0
        self.last_success_at: Optional[datetime] = None
        self.sweep_started_at: Optional[float] = None
        self.sweep_checks: int = 0
        self.last_sweep_seconds: Optional[float] = None
        self.delisted_recheck_at: Optional[float] = None
        self.consecutive_parse_failures: int = 0
        self.systemic_failure: bool = False

    def backoff_remaining_seconds(self, now: Optional[datetime] = None) -> float:
        """Seconds left on an active backoff, or 0.0 if none is in force."""
        now = now or datetime.now()
        with self._lock:
            if self.backoff_until is None:
                return 0.0
            remaining = (self.backoff_until - now).total_seconds()
            if remaining <= 0:
                self.backoff_until = None
                return 0.0
            return remaining

    def trip_backoff(self, now: Optional[datetime] = None) -> float:
        """Escalate backoff one level. Returns the delay applied, in seconds."""
        now = now or datetime.now()
        with self._lock:
            self.backoff_level += 1
            raw = BACKOFF_BASE_SECONDS * (2 ** (self.backoff_level - 1))
            capped = min(raw, settings.SNIPER_BACKOFF_MAX_SECONDS)
            jittered = capped * random.uniform(1 - BACKOFF_JITTER, 1 + BACKOFF_JITTER)
            jittered = max(0.0, min(jittered, settings.SNIPER_BACKOFF_MAX_SECONDS))
            self.backoff_until = now + timedelta(seconds=jittered)
            return jittered

    def record_success(self, now: Optional[datetime] = None) -> bool:
        """Clear backoff after a successful check. Returns True if it cleared one."""
        with self._lock:
            was_backing_off = self.backoff_level > 0 or self.backoff_until is not None
            self.backoff_level = 0
            self.backoff_until = None
            self.last_success_at = datetime.now(timezone.utc)
            return was_backing_off

    def note_valid_response(self) -> None:
        """Banner answered with something we understood; parsing works."""
        with self._lock:
            self.consecutive_parse_failures = 0
            self.systemic_failure = False

    def note_parse_failure(self) -> bool:
        """Count one PARSE_FAILED. Returns True when the systemic guard trips.

        After a trip the count sits one below the threshold, so while Banner
        stays broken each probe that fails re-trips immediately instead of
        letting another full run of requests through.
        """
        threshold = max(1, settings.SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES)
        with self._lock:
            self.consecutive_parse_failures += 1
            if self.consecutive_parse_failures < threshold:
                return False
            self.consecutive_parse_failures = threshold - 1
            self.systemic_failure = True
            return True

    def trip_systemic_backoff(self, now: Optional[datetime] = None) -> float:
        """Stop contacting Purdue for the systemic-failure window."""
        now = now or datetime.now()
        delay = max(0.0, settings.SNIPER_SYSTEMIC_BACKOFF_SECONDS)
        with self._lock:
            until = now + timedelta(seconds=delay)
            if self.backoff_until is None or until > self.backoff_until:
                self.backoff_until = until
            return delay

    def advance_rotation(self, by: int, total: int) -> None:
        """Move the queue cursor so the same tail is not starved forever."""
        with self._lock:
            if total > 0:
                self.rotation_offset = (self.rotation_offset + by) % total

    def current_rotation(self, total: int) -> int:
        with self._lock:
            return self.rotation_offset % total if total > 0 else 0

    def note_sweep_progress(self, total_courses: int, now: float) -> Optional[float]:
        """Count one check toward the current sweep.

        Returns the elapsed seconds of a sweep that just completed, meaning the
        queue cursor has visited every tracked course once since the last
        completion, or None if the sweep is still in progress.
        """
        with self._lock:
            if self.sweep_started_at is None:
                self.sweep_started_at = now
                self.sweep_checks = 0
            self.sweep_checks += 1
            if total_courses <= 0 or self.sweep_checks < total_courses:
                return None
            elapsed = now - self.sweep_started_at
            self.sweep_started_at = now
            self.sweep_checks = 0
            self.last_sweep_seconds = elapsed
            return elapsed

    def due_for_delisted_recheck(self, now: float) -> bool:
        """Whether the low-frequency delisted-course tier should run now."""
        with self._lock:
            interval = max(0, settings.SNIPER_DELISTED_RECHECK_SECONDS)
            if self.delisted_recheck_at is None:
                self.delisted_recheck_at = now
                return True
            if now - self.delisted_recheck_at < interval:
                return False
            self.delisted_recheck_at = now
            return True

    def reset(self) -> None:
        """Test hook - drop all state and rebuild the pacer from settings."""
        with self._lock:
            self.pacer = build_pacer()
            self.backoff_until = None
            self.backoff_level = 0
            self.rotation_offset = 0
            self.last_success_at = None
            self.sweep_started_at = None
            self.sweep_checks = 0
            self.last_sweep_seconds = None
            self.delisted_recheck_at = None
            self.consecutive_parse_failures = 0
            self.systemic_failure = False


runtime_state = _SniperRuntimeState()


def _pace() -> None:
    """BannerClient throttle hook: every HTTP request takes one pacer token.

    The pacer is looked up at call time so a reset (or a test) that swaps it
    takes effect immediately.
    """
    runtime_state.pacer.acquire()


class SeatSniper:
    """Checks seat availability for tracked courses"""

    def __init__(self, use_proxy: bool = False, banner: Optional[BannerClient] = None):
        """Initialize the sniper"""
        self.db = SessionLocal()
        self.banner = banner or BannerClient(
            throttle=_pace,
            proxy_url=settings.PROXY_URL if use_proxy else None,
        )
        self._term_codes: Optional[List[str]] = None

    # --- Banner -----------------------------------------------------------

    def checked_term_codes(self) -> List[str]:
        """Open terms whose active tracks this sniper walks.

        Read once per SeatSniper, which the continuous loop rebuilds every
        segment, so a re-resolved term list is picked up within minutes.
        """
        if self._term_codes is None:
            self._term_codes = get_term_state(self.db).checked_term_codes
        return self._term_codes

    def check_seat_availability(self, crn: str, term_code: str) -> SeatCheckResult:
        """
        Check seat availability for a specific CRN.

        Returns:
            SeatCheckResult whose status distinguishes a successful read from a
            throttle, a network failure, a cancelled section, and a response we
            could not parse.
        """
        result = self.banner.get_section(term_code, crn)
        if not result.ok:
            return SeatCheckResult(result.status, detail=result.detail)

        data = result.section.seat_data()
        data["last_checked"] = utcnow()
        return SeatCheckResult(CheckStatus.OK, data=data, section=result.section)

    # --- Persistence ------------------------------------------------------

    def update_course_seats(self, course: Course, seat_data: Dict):
        """Update course seat information in database"""
        try:
            course.seats_capacity = seat_data['seats_capacity']
            course.seats_enrolled = seat_data['seats_enrolled']
            course.seats_remaining = seat_data['seats_remaining']
            course.last_checked = seat_data['last_checked']

            self.db.commit()

        except Exception as e:
            logger.error("Error updating course %s: %s", course.crn, e)
            self.db.rollback()

    def mark_section_present(self, course: Course) -> bool:
        """Clear cancellation state after a successful read. Returns True on relist."""
        relisted = False

        if course.section_gone_streak:
            course.section_gone_streak = 0

        if not course.is_listed:
            course.is_listed = True
            course.delisted_at = None
            relisted = True

        return relisted

    def mark_section_gone(self, course: Course, tracks: Sequence[Track]) -> bool:
        """Record one "no such section" read. Returns True on delist.

        A single miss is not proof of cancellation, so a section is only
        treated as cancelled once the streak clears the configured threshold.
        """
        threshold = max(1, settings.SNIPER_SECTION_GONE_THRESHOLD)
        # Capped: once delisted the hourly recheck tier keeps landing here, and
        # the count past the threshold carries no information.
        course.section_gone_streak = min(threshold, (course.section_gone_streak or 0) + 1)
        streak = course.section_gone_streak

        if not course.is_listed:
            # Already delisted; the low-frequency recheck tier keeps the streak
            # ticking but there is nothing new to announce.
            self.db.commit()
            return False

        if streak < threshold:
            logger.warning(
                "CRN %s (%s): Banner has no such section (%d/%d consecutive) - "
                "not delisting yet.",
                course.crn, course.course_code, streak, threshold,
            )
            self.db.commit()
            return False

        course.is_listed = False
        course.delisted_at = utcnow()
        self.db.commit()

        logger.error(
            "CRN %s (%s): SECTION CANCELLED - %d consecutive 'no such section' "
            "responses. Delisted; %d track(s) will stop being checked.",
            course.crn, course.course_code, streak, len(tracks),
        )

        for track in tracks:
            self.notify_section_cancelled(track)

        return True

    # --- Notifications ----------------------------------------------------

    def process_track_notifications(self, track: Track, old_seats: int, new_seats: int) -> bool:
        """
        Apply one fresh seat reading to a track. Returns True if it notified.

        A track's first reading - or its first after a long gap - is a
        baseline, never a transition. A brand-new track carries whatever seat
        count the inventory last saw, and alerting on the difference between
        that and the first live read would be a false "seat open".
        """
        now = utcnow()
        last_read_age = _seconds_since(track.last_checked)
        is_baseline = last_read_age is None or last_read_age > TRACK_BASELINE_STALE_SECONDS

        track.last_seats = new_seats
        track.last_checked = now

        if is_baseline:
            track.last_status = "open" if new_seats > 0 else "closed"
            self.db.commit()
            return False

        notification_type = None
        if old_seats == 0 and new_seats > 0:
            track.last_status = "open"
            if track.notify_on_open:
                notification_type = "seat_open"
        elif old_seats > 0 and new_seats == 0:
            track.last_status = "closed"
            if track.notify_on_close:
                notification_type = "seat_closed"

        if notification_type:
            track.last_notified = now
            self.send_notification(track, notification_type, new_seats)

        self.db.commit()
        return notification_type is not None

    def already_notified_cancelled(self, user_id: int, course_id: int) -> bool:
        """Whether this user has already been told this section was cancelled.

        Guards against re-notifying on every recheck. Only a *sent* log counts,
        so a delivery failure is still retried.
        """
        existing = self.db.query(NotificationLog.id).filter(
            NotificationLog.user_id == user_id,
            NotificationLog.course_id == course_id,
            NotificationLog.notification_type == "section_cancelled",
            NotificationLog.status == "sent",
        ).first()
        return existing is not None

    def notify_section_cancelled(self, track: Track) -> bool:
        """Tell one user their tracked section is gone, at most once."""
        try:
            if self.already_notified_cancelled(track.user_id, track.course_id):
                return False
        except Exception as e:
            logger.exception("Error checking cancellation notification log: %s", e)
            return False

        self.send_notification(track, "section_cancelled", 0)
        return True

    def send_notification(self, track: Track, notification_type: str, seats: int):
        """
        Send notification via Email.

        Args:
            track: The Track object
            notification_type: "seat_open", "seat_closed" or "section_cancelled"
            seats: Number of seats available
        """
        # Import here to avoid circular dependency
        from .notifier import send_email_notification

        try:
            user = track.user
            course = track.course

            # Create message
            if notification_type == "seat_open":
                subject = f"🎯 SEAT OPEN! {course.course_code}"
                message = f"""
                <div style="font-family: sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                    <h2 style="color: #2e7d32; margin-top: 0;">🎯 Seat Open!</h2>
                    <p style="font-size: 16px;">Good news! A seat has opened up for <strong>{course.course_code} - {course.title}</strong>.</p>

                    <div style="background-color: #f5f5f5; padding: 15px; border-radius: 6px; margin: 20px 0;">
                        <p style="margin: 5px 0;"><strong>CRN:</strong> {course.crn}</p>
                        <p style="margin: 5px 0;"><strong>Seats Available:</strong> {seats}</p>
                        <p style="margin: 5px 0;"><strong>Time:</strong> {course.time} {course.days}</p>
                        <p style="margin: 5px 0;"><strong>Instructor:</strong> {course.instructor}</p>
                    </div>

                    <p>Go register now before it's gone!</p>

                    <a href="https://mypurdue.purdue.edu" style="display: inline-block; background-color: #cfb991; color: #000; padding: 12px 24px; text-decoration: none; border-radius: 4px; font-weight: bold;">Go to myPurdue</a>
                </div>
                """
            elif notification_type == "section_cancelled":
                subject = f"🚫 Section No Longer Offered: {course.course_code}"
                message = f"""
                <div style="font-family: sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                    <h2 style="color: #b91c1c; margin-top: 0;">🚫 Section No Longer Offered</h2>
                    <p style="font-size: 16px;">Purdue has removed <strong>{course.course_code} - {course.title}</strong> from the schedule, so we can no longer watch it for you.</p>

                    <div style="background-color: #f5f5f5; padding: 15px; border-radius: 6px; margin: 20px 0;">
                        <p style="margin: 5px 0;"><strong>CRN:</strong> {course.crn}</p>
                        <p style="margin: 5px 0;"><strong>Term:</strong> {course.term_name or course.term_code}</p>
                        <p style="margin: 5px 0;"><strong>Status:</strong> Section cancelled or removed</p>
                    </div>

                    <p><strong>You will not receive any more seat alerts for this CRN.</strong> If you still need the course, search for another section and track that instead.</p>

                    <a href="https://boilersnipe.com/search" style="display: inline-block; background-color: #cfb991; color: #000; padding: 12px 24px; text-decoration: none; border-radius: 4px; font-weight: bold;">Find another section</a>
                </div>
                """
            else:
                subject = f"⚠️ Seat Closed: {course.course_code}"
                message = f"""
                <div style="font-family: sans-serif; max-width: 600px; margin: 0 auto; padding: 20px; border: 1px solid #e0e0e0; border-radius: 8px;">
                    <h2 style="color: #d32f2f; margin-top: 0;">⚠️ Seat Closed</h2>
                    <p style="font-size: 16px;">Bad news. The seat for <strong>{course.course_code} - {course.title}</strong> has been filled.</p>

                    <div style="background-color: #f5f5f5; padding: 15px; border-radius: 6px; margin: 20px 0;">
                        <p style="margin: 5px 0;"><strong>CRN:</strong> {course.crn}</p>
                        <p style="margin: 5px 0;"><strong>Status:</strong> All seats filled</p>
                    </div>

                    <p>We'll keep watching and let you know if another one opens up.</p>
                </div>
                """

            # Send Email
            success, error = send_email_notification(user.email, subject, message)

            # Log notification
            log = NotificationLog(
                user_id=user.id,
                course_id=course.id,
                notification_type=notification_type,
                message=subject,  # Log subject instead of full HTML
                status="sent" if success else "failed",
                error_message=error
            )
            self.db.add(log)
            self.db.commit()

            if success:
                logger.info(
                    "Sent %s email for CRN %s to %s",
                    notification_type, course.crn, user.email,
                )
            else:
                logger.error("Failed to send email: %s", error)

        except Exception as e:
            logger.exception("Error sending notification: %s", e)

    # --- Queue ------------------------------------------------------------

    def _tracked_query(self, listed: bool):
        return self.db.query(Track).join(Course).filter(
            Track.is_active == True,
            Course.term_code.in_(self.checked_term_codes()),
            Course.is_listed == (True if listed else False),
        )

    @staticmethod
    def _group_by_course(tracks: Sequence[Track]) -> Dict[Tuple[str, str], List[Track]]:
        grouped: Dict[Tuple[str, str], List[Track]] = {}
        for track in tracks:
            course_key = (track.course.term_code, track.course.crn)
            grouped.setdefault(course_key, []).append(track)
        return grouped

    def load_tracked_courses(self, listed: bool = True) -> Dict[Tuple[str, str], List[Track]]:
        """Active tracks in every open term, grouped by term-scoped CRN.

        Tracks in terms Purdue has made View Only stay in the database but do
        not consume worker time. `listed=False` selects the delisted courses
        handled by the low-frequency recheck tier.
        """
        return self._group_by_course(self._tracked_query(listed).all())

    def load_never_checked_courses(self) -> Dict[Tuple[str, str], List[Track]]:
        """Listed tracked courses that have no successful reading yet."""
        return self._group_by_course(
            self._tracked_query(listed=True).filter(Course.last_checked.is_(None)).all()
        )

    def _ordered_course_keys(self, crn_tracks: Dict) -> List[Tuple[str, str]]:
        """Course keys in a stable order, rotated to where we left off.

        Sorting first makes the rotation meaningful: without a deterministic
        base order, "start where we left off" is not well defined.
        """
        keys = sorted(crn_tracks.keys())
        if not keys:
            return keys
        offset = runtime_state.current_rotation(len(keys))
        return keys[offset:] + keys[:offset]

    # --- The continuous walk ---------------------------------------------

    def check_one_course(
        self, course: Course, tracks: Sequence[Track], summary: SegmentSummary
    ) -> SeatCheckResult:
        """Issue one check (paced per request) and apply everything it implies."""
        result = self.check_seat_availability(course.crn, course.term_code)
        summary.attempted += 1
        summary.record(result.status)

        if result.status in (CheckStatus.OK, CheckStatus.SECTION_GONE):
            runtime_state.note_valid_response()

        if result.ok:
            raised = runtime_state.pacer.record_success()
            if raised:
                logger.info(
                    "Pacer rate increased %.3f -> %.3f req/s after a clean run.",
                    raised[0], raised[1],
                )
            if runtime_state.record_success():
                logger.info("Sniper backoff cleared after a successful check.")

            seat_data = result.data
            new_seats = seat_data['seats_remaining']
            logger.info(
                "CRN %s (%s): %d/%d seats available",
                course.crn, course.course_code, new_seats, seat_data['seats_capacity'],
            )

            if self.mark_section_present(course):
                summary.sections_relisted += 1
                logger.warning(
                    "CRN %s (%s): RELISTED - Banner lists the section again, "
                    "resuming seat checks.",
                    course.crn, course.course_code,
                )

            self.update_course_seats(course, seat_data)

            for track in tracks:
                if self.process_track_notifications(track, track.last_seats, new_seats):
                    summary.notifications_sent += 1

            summary.checked += 1
            return result

        if result.status is CheckStatus.BLOCKED:
            old_rate, new_rate = runtime_state.pacer.record_block()
            logger.error(
                "CRN %s (%s): BLOCKED by Purdue rate limiting - %s. Pacer rate "
                "cut %.3f -> %.3f req/s, idling %.0fs.",
                course.crn, course.course_code, result.detail,
                old_rate, new_rate, runtime_state.pacer.recovery_seconds,
            )
        elif result.status is CheckStatus.NETWORK_ERROR:
            logger.warning(
                "CRN %s (%s): network error - %s",
                course.crn, course.course_code, result.detail,
            )
        elif result.status is CheckStatus.SECTION_GONE:
            if self.mark_section_gone(course, tracks):
                summary.sections_delisted += 1
        else:
            logger.error(
                "CRN %s (%s): PARSE FAILED - Banner answered with something we "
                "do not understand: %s",
                course.crn, course.course_code, result.detail,
            )
            if runtime_state.note_parse_failure():
                summary.systemic_failure = True

        return result

    def _wait_out_backoff(self, seconds: float, stop_event: Optional[threading.Event]) -> None:
        """Sleep through a backoff in chunks, heartbeating between them."""
        waited = 0.0
        while waited < seconds:
            if stop_event is not None and stop_event.is_set():
                return
            chunk = min(BACKOFF_HEARTBEAT_INTERVAL_SECONDS, seconds - waited)
            _interruptible_sleep(chunk, stop_event)
            waited += chunk
            self.write_heartbeat("backing_off")

    def run_queue_segment(
        self,
        max_courses: Optional[int] = None,
        deadline: Optional[float] = None,
        stop_event: Optional[threading.Event] = None,
    ) -> SegmentSummary:
        """Walk the rotating tracked-course queue until bounded out.

        The queue wraps: this is a continuous walk, not a cycle that must
        complete. `max_courses` and `deadline` exist so the caller can come up
        for air - to reload the queue, run the delisted tier, and report
        progress - and so tests can drive a bounded amount of work.

        Courses with no reading yet are checked first, and the walk polls for
        new ones every SNIPER_NEW_TRACK_POLL_SECONDS, so a fresh track gets its
        first live seat count in seconds rather than at the next reload.

        `deadline` is read off the pacer's clock, which in production is
        `time.monotonic`. The pacer is what actually consumes wall-clock time
        here, so sharing its clock keeps the two from disagreeing.
        """
        summary = SegmentSummary()
        clock = runtime_state.pacer.clock

        # An active backoff means Purdue is refusing us or answering nonsense.
        # Wait it out rather than grinding requests into the wall, which is
        # what kept the block open during the 2026-08-25 incident.
        backoff_remaining = runtime_state.backoff_remaining_seconds()
        if backoff_remaining > 0:
            summary.waited_for_backoff_seconds = backoff_remaining
            logger.warning(
                "Sniper backoff active (level %d%s): pausing %.1fs before "
                "contacting Purdue again.",
                runtime_state.backoff_level,
                ", systemic failure" if runtime_state.systemic_failure else "",
                backoff_remaining,
            )
            self._wait_out_backoff(backoff_remaining, stop_event)
            if stop_event is not None and stop_event.is_set():
                return summary

        crn_tracks = self.load_tracked_courses()
        if not crn_tracks:
            logger.info("No active tracks found.")
            return summary

        rotation = self._ordered_course_keys(crn_tracks)
        priority = [key for key in sorted(crn_tracks) if crn_tracks[key][0].course.last_checked is None]
        summary.total_courses = len(crn_tracks)

        logger.info(
            "Walking %d tracked course(s) at %.3f req/s (queue position %d, "
            "%d never checked first).",
            summary.total_courses, runtime_state.pacer.rate,
            runtime_state.current_rotation(len(rotation)), len(priority),
        )

        consecutive_failures = 0
        max_failures = max(1, settings.SNIPER_MAX_CONSECUTIVE_FAILURES)
        poll_seconds = max(1, settings.SNIPER_NEW_TRACK_POLL_SECONDS)
        next_poll = clock() + poll_seconds
        rotation_index = 0

        while True:
            if max_courses is not None and summary.attempted >= max_courses:
                break
            if deadline is not None and clock() >= deadline:
                break
            if stop_event is not None and stop_event.is_set():
                break

            if clock() >= next_poll:
                for key, tracks in self.load_never_checked_courses().items():
                    if key in crn_tracks:
                        continue
                    crn_tracks[key] = tracks
                    priority.append(key)
                    summary.total_courses += 1
                    logger.info(
                        "CRN %s (%s): newly tracked, checking it next.",
                        key[1], tracks[0].course.course_code,
                    )
                next_poll = clock() + poll_seconds

            from_rotation = not priority
            if from_rotation:
                course_key = rotation[rotation_index % len(rotation)]
                rotation_index += 1
            else:
                course_key = priority.pop(0)

            tracks = crn_tracks[course_key]
            course = tracks[0].course  # All tracks share the same course

            result = self.check_one_course(course, tracks, summary)

            if from_rotation:
                runtime_state.advance_rotation(1, len(rotation))
                sweep_seconds = runtime_state.note_sweep_progress(len(rotation), clock())
                if sweep_seconds is not None:
                    self._log_sweep_complete(sweep_seconds, len(rotation))

            if summary.systemic_failure:
                delay_seconds = runtime_state.trip_systemic_backoff()
                logger.critical(
                    "SNIPER SYSTEMIC FAILURE: %d consecutive responses from Banner "
                    "could not be parsed (latest: %s). This looks like Purdue "
                    "changed or retired the endpoint, not a bad row. Pausing all "
                    "requests for %.0fs; one probe per pause until it parses again.",
                    settings.SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES, result.detail, delay_seconds,
                )
                break

            if result.is_rate_limit_signal:
                consecutive_failures += 1
            else:
                consecutive_failures = 0

            if consecutive_failures >= max_failures:
                summary.breaker_tripped = True
                delay_seconds = runtime_state.trip_backoff()
                logger.error(
                    "CIRCUIT BREAKER TRIPPED: %d consecutive blocked/network "
                    "failures. Pausing the queue walk and backing off for "
                    "%.1fs (level %d) before contacting Purdue again.",
                    consecutive_failures, delay_seconds, runtime_state.backoff_level,
                )
                break

        self._log_summary(summary)
        return summary

    def recheck_delisted_courses(
        self, stop_event: Optional[threading.Event] = None
    ) -> SegmentSummary:
        """Low-frequency tier: give delisted sections a chance to come back.

        The main walk filters on `is_listed == True`, so without this a section
        delisted once could never be relisted even if Purdue restored it.
        """
        summary = SegmentSummary()
        if runtime_state.backoff_remaining_seconds() > 0:
            return summary

        crn_tracks = self.load_tracked_courses(listed=False)
        if not crn_tracks:
            return summary

        summary.total_courses = len(crn_tracks)
        logger.info(
            "Rechecking %d delisted course(s) for relisting.", summary.total_courses
        )

        for course_key in sorted(crn_tracks.keys()):
            if stop_event is not None and stop_event.is_set():
                break
            tracks = crn_tracks[course_key]
            result = self.check_one_course(tracks[0].course, tracks, summary)
            if summary.systemic_failure:
                runtime_state.trip_systemic_backoff()
                break
            if result.status is CheckStatus.BLOCKED:
                break

        if summary.sections_relisted:
            logger.warning(
                "Delisted recheck relisted %d section(s).", summary.sections_relisted
            )
        else:
            logger.info(
                "Delisted recheck complete: %d of %d still missing.",
                summary.status_counts.get(CheckStatus.SECTION_GONE, 0),
                summary.total_courses,
            )
        return summary

    # --- Observability ----------------------------------------------------

    def write_heartbeat(self, state: str, summary: Optional[SegmentSummary] = None) -> None:
        """Record that the worker is alive, for the health endpoint and alerts."""
        last_success = runtime_state.last_success_at
        payload = {
            "state": state,
            "last_success_at": last_success.isoformat() if last_success else None,
            "pacer_rate": runtime_state.pacer.rate,
            "backoff_remaining_seconds": runtime_state.backoff_remaining_seconds(),
            "consecutive_parse_failures": runtime_state.consecutive_parse_failures,
            "systemic_failure": runtime_state.systemic_failure,
            "segment": summary.as_dict() if summary is not None else None,
        }
        try:
            write_heartbeat(self.db, payload)
        except Exception as e:
            logger.exception("Could not write the sniper heartbeat: %s", e)
            self.db.rollback()

    def has_tracked_courses(self) -> bool:
        return self._tracked_query(listed=True).first() is not None

    def staleness_percentiles(self) -> Optional[Dict[str, float]]:
        """Age in seconds of the last successful check, across tracked courses.

        Median staleness is the number that matters: it is what a user actually
        experiences as "how out of date is my seat count".
        """
        courses = self.db.query(Course).join(Track).filter(
            Track.is_active == True,
            Course.term_code.in_(self.checked_term_codes()),
            Course.is_listed == True,
        ).distinct().all()

        if not courses:
            return None

        ages: List[float] = []
        never_checked = 0
        for course in courses:
            age = _seconds_since(course.last_checked)
            if age is None:
                never_checked += 1
                continue
            ages.append(age)

        if not ages:
            return {"courses": len(courses), "never_checked": never_checked}

        ages.sort()
        return {
            "courses": len(courses),
            "never_checked": never_checked,
            "p50_seconds": statistics.median(ages),
            "p90_seconds": ages[min(len(ages) - 1, int(round(0.9 * (len(ages) - 1))))],
            "max_seconds": ages[-1],
        }

    def log_staleness(self) -> None:
        """Emit the staleness line."""
        stats = self.staleness_percentiles()
        if not stats:
            return
        if "p50_seconds" not in stats:
            logger.warning(
                "Staleness: none of %d tracked course(s) has ever been checked "
                "successfully.",
                stats["courses"],
            )
            return

        logger.info(
            "Staleness across %d tracked course(s): p50 %.1fm, p90 %.1fm, "
            "oldest %.1fm, never checked %d. Pacer at %.3f req/s.",
            stats["courses"], stats["p50_seconds"] / 60.0,
            stats["p90_seconds"] / 60.0, stats["max_seconds"] / 60.0,
            stats["never_checked"], runtime_state.pacer.rate,
        )

    def _log_sweep_complete(self, seconds: float, total_courses: int) -> None:
        logger.info(
            "Full sweep complete: %d course(s) in %.1fm (%.3f req/s pacer rate).",
            total_courses, seconds / 60.0, runtime_state.pacer.rate,
        )

    def _log_summary(self, summary: SegmentSummary) -> None:
        """Emit the end-of-segment summary, loudly when the segment was abnormal."""
        detail = (
            f"checked {summary.checked}/{summary.attempted} attempted across "
            f"{summary.total_courses} tracked course(s), "
            f"notifications sent {summary.notifications_sent}"
        )
        if summary.sections_delisted:
            detail += f", {summary.sections_delisted} section(s) delisted"
        if summary.sections_relisted:
            detail += f", {summary.sections_relisted} section(s) relisted"

        # The failure mode that hid the 2026-08-25 outage: checked == 0 with
        # courses to check looked exactly like a normal cycle in the logs. It
        # never will again.
        if summary.attempted > 0 and summary.checked == 0:
            dominant = summary.dominant_failure
            reason = dominant.value if dominant else "no checks attempted"
            logger.critical(
                "SNIPER NOT FUNCTIONING: 0 of %d attempted checks succeeded "
                "against %d tracked course(s). Dominant failure: %s. No "
                "seat-open notifications can be sent while this persists. (%s)",
                summary.attempted, summary.total_courses, reason, detail,
            )
            return

        failures = summary.attempted - summary.checked
        if failures:
            logger.warning("Queue segment complete with %d failure(s): %s", failures, detail)
        else:
            logger.info("Queue segment complete: %s", detail)

    def close(self):
        """Clean up resources"""
        if self.banner:
            self.banner.close()
        if self.db:
            self.db.close()

    def __enter__(self):
        """Context manager entry"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        self.close()


def run_sniper_forever(stop_event: Optional[threading.Event] = None) -> None:
    """Walk the tracked-course queue continuously until asked to stop.

    Each iteration builds a fresh SeatSniper - so the database session stays
    healthy and the tracked-course and term lists are reloaded - and walks the
    queue for up to `SNIPER_COURSE_REFRESH_SECONDS`. Pacer, backoff, rotation
    and sweep accounting live in `runtime_state` and survive across
    iterations. After every segment the worker heartbeats, evaluates health
    for alerting, and pings the dead-man's switch if healthy.
    """
    from .alerts import report_segment

    refresh_seconds = max(30, settings.SNIPER_COURSE_REFRESH_SECONDS)
    poll_seconds = max(1, settings.SNIPER_NEW_TRACK_POLL_SECONDS)
    logger.info(
        "Seat sniper starting continuous walk: refreshing the course queue "
        "every %ds, pacer starting at %.3f req/s (clamped to %.2f-%.2f).",
        refresh_seconds, runtime_state.pacer.rate,
        settings.SNIPER_PACER_MIN_RATE, settings.SNIPER_PACER_MAX_RATE,
    )

    while stop_event is None or not stop_event.is_set():
        try:
            with SeatSniper(use_proxy=False) as sniper:
                if runtime_state.due_for_delisted_recheck(runtime_state.pacer.clock()):
                    sniper.recheck_delisted_courses(stop_event=stop_event)

                summary = sniper.run_queue_segment(
                    deadline=runtime_state.pacer.clock() + refresh_seconds,
                    stop_event=stop_event,
                )
                sniper.log_staleness()
                sniper.write_heartbeat(
                    "idle" if summary.total_courses == 0 else "running", summary
                )
                report_segment(sniper.db)

                if summary.total_courses == 0:
                    # Nothing to do; do not spin, but notice a first track fast.
                    waited = 0
                    while waited < refresh_seconds:
                        if stop_event is not None and stop_event.is_set():
                            break
                        _interruptible_sleep(poll_seconds, stop_event)
                        waited += poll_seconds
                        if sniper.has_tracked_courses():
                            break

        except Exception as e:
            logger.exception("Seat sniper loop error, retrying shortly: %s", e)
            _interruptible_sleep(30, stop_event)

    logger.info("Seat sniper continuous walk stopped.")


def _interruptible_sleep(seconds: float, stop_event: Optional[threading.Event]) -> None:
    if stop_event is None:
        time.sleep(seconds)
    else:
        stop_event.wait(seconds)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_sniper_forever()
