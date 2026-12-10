"""
Seat Sniper
Refreshes every tracked course in bulk, a few Banner listings per sweep,
pacing itself against Purdue's rate limiter.

Data source
-----------
Seat counts come from Purdue's public Banner 9 class search through
`workers.purdue_banner.BannerClient`. The Banner 8 detail page this worker
used to scrape was retired on 2026-10-10, after which every check failed
with PARSE_FAILED for two months without anyone being told. Two guards exist
because of that: a run of PARSE_FAILED results now stops the worker
contacting Purdue (it probes occasionally instead), and the worker writes a
heartbeat and emails an admin when it stops functioning.

Sweeps
------
Looking tracked CRNs up one at a time cost two requests per course, so ~650
tracked courses took 40-80 minutes to revisit and an opened seat was usually
gone before the worker looked again. A sweep instead groups every tracked
course into a few listings (see `app.sweep_plan`): typically one
multi-subject listing per open term, paged 500 sections at a time. Each
returned section's reading goes through `apply_reading`, the same function a
single-CRN check uses, so notifications, baselines and seat mapping cannot
drift apart. Sweeps start no more often than SNIPER_MIN_SWEEP_SECONDS.

Brand-new tracks do not wait for the next sweep: a fast lane looks for
courses that have never been read every SNIPER_NEW_TRACK_POLL_SECONDS, even
mid-listing, and checks a few of them by CRN on a second Banner session, so
the listing in progress is not disturbed.

Rate limiting
-------------
The Banner 9 host sits behind an F5 BIG-IP whose limiter is undocumented and
deliberately unmeasured - probing it with bursts is exactly the behaviour it
exists to punish. Rather than hardcode a delay, `AdaptivePacer` starts at a
conservative rate and converges with AIMD: multiplicative decrease on a block,
additive increase after a clean run. Every HTTP request goes through the
pacer, so its rate is the true request rate. The inventory shares the pacer
as a background caller and yields to the sniper.

Cancelled sections
------------------
A tracked CRN missing from a *complete* listing of its group - one session,
one totalCount, every row accounted for - counts toward
SNIPER_SECTION_GONE_THRESHOLD. A failed, partial or inconsistent listing
counts nothing. Before the last miss delists a section and emails its
trackers, a direct CRN lookup confirms it, so a course whose subject or
number changed is found and re-filed instead of reported cancelled. A lookup
that cannot prove the CRN present or absent (INCONCLUSIVE) changes nothing.

Tracks that change mid-sweep
----------------------------
Users delete and pause tracks while a sweep runs. The sweep re-reads a
course's tracks before acting on them, and commits each course and each
track as its own unit, so a track deleted or deactivated mid-sweep (or a
course deleted with its tracks) is dropped from the sweep and skipped
instead of aborting it. On 2026-12-10 one deleted track raised
ObjectDeletedError and the worker threw away the whole sweep.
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
from typing import Dict, List, Optional, Sequence, Set, Tuple

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import contains_eager
from sqlalchemy.orm.exc import ObjectDeletedError, StaleDataError

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

from app.database import SessionLocal
from app.models import Course, Track, NotificationLog
from app.config import settings
from app.health import write_heartbeat
from app.sweep_plan import SweepGroup, plan_for_courses, split_course_code
from app.terms import get_term_state
from app.timeutil import seconds_since as _seconds_since, utcnow
from workers.purdue_banner import BannerClient, BannerError, BannerResult, CheckStatus, SectionSnapshot


logger = logging.getLogger(__name__)

__all__ = ["CheckStatus", "SeatCheckResult", "SeatSniper", "AdaptivePacer", "SweepSummary", "runtime_state"]

# A track whose last reading is older than this treats its next reading as a
# fresh baseline instead of a transition. After a long outage (the sniper was
# dead from 2026-10-10 to the Banner 9 migration) "0 seats two months ago, 3
# seats now" is not news, and alerting on it would spam every tracker at once.
TRACK_BASELINE_STALE_SECONDS = 24 * 60 * 60

# Never-read courses the fast lane checks by CRN per poll. Each costs two
# requests; anything beyond this waits for its group in the sweep, so a burst
# of new tracks cannot crowd the sweep off the pacer.
FAST_LANE_MAX_PER_POLL = 3

CourseKey = Tuple[str, str]  # (term_code, crn)

# How a row deleted underneath a write unit surfaces: reading an expired
# instance whose row is gone, or flushing an UPDATE that matches no row.
VANISHED_ROW_ERRORS = (ObjectDeletedError, StaleDataError)


@dataclass
class SeatCheckResult:
    """Result of one single-CRN `check_seat_availability` call."""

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
class SweepSummary:
    """What one sweep - or the fast lane between sweeps - actually did.

    `attempted` counts Banner calls (listing pages and single-CRN checks),
    `status_counts` their outcomes, and `requests` every HTTP request
    including resets and session starts.
    """

    total_courses: int = 0
    planned_groups: int = 0
    planned_requests: int = 0
    groups: int = 0
    complete_groups: int = 0
    pages: int = 0
    single_checks: int = 0
    requests: int = 0
    attempted: int = 0
    calls_ok: int = 0
    notifications_sent: int = 0
    sections_delisted: int = 0
    sections_relisted: int = 0
    breaker_tripped: bool = False
    systemic_failure: bool = False
    waited_for_backoff_seconds: float = 0.0
    started_at: float = 0.0
    duration_seconds: float = 0.0
    status_counts: Dict[CheckStatus, int] = field(default_factory=dict)
    refreshed: Set[CourseKey] = field(default_factory=set)

    def record(self, status: CheckStatus) -> None:
        self.status_counts[status] = self.status_counts.get(status, 0) + 1

    @property
    def checked(self) -> int:
        """Tracked courses that got a fresh seat reading."""
        return len(self.refreshed)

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
            "courses_refreshed": self.checked,
            "planned_groups": self.planned_groups,
            "planned_requests": self.planned_requests,
            "groups": self.groups,
            "complete_groups": self.complete_groups,
            "pages": self.pages,
            "single_checks": self.single_checks,
            "requests": self.requests,
            "attempted": self.attempted,
            "notifications_sent": self.notifications_sent,
            "sections_delisted": self.sections_delisted,
            "sections_relisted": self.sections_relisted,
            "breaker_tripped": self.breaker_tripped,
            "systemic_failure": self.systemic_failure,
            "duration_seconds": round(self.duration_seconds, 1),
            "status_counts": {s.value: n for s, n in self.status_counts.items()},
        }


# --- Backoff --------------------------------------------------------------
#
# With the pacer holding us under the limit, backoff is a genuine safety net
# rather than the normal operating mode, so it starts in seconds.
BACKOFF_BASE_SECONDS = 15.0
BACKOFF_JITTER = 0.2  # +/- 20%
# Longest single sleep while waiting, and the longest gap between heartbeats
# during a sweep, so the worker never looks dead just for being busy or patient.
BACKOFF_HEARTBEAT_INTERVAL_SECONDS = 60.0

# Refilling the bucket multiplies a duration by a rate, so the token count
# lands a few ULPs short of a whole token: waiting 1/0.3 seconds at 0.3 req/s
# refills to 0.9999999999999999, not 1.0. Comparing exactly against 1.0 makes
# `acquire` spin, sleeping ever-shorter intervals and never releasing.
TOKEN_EPSILON = 1e-9
# Floor on any single wait, so no future rounding path can turn the pacer into
# a busy loop.
MIN_SLEEP_SECONDS = 1e-3

# Background callers (the inventory) yield to the sniper: they wait while a
# sniper request is queued or one was issued within the last
# BACKGROUND_YIELD_SECONDS - longer than one 500-row page takes to come back,
# so the gap between a sweep's pages does not let the inventory in. A
# background request never waits more than BACKGROUND_MAX_WAIT_SECONDS for
# its turn, so back-to-back sweeps slow a long inventory down without
# starving it, and stretch a sweep by at most one request per that interval.
BACKGROUND_YIELD_SECONDS = 10.0
BACKGROUND_MAX_WAIT_SECONDS = 30.0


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
        self._foreground_waiting = 0
        self._last_foreground_at: Optional[float] = None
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

    def _background_yield_seconds(self, now: float, started: float) -> float:
        """How long a background caller should keep yielding; 0 means go."""
        budget = started + BACKGROUND_MAX_WAIT_SECONDS - now
        if budget <= 0:
            return 0.0
        if self._foreground_waiting > 0:
            return min(budget, 1.0 / self._rate)
        if self._last_foreground_at is not None:
            grace = self._last_foreground_at + BACKGROUND_YIELD_SECONDS - now
            if grace > 0:
                return min(budget, grace)
        return 0.0

    def acquire(self, background: bool = False) -> float:
        """Block until one request may be issued. Returns seconds waited.

        `background` callers yield to foreground ones (see
        BACKGROUND_YIELD_SECONDS); the token bucket is shared either way.
        """
        waited = 0.0
        started: Optional[float] = None
        if not background:
            with self._lock:
                self._foreground_waiting += 1
        try:
            while True:
                with self._lock:
                    now = self.clock()
                    if started is None:
                        started = now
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

                    if wait <= 0.0 and background:
                        wait = self._background_yield_seconds(now, started)

                    if wait <= 0.0:
                        if self._tokens >= 1.0 - TOKEN_EPSILON:
                            self._tokens = max(0.0, self._tokens - 1.0)
                            if not background:
                                self._last_foreground_at = now
                            return waited
                        wait = (1.0 - self._tokens) / self._rate

                wait = max(wait, MIN_SLEEP_SECONDS)
                self.sleeper(wait)
                waited += wait
        finally:
            if not background:
                with self._lock:
                    self._foreground_waiting -= 1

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
# `SeatSniper` is rebuilt every sweep so its database session stays fresh, so
# per-instance state resets and buys nothing. The worker process is long-lived,
# so the pacer, backoff, breaker and sweep accounting live at module scope
# where they actually survive.
class _SniperRuntimeState:
    """Pacer, backoff, breaker and sweep state shared across SeatSnipers."""

    def __init__(self):
        self._lock = threading.Lock()
        self.pacer = build_pacer()
        self.backoff_until: Optional[datetime] = None
        self.backoff_level: int = 0
        self.last_success_at: Optional[datetime] = None
        self.last_sweep_seconds: Optional[float] = None
        self.last_sweep: Optional[Dict] = None
        self.delisted_recheck_at: Optional[float] = None
        self.consecutive_failures: int = 0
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
        """Clear backoff after a successful call. Returns True if it cleared one."""
        with self._lock:
            was_backing_off = self.backoff_level > 0 or self.backoff_until is not None
            self.backoff_level = 0
            self.backoff_until = None
            self.last_success_at = datetime.now(timezone.utc)
            return was_backing_off

    def note_rate_limit_failure(self) -> int:
        """Count one blocked/network failure. Returns the consecutive count."""
        with self._lock:
            self.consecutive_failures += 1
            return self.consecutive_failures

    def clear_failures(self) -> None:
        """Banner answered; the blocked/network streak is broken."""
        with self._lock:
            self.consecutive_failures = 0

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
            self.last_success_at = None
            self.last_sweep_seconds = None
            self.last_sweep = None
            self.delisted_recheck_at = None
            self.consecutive_failures = 0
            self.consecutive_parse_failures = 0
            self.systemic_failure = False


runtime_state = _SniperRuntimeState()


def _pace() -> None:
    """BannerClient throttle hook: every HTTP request takes one pacer token.

    The pacer is looked up at call time so a reset (or a test) that swaps it
    takes effect immediately.
    """
    runtime_state.pacer.acquire()


def _pace_background() -> None:
    """Throttle hook for work that must not slow the sniper (the inventory)."""
    runtime_state.pacer.acquire(background=True)


class SeatSniper:
    """Refreshes seat availability for tracked courses."""

    def __init__(
        self,
        use_proxy: bool = False,
        banner: Optional[BannerClient] = None,
        fast_banner: Optional[BannerClient] = None,
    ):
        """`banner` pages the sweep's listings; `fast_banner` runs single-CRN
        checks on its own sessions so they never disturb a listing in
        progress. Clients passed in are left open on close, so the worker can
        keep its Banner sessions across sweeps."""
        self.db = SessionLocal()
        self._owned_clients: List[BannerClient] = []
        if banner is None:
            banner = BannerClient(
                throttle=_pace,
                proxy_url=settings.PROXY_URL if use_proxy else None,
            )
            self._owned_clients.append(banner)
        if fast_banner is None:
            fast_banner = banner.sibling()
            self._owned_clients.append(fast_banner)
        self.banner = banner
        self.fast_banner = fast_banner
        self._term_codes: Optional[List[str]] = None
        # Fast-lane bookkeeping for the current sweep.
        self._fast_checked: Set[CourseKey] = set()
        self._fast_lane_enabled = False
        self._next_poll = 0.0
        self._last_heartbeat = 0.0

    # --- Banner -----------------------------------------------------------

    def checked_term_codes(self) -> List[str]:
        """Open terms whose active tracks this sniper refreshes.

        Read once per SeatSniper, which the worker rebuilds every sweep, so a
        re-resolved term list is picked up within minutes.
        """
        if self._term_codes is None:
            self._term_codes = get_term_state(self.db).checked_term_codes
        return self._term_codes

    def check_seat_availability(self, crn: str, term_code: str) -> SeatCheckResult:
        """
        Look one CRN up directly, on the fast-lane session.

        Returns:
            SeatCheckResult whose status distinguishes a successful read from a
            throttle, a network failure, a cancelled section, and a response we
            could not parse.
        """
        return self._as_check_result(self.fast_banner.get_section(term_code, crn))

    @staticmethod
    def _as_check_result(result: BannerResult) -> SeatCheckResult:
        if not result.ok:
            return SeatCheckResult(result.status, detail=result.detail)
        data = result.section.seat_data()
        data["last_checked"] = utcnow()
        return SeatCheckResult(CheckStatus.OK, data=data, section=result.section)

    def _request_count(self) -> int:
        return self.banner.request_count + (
            self.fast_banner.request_count if self.fast_banner is not self.banner else 0
        )

    # --- Persistence ------------------------------------------------------
    #
    # A sweep runs for minutes while users keep deleting and pausing tracks,
    # so nothing here trusts what it loaded earlier. Each course and each
    # track is re-read before it is acted on and committed as its own unit;
    # a row that vanishes anyway rolls back only that unit, and the track (or
    # the course, with all its tracks) drops out of the sweep.

    def _refresh_tracks(self, tracks: Sequence[Track]) -> List[Track]:
        """Re-read tracks and their courses in one query.

        Returns the tracks still active, as this session's instances, in
        order. Tracks deleted (alone, or with their course) or deactivated
        since they were loaded are logged and left out.
        """
        ids = [sa_inspect(track).identity[0] for track in tracks]
        if not ids:
            return []
        fresh = {
            track.id: track
            for track in self.db.query(Track).join(Course)
            .options(contains_eager(Track.course))
            .filter(Track.id.in_(ids))
            .populate_existing()
        }
        live = []
        for track_id in ids:
            track = fresh.get(track_id)
            if track is None:
                logger.info("Track %d was deleted mid-sweep; dropping it from the sweep.", track_id)
            elif not track.is_active:
                logger.info(
                    "Track %d (CRN %s) was deactivated mid-sweep; dropping it from the sweep.",
                    track_id, track.course.crn,
                )
            else:
                live.append(track)
        return live

    def _live_course(self, tracks: List[Track]) -> Optional[Course]:
        """Prune `tracks` in place to the ones still active, and return
        their course, or None if nobody tracks it any more."""
        tracks[:] = self._refresh_tracks(tracks)
        return tracks[0].course if tracks else None

    def _refresh_tracked(self, crn_tracks: Dict[CourseKey, List[Track]]) -> None:
        """`_live_course` for every course in the sweep, in one query.
        Courses left with no active track leave `crn_tracks`."""
        everything = [track for tracks in crn_tracks.values() for track in tracks]
        alive = {id(track) for track in self._refresh_tracks(everything)}
        for key in list(crn_tracks):
            crn_tracks[key][:] = [t for t in crn_tracks[key] if id(t) in alive]
            if not crn_tracks[key]:
                del crn_tracks[key]

    def _commit_log(self, log: Optional[NotificationLog]) -> None:
        """Commit a staged notification log on its own.

        Used after an email has gone out, so the log of it is kept even when
        the rest of its unit could not be.
        """
        if log is None:
            return
        try:
            self.db.add(log)
            self.db.commit()
        except SQLAlchemyError as exc:
            self.db.rollback()
            logger.error(
                "Could not record the %s notification sent to user %s: %s",
                log.notification_type, log.user_id, exc,
            )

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

    def mark_section_gone(self, tracks: List[Track]) -> bool:
        """Record one confirmed "no such section" read for the course these
        tracks follow. Returns True on delist.

        A single miss is not proof of cancellation, so a section is only
        treated as cancelled once the streak clears the configured threshold.
        A course nobody tracks any more is left alone.
        """
        course = self._live_course(tracks)
        if course is None:
            return False
        crn, code, was_listed = course.crn, course.course_code, course.is_listed

        threshold = max(1, settings.SNIPER_SECTION_GONE_THRESHOLD)
        # Capped: once delisted the hourly recheck tier keeps landing here, and
        # the count past the threshold carries no information.
        streak = min(threshold, (course.section_gone_streak or 0) + 1)
        course.section_gone_streak = streak
        # Already delisted: the low-frequency recheck tier keeps the streak
        # ticking but there is nothing new to announce.
        delist = was_listed and streak >= threshold
        if delist:
            course.is_listed = False
            course.delisted_at = utcnow()

        try:
            self.db.commit()
        except VANISHED_ROW_ERRORS:
            self.db.rollback()
            logger.info("CRN %s (%s) was deleted mid-sweep; dropping it from the sweep.", crn, code)
            tracks.clear()
            return False

        if was_listed and not delist:
            logger.warning(
                "CRN %s (%s): Banner has no such section (%d/%d consecutive) - "
                "not delisting yet.",
                crn, code, streak, threshold,
            )
        if not delist:
            return False

        logger.error(
            "CRN %s (%s): SECTION CANCELLED - %d consecutive 'no such section' "
            "responses. Delisted; %d track(s) will stop being checked.",
            crn, code, streak, len(tracks),
        )

        for track in tracks:
            self.notify_section_cancelled(track)

        return True

    # --- Notifications ----------------------------------------------------

    def process_track_notifications(self, track: Track, new_seats: int) -> Tuple[bool, bool]:
        """
        Apply one fresh seat reading to a track, as one unit of work.

        Returns (alive, notified). A track deleted or deactivated mid-sweep
        is not alive, and nothing of it is written - except the log of an
        email that already went out.

        A track's first reading - or its first after a long gap - is a
        baseline, never a transition. A brand-new track carries whatever seat
        count the inventory last saw, and alerting on the difference between
        that and the first live read would be a false "seat open".
        """
        track_id = sa_inspect(track).identity[0]
        log = None
        try:
            if not track.is_active:
                logger.info("Track %d was deactivated mid-sweep; dropping it from the sweep.", track_id)
                return False, False

            now = utcnow()
            old_seats = track.last_seats
            last_read_age = _seconds_since(track.last_checked)
            is_baseline = last_read_age is None or last_read_age > TRACK_BASELINE_STALE_SECONDS

            track.last_seats = new_seats
            track.last_checked = now

            notification_type = None
            if is_baseline:
                track.last_status = "open" if new_seats > 0 else "closed"
            elif old_seats == 0 and new_seats > 0:
                track.last_status = "open"
                if track.notify_on_open:
                    notification_type = "seat_open"
            elif old_seats > 0 and new_seats == 0:
                track.last_status = "closed"
                if track.notify_on_close:
                    notification_type = "seat_closed"

            if notification_type:
                track.last_notified = now
                log = self.send_notification(track, notification_type, new_seats)

            # The track's new state and the log of its email land together,
            # so a failure here re-detects the transition next sweep.
            self.db.commit()
            return True, notification_type is not None
        except VANISHED_ROW_ERRORS:
            self.db.rollback()
            logger.info("Track %d was deleted mid-sweep; dropping it from the sweep.", track_id)
            # Its email went out while the user was tracking, so record it.
            self._commit_log(log)
            return False, log is not None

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
        """Tell one user their tracked section is gone, at most once.

        Nobody is told about a track they deleted or paused since the sweep
        loaded it.
        """
        live = self._refresh_tracks([track])
        if not live:
            return False
        track = live[0]
        try:
            if self.already_notified_cancelled(track.user_id, track.course_id):
                return False
        except Exception as e:
            logger.exception("Error checking cancellation notification log: %s", e)
            return False

        try:
            log = self.send_notification(track, "section_cancelled", 0)
        except VANISHED_ROW_ERRORS:
            self.db.rollback()
            logger.info(
                "Track %d was deleted mid-sweep; dropping it from the sweep.",
                sa_inspect(track).identity[0],
            )
            return False
        self._commit_log(log)
        return True

    def send_notification(self, track: Track, notification_type: str, seats: int) -> Optional[NotificationLog]:
        """
        Send notification via Email, and stage its log in the session.

        The caller commits the log with the rest of its unit of work. Returns
        the staged log, or None if no email was attempted. A track or course
        that vanished before the email went out raises one of
        VANISHED_ROW_ERRORS, so nobody is emailed about a deleted track.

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

            if success:
                logger.info(
                    "Sent %s email for CRN %s to %s",
                    notification_type, course.crn, user.email,
                )
            else:
                logger.error("Failed to send email: %s", error)
            return log

        except VANISHED_ROW_ERRORS:
            raise
        except Exception as e:
            logger.exception("Error sending notification: %s", e)
            return None


    # --- Tracked courses --------------------------------------------------

    def _tracked_query(self, listed: bool):
        return self.db.query(Track).join(Course).options(contains_eager(Track.course)).filter(
            Track.is_active == True,
            Course.term_code.in_(self.checked_term_codes()),
            Course.is_listed == (True if listed else False),
        )

    @staticmethod
    def _group_by_course(tracks: Sequence[Track]) -> Dict[CourseKey, List[Track]]:
        grouped: Dict[CourseKey, List[Track]] = {}
        for track in tracks:
            course_key = (track.course.term_code, track.course.crn)
            grouped.setdefault(course_key, []).append(track)
        return grouped

    def load_tracked_courses(self, listed: bool = True) -> Dict[CourseKey, List[Track]]:
        """Active tracks in every open term, grouped by term-scoped CRN.

        Tracks in terms Purdue has made View Only stay in the database but do
        not consume worker time. `listed=False` selects the delisted courses
        handled by the low-frequency recheck tier.
        """
        return self._group_by_course(self._tracked_query(listed).all())

    def load_never_checked_courses(self) -> Dict[CourseKey, List[Track]]:
        """Listed tracked courses that have no successful reading yet."""
        return self._group_by_course(
            self._tracked_query(listed=True).filter(Course.last_checked.is_(None)).all()
        )

    # --- Applying what Banner said ----------------------------------------

    def apply_reading(self, tracks: List[Track], section: SectionSnapshot, summary: SweepSummary) -> None:
        """Apply one fresh section reading to the course these tracks follow,
        and to every one of them that is still active.

        The only place a reading lands, whether it came from a listing or a
        single-CRN check: relisting, the seat columns (capacity, enrolled, and
        remaining capped by the cross-list pool), and each track's baseline or
        notification all happen here. The course is one unit of work and
        each track another; `tracks` is pruned in place of any that turn out
        deleted or deactivated, and emptied if the course itself is gone.
        """
        course = self._live_course(tracks)
        if course is None:
            return
        key: CourseKey = (course.term_code, course.crn)
        crn, code = course.crn, course.course_code

        seat_data = section.seat_data()
        new_seats = seat_data["seats_remaining"]
        logger.log(
            logging.INFO if course.seats_remaining != new_seats or course.last_checked is None else logging.DEBUG,
            "CRN %s (%s): %d/%d seats available",
            crn, code, new_seats, seat_data["seats_capacity"],
        )

        moved = bool(section.course_code) and section.course_code != code
        if moved:
            # Sweeps find a course through its subject and number, so keep
            # them in step with Banner or the course drops out of its listing.
            course.course_code = section.course_code
        relisted = self.mark_section_present(course)
        course.seats_capacity = seat_data["seats_capacity"]
        course.seats_enrolled = seat_data["seats_enrolled"]
        course.seats_remaining = new_seats
        course.last_checked = utcnow()
        try:
            self.db.commit()
        except VANISHED_ROW_ERRORS:
            self.db.rollback()
            logger.info("CRN %s (%s) was deleted mid-sweep; dropping it from the sweep.", crn, code)
            tracks.clear()
            return

        if moved:
            logger.warning(
                "CRN %s: Banner now lists it as %s (was %s); updated.",
                crn, section.course_code, code,
            )
        if relisted:
            summary.sections_relisted += 1
            logger.warning(
                "CRN %s (%s): RELISTED - Banner lists the section again, "
                "resuming seat checks.",
                crn, section.course_code if moved else code,
            )

        for track in list(tracks):
            alive, notified = self.process_track_notifications(track, new_seats)
            if notified:
                summary.notifications_sent += 1
            if not alive:
                tracks.remove(track)

        summary.refreshed.add(key)

    def _note_call_ok(self, summary: SweepSummary) -> None:
        """Bookkeeping for one Banner call that returned usable data."""
        summary.record(CheckStatus.OK)
        summary.calls_ok += 1
        runtime_state.note_valid_response()
        runtime_state.clear_failures()
        raised = runtime_state.pacer.record_success()
        if raised:
            logger.info(
                "Pacer rate increased %.3f -> %.3f req/s after a clean run.",
                raised[0], raised[1],
            )
        if runtime_state.record_success():
            logger.info("Sniper backoff cleared after a successful request.")

    def _note_call_failed(
        self, status: CheckStatus, detail: str, summary: SweepSummary
    ) -> None:
        """Classify one failed Banner call, and trip the breaker or the
        systemic guard when the failures add up."""
        summary.record(status)

        if status is CheckStatus.BLOCKED:
            old_rate, new_rate = runtime_state.pacer.record_block()
            logger.error(
                "BLOCKED by Purdue rate limiting - %s. Pacer rate cut %.3f -> "
                "%.3f req/s, idling %.0fs.",
                detail, old_rate, new_rate, runtime_state.pacer.recovery_seconds,
            )
        elif status is CheckStatus.NETWORK_ERROR:
            logger.warning("Network error - %s", detail)
        else:
            logger.error(
                "PARSE FAILED - Banner answered with something we do not "
                "understand: %s", detail,
            )
            if runtime_state.note_parse_failure():
                summary.systemic_failure = True
                delay_seconds = runtime_state.trip_systemic_backoff()
                logger.critical(
                    "SNIPER SYSTEMIC FAILURE: %d consecutive responses from Banner "
                    "could not be parsed (latest: %s). This looks like Purdue "
                    "changed or retired the endpoint, not a bad row. Pausing all "
                    "requests for %.0fs; one probe per pause until it parses again.",
                    settings.SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES, detail, delay_seconds,
                )

        if status in (CheckStatus.BLOCKED, CheckStatus.NETWORK_ERROR):
            failures = runtime_state.note_rate_limit_failure()
            if failures >= max(1, settings.SNIPER_MAX_CONSECUTIVE_FAILURES):
                runtime_state.clear_failures()
                summary.breaker_tripped = True
                delay_seconds = runtime_state.trip_backoff()
                logger.error(
                    "CIRCUIT BREAKER TRIPPED: %d consecutive blocked/network "
                    "failures. Stopping this sweep and backing off for %.1fs "
                    "(level %d) before contacting Purdue again.",
                    failures, delay_seconds, runtime_state.backoff_level,
                )
        else:
            runtime_state.clear_failures()

    def _apply_single_result(
        self, tracks: List[Track], label: str, result: SeatCheckResult, summary: SweepSummary
    ) -> None:
        """Everything one single-CRN check implies. `label` names the course."""
        summary.attempted += 1
        summary.single_checks += 1

        if result.ok:
            self._note_call_ok(summary)
            self.apply_reading(tracks, result.section, summary)
            return

        if result.status is CheckStatus.SECTION_GONE:
            # A valid session found no such CRN: an answer, not a failure.
            summary.record(CheckStatus.SECTION_GONE)
            runtime_state.note_valid_response()
            runtime_state.clear_failures()
            if self.mark_section_gone(tracks):
                summary.sections_delisted += 1
            return

        if result.status is CheckStatus.INCONCLUSIVE:
            # Banner answered, but not with proof either way: neither a
            # reading nor a miss, and no sign of trouble with Banner or with
            # us, so the course stays exactly as it was and nothing counts
            # toward the breaker or the systemic guard.
            summary.record(CheckStatus.INCONCLUSIVE)
            logger.warning("%s: CRN lookup inconclusive, changing nothing - %s", label, result.detail)
            return

        self._note_call_failed(result.status, f"{label}: {result.detail}", summary)

    def check_one_course(self, tracks: List[Track], summary: SweepSummary) -> Optional[SeatCheckResult]:
        """Look the course these tracks follow up by CRN (paced per request)
        and apply the result. Returns None, without asking Banner, if nobody
        tracks the course any more."""
        course = self._live_course(tracks)
        if course is None:
            return None
        label = f"CRN {course.crn} ({course.course_code})"
        result = self.check_seat_availability(course.crn, course.term_code)
        self._apply_single_result(tracks, label, result, summary)
        return result

    def _record_listing_miss(self, tracks: List[Track], summary: SweepSummary) -> None:
        """A complete listing of the course's group did not contain it.

        That counts toward the cancellation streak. The miss that would
        delist the section and email its trackers is confirmed by a direct
        CRN lookup first: if Banner still has the CRN under another subject
        or number, the lookup reads it, re-files it, and resets the streak.
        """
        course = self._live_course(tracks)
        if course is None:
            return
        threshold = max(1, settings.SNIPER_SECTION_GONE_THRESHOLD)
        if course.is_listed and (course.section_gone_streak or 0) + 1 >= threshold:
            logger.warning(
                "CRN %s (%s): missing from a complete listing again - confirming "
                "by CRN before treating it as cancelled.",
                course.crn, course.course_code,
            )
            self.check_one_course(tracks, summary)
            return
        if self.mark_section_gone(tracks):
            summary.sections_delisted += 1

    # --- Sweeps -----------------------------------------------------------

    @staticmethod
    def _should_stop(summary: SweepSummary, stop_event: Optional[threading.Event]) -> bool:
        if stop_event is not None and stop_event.is_set():
            return True
        return summary.breaker_tripped or summary.systemic_failure

    def run_fast_lane(self, summary: SweepSummary, stop_event: Optional[threading.Event] = None) -> int:
        """Check a few never-read courses by CRN. Returns how many it checked.

        Each course is fast-laned at most once per SeatSniper (one sweep); if
        its check fails, its group in the sweep reads it anyway.
        """
        checked = 0
        candidates = self.load_never_checked_courses()
        for key in sorted(candidates):
            if checked >= FAST_LANE_MAX_PER_POLL or self._should_stop(summary, stop_event):
                break
            if key in self._fast_checked:
                continue
            self._fast_checked.add(key)
            logger.info("CRN %s (term %s): newly tracked, checking it now.", key[1], key[0])
            if self.check_one_course(candidates[key], summary) is not None:
                checked += 1
        return checked

    def _between_calls(self, summary: SweepSummary, stop_event: Optional[threading.Event]) -> None:
        """Run between listing pages: the new-track fast lane and the heartbeat."""
        clock = runtime_state.pacer.clock
        if self._fast_lane_enabled and clock() >= self._next_poll:
            self.run_fast_lane(summary, stop_event)
            self._next_poll = clock() + max(1, settings.SNIPER_NEW_TRACK_POLL_SECONDS)
        if clock() - self._last_heartbeat >= BACKOFF_HEARTBEAT_INTERVAL_SECONDS:
            self.write_heartbeat("running")

    def _fetch_group(
        self,
        group: SweepGroup,
        crn_tracks: Dict[CourseKey, List[Track]],
        summary: SweepSummary,
        stop_event: Optional[threading.Event],
    ) -> None:
        """Page one listing, apply every tracked section in it, and - only if
        the listing turned out complete - count the tracked sections it lacked.
        """
        term = group.term_code
        # Re-read every tracked course first, so tracks deleted or paused
        # since the sweep (or the last group) began drop out.
        self._refresh_tracked(crn_tracks)
        covered = []
        for key, tracks in crn_tracks.items():
            parts = split_course_code(tracks[0].course.course_code)
            if parts is not None and group.covers(key[0], parts[0], parts[1]):
                covered.append(key)
        summary.groups += 1

        seen: Set[str] = set()
        totals: Set[int] = set()
        sessions: Set[str] = set()
        rows_received = 0
        complete = True
        finished = False
        incomplete_reason = ""

        pages = self.banner.iter_listing_pages(term, group.subjects, group.course_number)
        try:
            for page in pages:
                summary.attempted += 1
                summary.pages += 1
                totals.add(page.total)
                sessions.add(page.session_id)
                rows_received += len(page.rows)

                parsed = page.parse()
                if page.rows and not parsed.sections:
                    # Not one odd row: Banner's row shape itself changed.
                    self._note_call_failed(
                        CheckStatus.PARSE_FAILED,
                        f"{group.describe()} page at {page.offset}: no row parsed "
                        f"({parsed.bad_rows[0][1]})",
                        summary,
                    )
                    complete, incomplete_reason = False, "a page did not parse"
                    break
                self._note_call_ok(summary)

                for crn, reason in parsed.bad_rows:
                    if crn is None:
                        complete, incomplete_reason = False, "a row had no readable CRN"
                    else:
                        seen.add(crn)
                    logger.error(
                        "%s: skipping a row that did not parse (CRN %s): %s",
                        group.describe(), crn or "?", reason,
                    )

                for section in parsed.sections:
                    seen.add(section.crn)
                    key = (term, section.crn)
                    tracks = crn_tracks.get(key)
                    if tracks:
                        self.apply_reading(tracks, section, summary)
                        if not tracks:
                            del crn_tracks[key]

                self._between_calls(summary, stop_event)
                if self._should_stop(summary, stop_event):
                    complete, incomplete_reason = False, "the sweep stopped"
                    break
            else:
                finished = True
        except BannerError as exc:
            summary.attempted += 1
            self._note_call_failed(exc.status, f"{group.describe()}: {exc.detail}", summary)
            complete, incomplete_reason = False, f"{exc.status.value}"
        finally:
            pages.close()

        if complete and finished:
            if len(sessions) > 1:
                complete, incomplete_reason = False, "the session was re-initialised mid-listing"
            elif len(totals) != 1:
                complete, incomplete_reason = False, f"totalCount changed mid-listing ({sorted(totals)})"
            elif rows_received != next(iter(totals)) or len(seen) != rows_received:
                complete, incomplete_reason = False, (
                    f"{rows_received} rows, {len(seen)} distinct, for totalCount {next(iter(totals))}"
                )
        complete = complete and finished

        if not complete:
            missing = [key for key in covered if key[1] not in seen]
            if missing:
                logger.warning(
                    "%s: listing incomplete (%s); %d tracked section(s) not in it "
                    "are neither read nor counted missing.",
                    group.describe(), incomplete_reason or "unfinished", len(missing),
                )
            return

        summary.complete_groups += 1
        for key in sorted(covered):
            tracks = crn_tracks.get(key)
            if not tracks or key[1] in seen or key in summary.refreshed:
                continue
            self._record_listing_miss(tracks, summary)
            if not tracks:
                del crn_tracks[key]
            if self._should_stop(summary, stop_event):
                break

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

    def run_sweep(
        self,
        stop_event: Optional[threading.Event] = None,
        listed: bool = True,
    ) -> SweepSummary:
        """Refresh every tracked course once, in as few listings as possible.

        `listed=False` sweeps the delisted courses instead (the recheck tier).
        Never-read courses get a fast-lane CRN check up front and the fast
        lane keeps polling between listing pages, so a brand-new track is
        read within seconds even while a long listing is paging.
        """
        clock = runtime_state.pacer.clock
        summary = SweepSummary(started_at=clock())
        requests_before = self._request_count()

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

        crn_tracks = self.load_tracked_courses(listed=listed)
        summary.total_courses = len(crn_tracks)
        if not crn_tracks:
            if listed:
                logger.info("No active tracks found.")
            return summary

        courses = [tracks[0].course for _, tracks in sorted(crn_tracks.items())]
        plan, unplannable = plan_for_courses(self.db, courses)
        # Keys, not Course objects: a course can be deleted before its turn.
        unplannable_keys = [(course.term_code, course.crn) for course in unplannable]
        summary.planned_groups = len(plan.groups)
        summary.planned_requests = plan.estimated_requests + 2 * len(unplannable)
        logger.info(
            "Sweeping %d %s course(s) in %d listing(s), ~%d request(s) at %.3f req/s: %s",
            summary.total_courses, "tracked" if listed else "delisted",
            len(plan.groups), summary.planned_requests, runtime_state.pacer.rate,
            plan.describe() or "none",
        )

        self._fast_lane_enabled = listed
        self._last_heartbeat = clock()
        if listed:
            self.run_fast_lane(summary, stop_event)
            self._next_poll = clock() + max(1, settings.SNIPER_NEW_TRACK_POLL_SECONDS)

        for key in unplannable_keys:
            if self._should_stop(summary, stop_event):
                break
            tracks = crn_tracks.get(key)
            if tracks:
                self.check_one_course(tracks, summary)

        for group in plan.groups:
            if self._should_stop(summary, stop_event):
                break
            self._fetch_group(group, crn_tracks, summary, stop_event)

        summary.requests = self._request_count() - requests_before
        summary.duration_seconds = clock() - summary.started_at
        if listed:
            runtime_state.last_sweep_seconds = summary.duration_seconds
            runtime_state.last_sweep = summary.as_dict()
        self._log_sweep(summary, listed)
        return summary

    def recheck_delisted_courses(
        self, stop_event: Optional[threading.Event] = None
    ) -> SweepSummary:
        """Low-frequency tier: give delisted sections a chance to come back.

        The main sweep only covers listed courses, so without this a section
        delisted once could never be relisted even if Purdue restored it. It
        uses the same grouped listings; a delisted section that is still
        missing only ticks its (capped) streak and notifies nobody.
        """
        if runtime_state.backoff_remaining_seconds() > 0:
            return SweepSummary()
        return self.run_sweep(stop_event=stop_event, listed=False)

    def wait_for_next_sweep(
        self, sweep_started_at: float, stop_event: Optional[threading.Event] = None
    ) -> SweepSummary:
        """Idle until SNIPER_MIN_SWEEP_SECONDS after the last sweep began,
        running the fast lane every poll interval so new tracks are read
        within seconds. Returns what the fast lane did."""
        clock = runtime_state.pacer.clock
        summary = SweepSummary(started_at=clock())
        requests_before = self._request_count()
        self._fast_checked = set()
        poll_seconds = max(1, settings.SNIPER_NEW_TRACK_POLL_SECONDS)
        next_sweep = sweep_started_at + max(0, settings.SNIPER_MIN_SWEEP_SECONDS)
        last_heartbeat = clock()

        while not self._should_stop(summary, stop_event):
            remaining = next_sweep - clock()
            if remaining <= 0:
                break
            _sleep_on_pacer_clock(min(remaining, poll_seconds), stop_event)
            if clock() < next_sweep:
                self.run_fast_lane(summary, stop_event)
            if clock() - last_heartbeat >= BACKOFF_HEARTBEAT_INTERVAL_SECONDS:
                self.write_heartbeat("idle")
                last_heartbeat = clock()

        summary.requests = self._request_count() - requests_before
        if summary.attempted:
            logger.info(
                "Fast lane between sweeps: read %d new course(s) with %d request(s).",
                summary.checked, summary.requests,
            )
        return summary

    # --- Observability ----------------------------------------------------

    def write_heartbeat(self, state: str, summary: Optional[SweepSummary] = None) -> None:
        """Record that the worker is alive, for the health endpoint and alerts.

        `sweep` is the given summary, or else the last completed sweep, so
        heartbeats written mid-sweep or while idle still say what the worker
        last achieved.
        """
        self._last_heartbeat = runtime_state.pacer.clock()
        last_success = runtime_state.last_success_at
        payload = {
            "state": state,
            "last_success_at": last_success.isoformat() if last_success else None,
            "pacer_rate": runtime_state.pacer.rate,
            "backoff_remaining_seconds": runtime_state.backoff_remaining_seconds(),
            "consecutive_parse_failures": runtime_state.consecutive_parse_failures,
            "systemic_failure": runtime_state.systemic_failure,
            "last_sweep_seconds": runtime_state.last_sweep_seconds,
            "sweep": summary.as_dict() if summary is not None else runtime_state.last_sweep,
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

    def _log_sweep(self, summary: SweepSummary, listed: bool) -> None:
        """Emit the per-sweep line, loudly when the sweep was abnormal."""
        label = "Sweep" if listed else "Delisted recheck"
        detail = (
            f"refreshed {summary.checked}/{summary.total_courses} "
            f"{'tracked' if listed else 'delisted'} course(s) with {summary.requests} "
            f"request(s) in {summary.duration_seconds:.1f}s - {summary.groups} listing(s) "
            f"({summary.complete_groups} complete, {summary.pages} page(s)), "
            f"{summary.single_checks} single check(s); "
            f"notifications sent {summary.notifications_sent}"
        )
        if summary.sections_delisted:
            detail += f", {summary.sections_delisted} section(s) delisted"
        if summary.sections_relisted:
            detail += f", {summary.sections_relisted} section(s) relisted"
        inconclusive = summary.status_counts.get(CheckStatus.INCONCLUSIVE, 0)
        if inconclusive:
            detail += f", {inconclusive} inconclusive CRN lookup(s)"

        # The failure mode that hid the 2026-08-25 outage: zero successful
        # reads with courses to check looked exactly like a normal cycle in the
        # logs. It never will again.
        if listed and summary.attempted > 0 and summary.calls_ok == 0:
            dominant = summary.dominant_failure
            reason = dominant.value if dominant else "no requests attempted"
            logger.critical(
                "SNIPER NOT FUNCTIONING: 0 of %d attempted Banner calls succeeded "
                "against %d tracked course(s). Dominant failure: %s. No "
                "seat-open notifications can be sent while this persists. (%s)",
                summary.attempted, summary.total_courses, reason, detail,
            )
            return

        answered = summary.status_counts.get(CheckStatus.SECTION_GONE, 0) + inconclusive
        failures = summary.attempted - summary.calls_ok - answered
        if failures or summary.breaker_tripped or summary.systemic_failure:
            logger.warning("%s finished with %d failed call(s): %s", label, failures, detail)
        else:
            logger.info("%s complete: %s", label, detail)

    def close(self):
        """Clean up resources"""
        for client in self._owned_clients:
            client.close()
        if self.db:
            self.db.close()

    def __enter__(self):
        """Context manager entry"""
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        """Context manager exit"""
        self.close()


def run_sniper_forever(stop_event: Optional[threading.Event] = None) -> None:
    """Sweep the tracked courses continuously until asked to stop.

    Each iteration builds a fresh SeatSniper - so the database session stays
    healthy and the tracked-course and term lists are reloaded - runs the
    hourly delisted tier when due, sweeps every tracked course once, and then
    idles (running the new-track fast lane) until SNIPER_MIN_SWEEP_SECONDS
    have passed since the sweep began. The Banner clients, and with them the
    sessions, live across sweeps; pacer, backoff and breaker state live in
    `runtime_state`. After every sweep the worker heartbeats, evaluates health
    for alerting, and pings the dead-man's switch if healthy.
    """
    from .alerts import report_sweep

    logger.info(
        "Seat sniper starting: a sweep at most every %ds, new-track fast lane "
        "every %ds, pacer starting at %.3f req/s (clamped to %.2f-%.2f).",
        settings.SNIPER_MIN_SWEEP_SECONDS, settings.SNIPER_NEW_TRACK_POLL_SECONDS,
        runtime_state.pacer.rate, settings.SNIPER_PACER_MIN_RATE, settings.SNIPER_PACER_MAX_RATE,
    )

    banner = BannerClient(throttle=_pace)
    fast_banner = banner.sibling()
    try:
        while stop_event is None or not stop_event.is_set():
            try:
                with SeatSniper(banner=banner, fast_banner=fast_banner) as sniper:
                    if runtime_state.due_for_delisted_recheck(runtime_state.pacer.clock()):
                        sniper.recheck_delisted_courses(stop_event=stop_event)

                    summary = sniper.run_sweep(stop_event=stop_event)
                    sniper.log_staleness()
                    sniper.write_heartbeat(
                        "idle" if summary.total_courses == 0 else "running", summary
                    )
                    report_sweep(sniper.db)
                    sniper.wait_for_next_sweep(summary.started_at, stop_event)

            except Exception as e:
                logger.exception("Seat sniper loop error, retrying shortly: %s", e)
                _interruptible_sleep(30, stop_event)
    finally:
        banner.close()
        fast_banner.close()

    logger.info("Seat sniper stopped.")


def _interruptible_sleep(seconds: float, stop_event: Optional[threading.Event]) -> None:
    if stop_event is None:
        time.sleep(seconds)
    else:
        stop_event.wait(seconds)


def _sleep_on_pacer_clock(seconds: float, stop_event: Optional[threading.Event]) -> None:
    """Idle on the same clock the sweep schedule is measured on.

    In production that is real time, interruptible by `stop_event`; tests
    drive the pacer on a virtual clock, and sleeping it advances that clock.
    """
    if runtime_state.pacer.sleeper is time.sleep:
        _interruptible_sleep(seconds, stop_event)
    else:
        runtime_state.pacer.sleeper(seconds)


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_sniper_forever()
