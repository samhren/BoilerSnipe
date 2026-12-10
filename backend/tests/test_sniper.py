"""Tests for the seat sniper's pacing, resilience and cancelled-section handling.

Every HTTP call goes to a `FakeBanner` and the pacer runs on a virtual clock,
so nothing here waits or touches the network.

Three incidents shape these tests. The 2026-08-25 outage was invisible: Purdue
returned HTTP 200 block pages for 24 hours and the sniper reported them the same
way it reports a parse miss. As of 2026-08-27 four tracked CRNs had been
silently dead for up to 21 days, because a cancelled section also classified as
a parse failure. And from 2026-10-10 every check failed with PARSE_FAILED for
two months after Purdue retired Banner 8, and the worker kept hammering the
dead endpoint without anyone being told.
"""

from datetime import timedelta

import pytest

from app import models
from app.health import read_heartbeat
from app.timeutil import utcnow
from app.config import settings
from workers import sniper as sniper_module
from workers.purdue_banner import BannerClient
from workers.sniper import (
    AdaptivePacer,
    CheckStatus,
    SeatSniper,
    build_pacer,
    runtime_state,
)
from tests.fakes import (
    F5_REJECTION_PAGE,
    NON_JSON_PAGE,
    FakeBanner,
    FakeResponse,
    echo_seats,
    load_json,
    search_payload,
    section_row,
)

CURRENT_TERM = "202720"


class VirtualClock:
    """A clock whose only way to advance is sleeping.

    The pacer's whole job is deciding how long to wait, so driving it on real
    time would make every assertion about that a race. Here `elapsed` is exactly
    the pacer's own accounting.
    """

    def __init__(self):
        self.now = 1000.0
        self.sleeps = []

    def monotonic(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds

    @property
    def elapsed(self):
        return self.now - 1000.0


@pytest.fixture
def clock():
    return VirtualClock()


@pytest.fixture
def no_sleep(monkeypatch):
    """Backoff waits are real in production; tests should not sit through them."""
    slept = []
    monkeypatch.setattr(sniper_module.time, "sleep", slept.append)
    return slept


@pytest.fixture
def fast_pacer(clock):
    """Install a virtual-clock pacer as the process-wide one.

    Tests that care about scheduling rather than pacing get a pacer that never
    blocks real time but still records every wait it imposed.
    """
    runtime_state.pacer = build_pacer(clock=clock.monotonic, sleeper=clock.sleep)
    return runtime_state.pacer


OPEN = echo_seats(capacity=27, enrolled=23)        # 4 seats left
FULL = echo_seats(capacity=27, enrolled=27)        # 0 seats left
BLOCKED = FakeResponse(429, "")
F5_BLOCK = FakeResponse(200, F5_REJECTION_PAGE)
GONE = load_json("keyword_no_match.json")
UNPARSEABLE = FakeResponse(200, NON_JSON_PAGE)


def make_sniper(search=None, default=None):
    """A SeatSniper whose Banner client talks to a FakeBanner, paced as in production."""
    fake = FakeBanner(search=search, default_search=default)
    banner = BannerClient(
        base_url="https://example.test/StudentRegistrationSsb",
        http_factory=fake,
        throttle=sniper_module._pace,
    )
    sniper = SeatSniper(banner=banner)
    sniper.fake = fake
    return sniper


def seed_tracks(session, count, term_code=CURRENT_TERM, users=1, is_listed=True,
                checked=True, crn_base=10000):
    """Create `count` distinct tracked courses, each tracked by every user.

    By default courses and tracks look like they were checked a minute ago, so
    tests about rotation are not reshuffled by the never-checked priority.
    """
    recent = utcnow() - timedelta(minutes=1)
    user_rows = []
    for u in range(users):
        user = models.User(email=f"student{u}-{crn_base}@purdue.edu", hashed_password="x")
        session.add(user)
        user_rows.append(user)
    session.flush()

    courses = []
    for i in range(count):
        course = models.Course(
            crn=f"{crn_base + i}",
            course_code=f"CS {crn_base + i}",
            title=f"Course {i}",
            term_code=term_code,
            is_listed=is_listed,
            seats_capacity=27,
            seats_enrolled=27,
            seats_remaining=0,
            last_checked=recent if checked else None,
        )
        session.add(course)
        session.flush()
        courses.append(course)
        for user in user_rows:
            session.add(models.Track(
                user_id=user.id,
                course_id=course.id,
                is_active=True,
                notify_on_open=False,
                notify_on_close=False,
                last_seats=0,
                last_checked=recent if checked else None,
            ))
    session.commit()
    return courses


@pytest.fixture
def db(db_session, resolved_terms):
    """A database with the real term list resolved: Spring 2027 current, Fall 2026 open."""
    return db_session


# --- Outcome classification through the sniper ---------------------------

def test_block_on_200_is_classified_blocked(db, fast_pacer):
    """The F5 rejection page arrives as HTTP 200, like the 2026-08-25 block page."""
    result = make_sniper([F5_BLOCK]).check_seat_availability("12946", CURRENT_TERM)

    assert result.status is CheckStatus.BLOCKED
    assert result.data is None
    assert result.is_rate_limit_signal


def test_real_section_parses_into_seat_data(db, fast_pacer):
    result = make_sniper([load_json("keyword_13117.json")]).check_seat_availability("13117", CURRENT_TERM)

    assert result.status is CheckStatus.OK
    assert result.data["seats_capacity"] == 24
    assert result.data["seats_enrolled"] == 24
    assert result.data["seats_remaining"] == 0
    assert result.data["last_checked"] is not None


def test_cross_listed_section_writes_the_pool_limit(db, fast_pacer):
    """CRN 29046: the cross-list pool (38) is tighter than its own seats (85)."""
    row = next(r for r in load_json("subject_ece_page0.json")["data"] if r["courseReferenceNumber"] == "29046")
    course = seed_tracks(db, 1, crn_base=29046)[0]

    make_sniper([search_payload([row])]).run_queue_segment(max_courses=1)

    db.refresh(course)
    assert course.seats_capacity == 120
    assert course.seats_enrolled == 35
    assert course.seats_remaining == 38


def test_unparseable_response_is_parse_failed_not_blocked(db, fast_pacer):
    result = make_sniper([UNPARSEABLE]).check_seat_availability("12946", CURRENT_TERM)

    assert result.status is CheckStatus.PARSE_FAILED
    assert not result.is_rate_limit_signal


def test_missing_section_is_section_gone_not_parse_failed(db, fast_pacer):
    result = make_sniper([GONE]).check_seat_availability("24805", CURRENT_TERM)

    assert result.status is CheckStatus.SECTION_GONE
    assert not result.is_rate_limit_signal
    assert result.data is None


# --- The adaptive pacer ---------------------------------------------------

def test_pacer_starts_empty_and_does_not_burst(clock):
    """A process restart must never fire a burst into an active limit."""
    pacer = AdaptivePacer(
        start_rate=0.5, min_rate=0.2, max_rate=0.9, recovery_seconds=15.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )

    # Even the very first acquire waits a full interval.
    waited = pacer.acquire()
    assert waited == pytest.approx(1 / 0.5, rel=1e-6)

    for _ in range(9):
        pacer.acquire()

    # Ten requests at 0.5 req/s is ten intervals, not an instant burst.
    assert clock.elapsed == pytest.approx(10 / 0.5, rel=1e-6)


def test_pacer_does_not_bank_idle_time_into_a_burst(clock):
    """Capacity is one token: idling for an hour still buys one free request."""
    pacer = AdaptivePacer(
        start_rate=0.5, min_rate=0.3, max_rate=0.9, recovery_seconds=0.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )
    pacer.acquire()
    clock.now += 3600  # a long idle stretch

    assert pacer.acquire() == 0.0, "the single banked token is free"
    assert pacer.acquire() == pytest.approx(2.0), "the second one is not"


def test_pacer_decreases_multiplicatively_on_a_block(clock):
    pacer = AdaptivePacer(
        start_rate=0.75, min_rate=0.3, max_rate=0.9, recovery_seconds=12.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )

    old, new = pacer.record_block()
    assert old == pytest.approx(0.75)
    assert new == pytest.approx(0.525)
    assert pacer.rate == pytest.approx(0.525)

    # And it idles for the recovery window before the next request.
    pacer.acquire()
    assert clock.elapsed >= 12.0


def test_pacer_increases_additively_after_a_clean_streak(clock):
    pacer = AdaptivePacer(
        start_rate=0.75, min_rate=0.3, max_rate=0.9, recovery_seconds=12.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )

    for _ in range(24):
        assert pacer.record_success() is None, "must not creep up early"
    assert pacer.rate == pytest.approx(0.75)

    raised = pacer.record_success()
    assert raised == (pytest.approx(0.75), pytest.approx(0.77))
    assert pacer.consecutive_successes == 0, "the streak restarts after a raise"


def test_pacer_block_resets_the_success_streak(clock):
    pacer = AdaptivePacer(
        start_rate=0.75, min_rate=0.3, max_rate=0.9, recovery_seconds=1.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=5,
        clock=clock.monotonic, sleeper=clock.sleep,
    )
    for _ in range(4):
        pacer.record_success()
    pacer.record_block()

    assert pacer.consecutive_successes == 0
    for _ in range(4):
        assert pacer.record_success() is None


def test_pacer_rate_is_clamped_to_the_configured_band(clock):
    pacer = AdaptivePacer(
        start_rate=0.75, min_rate=0.30, max_rate=0.90, recovery_seconds=0.0,
        decrease_factor=0.5, increase_step=0.5, increase_after=1,
        clock=clock.monotonic, sleeper=clock.sleep,
    )

    for _ in range(20):
        pacer.record_block()
    assert pacer.rate == pytest.approx(0.30), "never below the floor"

    for _ in range(20):
        pacer.record_success()
    assert pacer.rate == pytest.approx(0.90), "never above the ceiling"


def test_pacer_start_rate_outside_the_band_is_clamped(clock):
    high = AdaptivePacer(
        start_rate=5.0, min_rate=0.3, max_rate=0.9, recovery_seconds=0.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )
    assert high.rate == pytest.approx(0.9)


def test_default_start_rate_is_conservative():
    """The new host's limiter is unmeasured, so start well under 1 req/s."""
    assert settings.SNIPER_PACER_START_RATE <= 0.5


def test_pacer_state_survives_across_two_sniper_constructions(db, no_sleep, fast_pacer):
    """Per-instance pacer state would reset every refresh and buy nothing."""
    seed_tracks(db, 2)

    first = make_sniper([BLOCKED], default=FULL)
    first.run_queue_segment(max_courses=2)
    cut_rate = runtime_state.pacer.rate
    assert cut_rate == pytest.approx(settings.SNIPER_PACER_START_RATE * 0.70)

    # A brand new SeatSniper, as the continuous loop builds every refresh.
    second = make_sniper(default=FULL)
    second.run_queue_segment(max_courses=2)

    assert runtime_state.pacer.rate == pytest.approx(cut_rate), \
        "the cut rate must carry over, not reset to the start rate"


def test_every_http_request_goes_through_the_pacer(db, no_sleep, fast_pacer, clock):
    """Session init and resets cost requests too, so the pacer must see them."""
    seed_tracks(db, 5)
    sniper = make_sniper(default=FULL)
    sniper.run_queue_segment(max_courses=5)

    # One session init, five searches, and a reset before each search but the first.
    assert sniper.fake.paths().count("/ssb/term/search") == 1
    assert len(sniper.fake.searches) == 5
    assert len(sniper.fake.calls) == 10
    assert clock.elapsed == pytest.approx(10 / settings.SNIPER_PACER_START_RATE, rel=1e-6)


# --- Circuit breaker ------------------------------------------------------

def test_breaker_stops_the_walk_after_consecutive_failures(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 5)
    seed_tracks(db, 20)

    sniper = make_sniper(default=BLOCKED)
    summary = sniper.run_queue_segment(max_courses=20)

    assert summary.breaker_tripped
    assert summary.attempted == 5, "must stop at the threshold, not grind all 20"
    assert summary.checked == 0
    assert len(sniper.fake.searches) == 5


def test_breaker_resets_on_an_interleaved_success(db, no_sleep, fast_pacer, monkeypatch):
    """Only *consecutive* failures trip the breaker."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 3)
    seed_tracks(db, 6)

    # fail, fail, ok, fail, fail, ok - never three in a row
    sniper = make_sniper([BLOCKED, BLOCKED, FULL, BLOCKED, BLOCKED, FULL])
    summary = sniper.run_queue_segment(max_courses=6)

    assert not summary.breaker_tripped
    assert summary.attempted == 6
    assert summary.checked == 2


def test_cancelled_sections_alone_do_not_trip_the_breaker(db, no_sleep, fast_pacer, monkeypatch):
    """A run of cancelled sections is not a throttle and must not read as one."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 3)
    seed_tracks(db, 5)

    summary = make_sniper(default=GONE).run_queue_segment(max_courses=5)

    assert not summary.breaker_tripped
    assert not summary.systemic_failure
    assert summary.status_counts[CheckStatus.SECTION_GONE] == 5
    assert runtime_state.pacer.rate == pytest.approx(settings.SNIPER_PACER_START_RATE), \
        "a dead CRN is not a reason to slow down"


# --- Systemic parse-failure guard -----------------------------------------

def test_consecutive_parse_failures_stop_contacting_purdue(db, no_sleep, fast_pacer, monkeypatch, caplog):
    """Banner 8's retirement produced two months of PARSE_FAILED, every one sent."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 3)
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 100)
    seed_tracks(db, 10)

    sniper = make_sniper(default=UNPARSEABLE)
    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sniper.run_queue_segment(max_courses=10)

    assert summary.systemic_failure
    assert summary.attempted == 3, "must stop at the threshold"
    assert runtime_state.systemic_failure
    assert runtime_state.backoff_remaining_seconds() > 0, "and back off before trying again"
    critical = [r for r in caplog.records if r.levelname == "CRITICAL"]
    assert any("SYSTEMIC FAILURE" in r.getMessage() for r in critical)


def test_after_a_systemic_trip_each_probe_is_a_single_request(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 3)
    seed_tracks(db, 10)

    make_sniper(default=UNPARSEABLE).run_queue_segment(max_courses=10)

    probe = make_sniper(default=UNPARSEABLE)
    summary = probe.run_queue_segment(max_courses=10)

    assert summary.waited_for_backoff_seconds > 0, "the pause is waited out first"
    assert summary.systemic_failure
    assert summary.attempted == 1, "one failed probe re-trips immediately"


def test_a_good_read_clears_the_systemic_state(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 3)
    seed_tracks(db, 4)

    make_sniper(default=UNPARSEABLE).run_queue_segment(max_courses=4)
    assert runtime_state.systemic_failure

    summary = make_sniper(default=FULL).run_queue_segment(max_courses=2)
    assert summary.checked == 2
    assert not runtime_state.systemic_failure
    assert runtime_state.consecutive_parse_failures == 0


def test_interleaved_parse_failures_do_not_trip_the_guard(db, no_sleep, fast_pacer, monkeypatch):
    """One odd row now and then is a bug to log, not a reason to stop."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 3)
    seed_tracks(db, 6)

    sniper = make_sniper([UNPARSEABLE, UNPARSEABLE, GONE, UNPARSEABLE, UNPARSEABLE, FULL])
    summary = sniper.run_queue_segment(max_courses=6)

    assert not summary.systemic_failure
    assert summary.attempted == 6


# --- Backoff --------------------------------------------------------------

def test_backoff_escalates_in_seconds_and_is_capped(monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_BACKOFF_MAX_SECONDS", 300.0)

    delays = [runtime_state.trip_backoff() for _ in range(8)]

    # Exponential from a 15 second base, with +/-20% jitter, capped at 300s.
    assert 12.0 <= delays[0] <= 18.0
    assert 24.0 <= delays[1] <= 36.0
    assert 48.0 <= delays[2] <= 72.0
    assert all(d <= 300.0 for d in delays)
    assert delays[-1] > 200.0
    assert runtime_state.backoff_level == 8


def test_backoff_persists_across_snipers_and_clears_after_success(db, no_sleep, fast_pacer, monkeypatch):
    """A fresh SeatSniper per refresh must still be suppressed."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 3)
    seed_tracks(db, 10)

    # Trip the breaker and arm backoff.
    summary_one = make_sniper(default=BLOCKED).run_queue_segment(max_courses=10)
    assert summary_one.breaker_tripped
    assert runtime_state.backoff_level == 1
    assert runtime_state.backoff_remaining_seconds() > 0

    # A brand new instance must wait the backoff out before its first request.
    summary_two = make_sniper(default=FULL).run_queue_segment(max_courses=2)
    assert summary_two.waited_for_backoff_seconds > 0
    assert no_sleep, "the backoff must actually be waited out, not skipped"

    # And the first success clears it.
    assert runtime_state.backoff_level == 0
    assert runtime_state.backoff_remaining_seconds() == 0
    assert runtime_state.last_success_at is not None


def test_waiting_out_a_backoff_keeps_the_heartbeat_fresh(db, no_sleep, fast_pacer, monkeypatch):
    """A long pause must not make a healthy, patient worker look dead."""
    monkeypatch.setattr(settings, "SNIPER_SYSTEMIC_BACKOFF_SECONDS", 900.0)
    seed_tracks(db, 1)
    runtime_state.trip_systemic_backoff()

    make_sniper(default=FULL).run_queue_segment(max_courses=1)

    assert len(no_sleep) >= 15, "slept in chunks, not one 15 minute block"
    assert max(no_sleep) <= sniper_module.BACKOFF_HEARTBEAT_INTERVAL_SECONDS
    assert read_heartbeat(db)["state"] == "backing_off"


# --- Rotation and priority ------------------------------------------------

def test_rotation_visits_every_course_without_starving_the_tail(db, no_sleep, fast_pacer):
    """The queue cursor survives across segments, so no course is starved."""
    seed_tracks(db, 10)

    seen = []
    for _ in range(5):  # five segments of 2 courses each
        sniper = make_sniper(default=FULL)
        sniper.run_queue_segment(max_courses=2)
        seen.extend(sniper.fake.searched_crns)

    assert len(seen) == 10
    assert len(set(seen)) == 10, "every course visited exactly once across the pass"


def test_rotation_wraps_and_starts_the_next_pass(db, no_sleep, fast_pacer):
    """The walk is continuous: reaching the end of the queue starts over."""
    seed_tracks(db, 3)
    sniper = make_sniper(default=FULL)
    summary = sniper.run_queue_segment(max_courses=7)

    crns = sniper.fake.searched_crns
    assert summary.attempted == 7
    assert crns[:3] == crns[3:6], "the second pass repeats the first, in order"
    assert len(set(crns)) == 3


def test_a_segment_is_bounded_by_its_deadline(db, fast_pacer, clock, no_sleep):
    """The refresh deadline is what ends a segment, not a request budget."""
    seed_tracks(db, 50)
    sniper = make_sniper(default=FULL)

    # The pacer's virtual clock is the same one `run_queue_segment` reads.
    sniper.run_queue_segment(deadline=clock.monotonic() + 30.0)

    # At 0.5 req/s and two requests per check, thirty seconds is about 7 checks.
    assert 6 <= len(sniper.fake.searches) <= 9


def test_never_checked_courses_jump_the_queue(db, no_sleep, fast_pacer):
    """A brand-new track gets its first reading before the rotation resumes."""
    seed_tracks(db, 5)
    fresh = seed_tracks(db, 1, checked=False, crn_base=30000)[0]

    sniper = make_sniper(default=FULL)
    sniper.run_queue_segment(max_courses=1)

    assert sniper.fake.searched_crns == [fresh.crn]


def test_tracks_created_mid_segment_are_picked_up_without_a_reload(db, no_sleep, fast_pacer, monkeypatch):
    """The API no longer checks new tracks itself, so the worker must notice them fast."""
    monkeypatch.setattr(settings, "SNIPER_NEW_TRACK_POLL_SECONDS", 1)
    seed_tracks(db, 5)

    created = {}

    def answer(params):
        # After the first check, a user tracks a new course.
        if not created:
            created["course"] = seed_tracks(db, 1, checked=False, crn_base=40000)[0]
        return FULL(params)

    sniper = make_sniper(default=answer)
    sniper.run_queue_segment(max_courses=3)

    assert created["course"].crn in sniper.fake.searched_crns[:2]


# --- Terms ----------------------------------------------------------------

def test_tracks_in_every_open_term_are_walked(db, no_sleep, fast_pacer):
    """Fall tracks keep working while Spring is current, until Fall is View Only."""
    spring = seed_tracks(db, 1, term_code="202720", crn_base=10000)[0]
    fall = seed_tracks(db, 1, term_code="202710", crn_base=20000)[0]
    seed_tracks(db, 1, term_code="202630", crn_base=30000)  # Summer 2026: View Only
    seed_tracks(db, 1, term_code="202713", crn_base=40000)  # Winter 2026: open, but not Fall/Spring

    sniper = make_sniper()
    keys = set(sniper.load_tracked_courses())

    assert keys == {("202720", spring.crn), ("202710", fall.crn)}


def test_view_only_terms_are_not_walked(db, no_sleep, fast_pacer):
    seed_tracks(db, 2, term_code="202620")  # Spring 2026: View Only

    summary = make_sniper().run_queue_segment(max_courses=5)
    assert summary.total_courses == 0


def test_each_open_term_is_searched_in_its_own_term(db, no_sleep, fast_pacer):
    seed_tracks(db, 1, term_code="202720", crn_base=10000)
    seed_tracks(db, 1, term_code="202710", crn_base=20000)

    sniper = make_sniper(default=FULL)
    sniper.run_queue_segment(max_courses=2)

    assert {p["txt_term"] for p in sniper.fake.searches} == {"202720", "202710"}


# --- Notifications --------------------------------------------------------

def test_first_check_of_a_new_track_is_a_baseline_not_a_notification(db, no_sleep, fast_pacer, sent_emails):
    """A new track carries the inventory's stale count; the first read must not alert."""
    course = seed_tracks(db, 1, checked=False)[0]
    track = db.query(models.Track).one()
    track.notify_on_open = True
    db.commit()

    summary = make_sniper(default=OPEN).run_queue_segment(max_courses=1)

    db.refresh(track)
    db.refresh(course)
    assert summary.notifications_sent == 0
    assert sent_emails == []
    assert track.last_seats == 4
    assert track.last_checked is not None
    assert course.seats_remaining == 4


def test_seat_open_fires_on_a_real_transition_after_the_baseline(db, no_sleep, fast_pacer, sent_emails):
    seed_tracks(db, 1, checked=False)
    track = db.query(models.Track).one()
    track.notify_on_open = True
    db.commit()

    make_sniper(default=FULL).run_queue_segment(max_courses=1)   # baseline: 0
    assert sent_emails == []

    summary = make_sniper(default=OPEN).run_queue_segment(max_courses=1)  # 0 -> 4

    assert summary.notifications_sent == 1
    assert any("SEAT OPEN" in subject for _, subject, _ in sent_emails)


def test_a_reading_after_a_long_gap_is_a_baseline(db, no_sleep, fast_pacer, sent_emails):
    """After a long outage, "0 then, 4 now" is not news worth an alert."""
    seed_tracks(db, 1)
    track = db.query(models.Track).one()
    track.notify_on_open = True
    track.last_checked = utcnow() - timedelta(days=60)
    db.commit()

    summary = make_sniper(default=OPEN).run_queue_segment(max_courses=1)

    assert summary.notifications_sent == 0
    assert sent_emails == []


def test_seat_open_notification_still_fires(db, no_sleep, fast_pacer, sent_emails):
    """The cancellation and baseline branches must not disturb the alerts that matter."""
    seed_tracks(db, 1)
    track = db.query(models.Track).one()
    track.notify_on_open = True
    db.commit()

    summary = make_sniper(default=OPEN).run_queue_segment(max_courses=1)

    assert summary.notifications_sent == 1
    assert any("SEAT OPEN" in subject for _, subject, _ in sent_emails)


# --- Cancelled sections ---------------------------------------------------

def test_one_transient_section_gone_does_not_delist(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    course = seed_tracks(db, 1)[0]

    make_sniper([GONE, FULL]).run_queue_segment(max_courses=2)

    db.refresh(course)
    assert course.is_listed is True
    assert course.delisted_at is None
    assert course.section_gone_streak == 0, "a good read resets the streak"


def test_section_is_delisted_only_after_n_consecutive_misses(db, no_sleep, fast_pacer, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    course = seed_tracks(db, 1)[0]

    for expected_streak in (1, 2):
        summary = make_sniper([GONE]).run_queue_segment(max_courses=1)
        db.refresh(course)
        assert course.is_listed is True
        assert course.section_gone_streak == expected_streak
        assert summary.sections_delisted == 0

    summary = make_sniper([GONE]).run_queue_segment(max_courses=1)

    db.refresh(course)
    assert course.is_listed is False
    assert course.delisted_at is not None
    assert summary.sections_delisted == 1


def test_a_lost_session_never_counts_toward_delisting(db, no_sleep, fast_pacer, monkeypatch):
    """pathMode null looks like "zero results" but says nothing about the section."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    course = seed_tracks(db, 1)[0]

    lost = load_json("session_lost.json")
    make_sniper([lost, lost]).run_queue_segment(max_courses=1)

    db.refresh(course)
    assert course.is_listed is True
    assert course.section_gone_streak == 0


def test_delisted_course_leaves_the_main_queue(db, no_sleep, fast_pacer, monkeypatch, sent_emails):
    """Once delisted it must stop consuming the pacer's budget."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    courses = seed_tracks(db, 2)
    courses[0].is_listed = False
    courses[0].delisted_at = utcnow()
    db.commit()

    sniper = make_sniper([GONE])
    summary = sniper.run_queue_segment(max_courses=1)

    assert summary.total_courses == 1
    assert sniper.fake.searched_crns == [courses[1].crn]


def test_a_delisted_course_that_parses_again_is_relisted(db, no_sleep, fast_pacer):
    """Without the recheck tier a delisted section could never come back."""
    course = seed_tracks(db, 1)[0]
    course.is_listed = False
    course.delisted_at = utcnow()
    course.section_gone_streak = 4
    db.commit()

    summary = make_sniper(default=FULL).recheck_delisted_courses()

    db.refresh(course)
    assert summary.sections_relisted == 1
    assert course.is_listed is True
    assert course.delisted_at is None
    assert course.section_gone_streak == 0
    assert course.seats_capacity == 27, "and its seat data is live again"


def test_recheck_tier_leaves_a_still_missing_section_delisted(db, no_sleep, fast_pacer, sent_emails):
    course = seed_tracks(db, 1)[0]
    course.is_listed = False
    course.delisted_at = utcnow()
    db.commit()

    summary = make_sniper([GONE]).recheck_delisted_courses()

    db.refresh(course)
    assert summary.sections_relisted == 0
    assert course.is_listed is False
    assert sent_emails == [], "rechecking must not re-notify"


def test_recheck_tier_is_rate_limited_by_its_interval(monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_DELISTED_RECHECK_SECONDS", 3600)

    assert runtime_state.due_for_delisted_recheck(0.0) is True
    assert runtime_state.due_for_delisted_recheck(1800.0) is False
    assert runtime_state.due_for_delisted_recheck(3600.0) is True


def test_section_cancelled_notification_fires_once_per_user_per_course(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    sent = []
    monkeypatch.setattr(
        "workers.notifier.send_email_notification",
        lambda to, subject, html: (sent.append((to, subject)), (True, None))[1],
    )

    seed_tracks(db, 1, users=2)

    make_sniper([GONE]).run_queue_segment(max_courses=1)

    assert len(sent) == 2, "both trackers hear about it once"
    assert {to for to, _ in sent} == {"student0-10000@purdue.edu", "student1-10000@purdue.edu"}
    assert all("No Longer Offered" in subject for _, subject in sent)

    logs = db.query(models.NotificationLog).filter_by(notification_type="section_cancelled").all()
    assert len(logs) == 2
    assert all(log.status == "sent" for log in logs)

    # Every later recheck must stay silent.
    for _ in range(3):
        make_sniper([GONE]).recheck_delisted_courses()

    assert len(sent) == 2, "no re-notifying on subsequent sweeps"


def test_a_failed_cancellation_email_is_retried(db, no_sleep, fast_pacer, monkeypatch):
    """Only a *sent* log suppresses a retry, so a delivery outage is not silent."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    attempts = []
    outcome = {"ok": False}

    def fake_send(to, subject, html):
        attempts.append(to)
        return (True, None) if outcome["ok"] else (False, "resend down")

    monkeypatch.setattr("workers.notifier.send_email_notification", fake_send)

    course = seed_tracks(db, 1)[0]

    make_sniper([GONE]).run_queue_segment(max_courses=1)
    assert len(attempts) == 1

    outcome["ok"] = True
    track = db.query(models.Track).filter_by(course_id=course.id).one()
    retry = make_sniper([])
    assert retry.notify_section_cancelled(track) is True
    assert len(attempts) == 2

    assert retry.notify_section_cancelled(track) is False
    assert len(attempts) == 2


# --- Observability --------------------------------------------------------

def test_dead_segment_logs_at_critical_with_the_dominant_reason(db, no_sleep, fast_pacer, monkeypatch, caplog):
    """`Courses checked: 0/469` must never again read as a normal cycle."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 100)
    seed_tracks(db, 6)

    sniper = make_sniper(default=BLOCKED)
    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sniper.run_queue_segment(max_courses=6)

    assert summary.checked == 0
    assert summary.dominant_failure is CheckStatus.BLOCKED

    critical = [r for r in caplog.records if r.levelname == "CRITICAL"]
    assert critical, "a dead segment must escalate above INFO"
    assert "SNIPER NOT FUNCTIONING" in critical[0].getMessage()
    assert "blocked" in critical[0].getMessage()


def test_healthy_segment_does_not_log_above_info(db, no_sleep, fast_pacer, caplog):
    seed_tracks(db, 3)

    sniper = make_sniper(default=FULL)
    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sniper.run_queue_segment(max_courses=3)

    assert summary.checked == 3
    assert not [r for r in caplog.records if r.levelno > 20]


def test_empty_track_list_is_not_reported_as_a_failure(db, no_sleep, caplog):
    sniper = make_sniper([])
    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sniper.run_queue_segment(max_courses=5)

    assert summary.total_courses == 0
    assert summary.attempted == 0
    assert not [r for r in caplog.records if r.levelno > 20]


def test_sweep_completion_is_reported_once_per_full_pass(db, no_sleep, fast_pacer, caplog):
    seed_tracks(db, 4)
    sniper = make_sniper(default=FULL)

    with caplog.at_level("INFO", logger="workers.sniper"):
        sniper.run_queue_segment(max_courses=9)

    sweeps = [r for r in caplog.records if "Full sweep complete" in r.getMessage()]
    assert len(sweeps) == 2, "nine checks over four courses is two full sweeps"
    assert runtime_state.last_sweep_seconds is not None


def test_heartbeat_records_the_segment(db, no_sleep, fast_pacer):
    seed_tracks(db, 2)
    sniper = make_sniper([FULL, BLOCKED])
    summary = sniper.run_queue_segment(max_courses=2)
    sniper.write_heartbeat("running", summary)

    beat = read_heartbeat(db)
    assert beat["state"] == "running"
    assert beat["written_at"]
    assert beat["last_success_at"]
    assert beat["segment"]["status_counts"] == {"ok": 1, "blocked": 1}


def test_staleness_percentiles_report_the_user_visible_number(db, no_sleep, fast_pacer):
    courses = seed_tracks(db, 4)
    now = utcnow()
    for course, minutes in zip(courses, (1, 5, 10, 40)):
        course.last_checked = now - timedelta(minutes=minutes)
    db.commit()

    stats = make_sniper([]).staleness_percentiles()

    assert stats["courses"] == 4
    assert stats["never_checked"] == 0
    assert stats["p50_seconds"] == pytest.approx(7.5 * 60, abs=5)
    assert stats["max_seconds"] == pytest.approx(40 * 60, abs=5)


def test_staleness_counts_courses_that_have_never_been_checked(db, no_sleep, fast_pacer):
    """CRN 24805 had never been successfully checked at all."""
    seed_tracks(db, 3, checked=False)

    stats = make_sniper([]).staleness_percentiles()

    assert stats["courses"] == 3
    assert stats["never_checked"] == 3
    assert "p50_seconds" not in stats


def test_section_row_helper_matches_the_real_fixture_shape():
    """Guard the test helper itself against drifting from Banner's shape."""
    real = load_json("keyword_13117.json")["data"][0]
    assert set(section_row("1")) == set(real)
