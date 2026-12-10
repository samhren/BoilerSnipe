"""Tests for the seat sniper's sweeps, pacing, resilience and cancelled-section handling.

Every HTTP call goes to a fake Banner and the pacer runs on a virtual clock,
so nothing here waits or touches the network. Sweep tests use `CatalogBanner`,
which answers listings from an in-memory catalog with Banner's per-cookie
search caching, so a missing reset or a disturbed listing session shows up as
wrong data, as it would against the real host.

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
from app.sweep_plan import BANNER_PAGE_SIZE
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
    CatalogBanner,
    FakeBanner,
    FakeResponse,
    fault_once,
    listing_page,
    load_json,
    search_payload,
    section_row,
)

SPRING = "202720"
FALL = "202710"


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
    """Install a virtual-clock pacer as the process-wide one."""
    runtime_state.pacer = build_pacer(clock=clock.monotonic, sleeper=clock.sleep)
    return runtime_state.pacer


@pytest.fixture
def db(db_session, resolved_terms):
    """A database with the real term list resolved: Spring 2027 current, Fall 2026 open."""
    return db_session


BLOCKED = FakeResponse(429, "")
F5_BLOCK = FakeResponse(200, F5_REJECTION_PAGE)
GONE = load_json("keyword_no_match.json")
UNPARSEABLE = FakeResponse(200, NON_JSON_PAGE)


def make_sniper(fake):
    """A SeatSniper whose Banner clients talk to `fake`, paced as in production."""
    banner = BannerClient(
        base_url="https://example.test/StudentRegistrationSsb",
        http_factory=fake,
        throttle=sniper_module._pace,
    )
    sniper = SeatSniper(banner=banner)
    sniper.fake = fake
    return sniper


def sweep(fake, **kwargs):
    with make_sniper(fake) as sniper:
        return sniper.run_sweep(**kwargs)


def row(crn, code="CS 18000", term=SPRING, capacity=30, enrolled=30, **kwargs):
    subject, number = code.split()
    return section_row(
        crn, capacity=capacity, enrolled=enrolled, subject=subject,
        course_number=number, term=term, **kwargs,
    )


def user(session, n=0):
    email = f"student{n}@purdue.edu"
    account = session.query(models.User).filter_by(email=email).first()
    if account is None:
        account = models.User(email=email, hashed_password="x")
        session.add(account)
        session.flush()
    return account


def track(session, crn, code="CS 18000", term=SPRING, users=(0,), checked=True,
          last_seats=0, notify_on_open=False, is_listed=True, seats_remaining=None):
    """Create a course and track it for each user. Returns the Course.

    By default the course and its tracks look like they were read a minute
    ago with `last_seats` seats, so the next reading is a transition, not a
    baseline.
    """
    recent = utcnow() - timedelta(minutes=1)
    course = models.Course(
        crn=crn, course_code=code, title=f"Course {crn}", term_code=term,
        is_listed=is_listed, seats_capacity=30, seats_enrolled=30 - last_seats,
        seats_remaining=last_seats if seats_remaining is None else seats_remaining,
        last_checked=recent if checked else None,
    )
    session.add(course)
    session.flush()
    for n in users:
        session.add(models.Track(
            user_id=user(session, n).id, course_id=course.id, is_active=True,
            notify_on_open=notify_on_open, notify_on_close=False,
            last_seats=last_seats, last_checked=recent if checked else None,
        ))
    session.commit()
    return course


def inventory(session, code, count, term=SPRING, crn_base=50000):
    """Untracked listed sections, so the planner sees realistic subject sizes."""
    for i in range(count):
        session.add(models.Course(
            crn=str(crn_base + i), course_code=code, title="Inventory", term_code=term,
        ))
    session.commit()


def big_catalog(subject="CS", count=1100, term=SPRING, crn_base=60000):
    """A subject spanning several 500-row pages."""
    return [row(str(crn_base + i), f"{subject} {10000 + i % 50}", term=term) for i in range(count)]


# --- Outcome classification of a single-CRN check -------------------------

def test_block_on_200_is_classified_blocked(db, fast_pacer):
    """The F5 rejection page arrives as HTTP 200, like the 2026-08-25 block page."""
    result = make_sniper(FakeBanner(search=[F5_BLOCK])).check_seat_availability("12946", SPRING)

    assert result.status is CheckStatus.BLOCKED
    assert result.data is None
    assert result.is_rate_limit_signal


def test_real_section_parses_into_seat_data(db, fast_pacer):
    result = make_sniper(FakeBanner(search=[load_json("keyword_13117.json")])).check_seat_availability("13117", SPRING)

    assert result.status is CheckStatus.OK
    assert result.data["seats_capacity"] == 24
    assert result.data["seats_enrolled"] == 24
    assert result.data["seats_remaining"] == 0
    assert result.data["last_checked"] is not None


def test_unparseable_response_is_parse_failed_not_blocked(db, fast_pacer):
    result = make_sniper(FakeBanner(search=[UNPARSEABLE])).check_seat_availability("12946", SPRING)

    assert result.status is CheckStatus.PARSE_FAILED
    assert not result.is_rate_limit_signal


def test_missing_section_is_section_gone_not_parse_failed(db, fast_pacer):
    result = make_sniper(FakeBanner(search=[GONE])).check_seat_availability("24805", SPRING)

    assert result.status is CheckStatus.SECTION_GONE
    assert not result.is_rate_limit_signal
    assert result.data is None


# --- The adaptive pacer ---------------------------------------------------

def make_pacer(clock, **overrides):
    kwargs = dict(
        start_rate=0.5, min_rate=0.2, max_rate=0.9, recovery_seconds=15.0,
        decrease_factor=0.7, increase_step=0.02, increase_after=25,
        clock=clock.monotonic, sleeper=clock.sleep,
    )
    kwargs.update(overrides)
    return AdaptivePacer(**kwargs)


def test_pacer_starts_empty_and_does_not_burst(clock):
    """A process restart must never fire a burst into an active limit."""
    pacer = make_pacer(clock)

    # Even the very first acquire waits a full interval.
    waited = pacer.acquire()
    assert waited == pytest.approx(1 / 0.5, rel=1e-6)

    for _ in range(9):
        pacer.acquire()

    # Ten requests at 0.5 req/s is ten intervals, not an instant burst.
    assert clock.elapsed == pytest.approx(10 / 0.5, rel=1e-6)


def test_pacer_does_not_bank_idle_time_into_a_burst(clock):
    """Capacity is one token: idling for an hour still buys one free request."""
    pacer = make_pacer(clock, min_rate=0.3, recovery_seconds=0.0)
    pacer.acquire()
    clock.now += 3600  # a long idle stretch

    assert pacer.acquire() == 0.0, "the single banked token is free"
    assert pacer.acquire() == pytest.approx(2.0), "the second one is not"


def test_pacer_decreases_multiplicatively_on_a_block(clock):
    pacer = make_pacer(clock, start_rate=0.75, min_rate=0.3, recovery_seconds=12.0)

    old, new = pacer.record_block()
    assert old == pytest.approx(0.75)
    assert new == pytest.approx(0.525)
    assert pacer.rate == pytest.approx(0.525)

    # And it idles for the recovery window before the next request.
    pacer.acquire()
    assert clock.elapsed >= 12.0


def test_pacer_increases_additively_after_a_clean_streak(clock):
    pacer = make_pacer(clock, start_rate=0.75, min_rate=0.3, recovery_seconds=12.0)

    for _ in range(24):
        assert pacer.record_success() is None, "must not creep up early"
    assert pacer.rate == pytest.approx(0.75)

    raised = pacer.record_success()
    assert raised == (pytest.approx(0.75), pytest.approx(0.77))
    assert pacer.consecutive_successes == 0, "the streak restarts after a raise"


def test_pacer_block_resets_the_success_streak(clock):
    pacer = make_pacer(clock, start_rate=0.75, min_rate=0.3, recovery_seconds=1.0, increase_after=5)
    for _ in range(4):
        pacer.record_success()
    pacer.record_block()

    assert pacer.consecutive_successes == 0
    for _ in range(4):
        assert pacer.record_success() is None


def test_pacer_rate_is_clamped_to_the_configured_band(clock):
    pacer = make_pacer(
        clock, start_rate=0.75, min_rate=0.30, max_rate=0.90, recovery_seconds=0.0,
        decrease_factor=0.5, increase_step=0.5, increase_after=1,
    )

    for _ in range(20):
        pacer.record_block()
    assert pacer.rate == pytest.approx(0.30), "never below the floor"

    for _ in range(20):
        pacer.record_success()
    assert pacer.rate == pytest.approx(0.90), "never above the ceiling"


def test_pacer_start_rate_outside_the_band_is_clamped(clock):
    assert make_pacer(clock, start_rate=5.0, min_rate=0.3).rate == pytest.approx(0.9)


def test_default_start_rate_is_conservative():
    """The new host's limiter is unmeasured, so start well under 1 req/s."""
    assert settings.SNIPER_PACER_START_RATE <= 0.5


def test_background_requests_yield_right_after_a_sniper_request(clock):
    """The inventory must not slip in between a sweep's pages."""
    pacer = make_pacer(clock)
    pacer.acquire()
    started = clock.now

    pacer.acquire(background=True)

    waited = clock.now - started
    assert waited >= sniper_module.BACKGROUND_YIELD_SECONDS
    assert waited <= sniper_module.BACKGROUND_MAX_WAIT_SECONDS


def test_background_requests_are_not_starved_by_back_to_back_sweeps(clock):
    """A sniper request every few seconds still lets the inventory through."""
    pacer = make_pacer(clock)
    pacer.acquire()

    def busy_sniper_sleep(seconds):
        clock.sleep(seconds)
        pacer._last_foreground_at = clock.now  # a sweep request just went out

    pacer.sleeper = busy_sniper_sleep
    started = clock.now
    pacer.acquire(background=True)

    assert clock.now - started == pytest.approx(sniper_module.BACKGROUND_MAX_WAIT_SECONDS, abs=2.5)


def test_background_requests_run_at_full_rate_while_the_sniper_idles(clock):
    pacer = make_pacer(clock)
    for _ in range(5):
        pacer.acquire(background=True)

    assert clock.elapsed == pytest.approx(5 / 0.5, rel=1e-6)


def test_inventory_uses_the_background_lane(db_session):
    from workers.inventory_scraper import InventoryScraper

    with InventoryScraper() as scraper:
        assert scraper.banner.throttle is sniper_module._pace_background


# --- Sweeps ---------------------------------------------------------------

def test_one_sweep_refreshes_every_tracked_course_with_one_listing_per_term(db, fast_pacer):
    fake = CatalogBanner([
        row("10001", "CS 18000", enrolled=28),
        row("10002", "CS 25100", enrolled=30),
        row("10003", "MA 26100", enrolled=10),
        row("10004", "PHYS 17200", enrolled=29),
        row("20001", "ECE 20001", term=FALL, enrolled=25),
        row("20002", "MA 16500", term=FALL, enrolled=30),
        row("99999", "CS 99000"),  # untracked, but in a listed subject
    ])
    for crn, code in (("10001", "CS 18000"), ("10002", "CS 25100"), ("10003", "MA 26100"),
                      ("10004", "PHYS 17200")):
        track(db, crn, code)
    track(db, "20001", "ECE 20001", term=FALL)
    track(db, "20002", "MA 16500", term=FALL)

    summary = sweep(fake)

    assert summary.checked == 6
    assert summary.total_courses == 6
    listings = fake.listing_searches
    assert sorted((p["txt_term"], p["txt_subject"]) for p in listings) == [
        (FALL, "ECE,MA"), (SPRING, "CS,MA,PHYS"),
    ]
    assert fake.searched_crns == [], "no per-CRN lookups for courses already read"
    # One session per term and one search each; no reset is needed before a
    # session's first search.
    assert summary.requests == 4
    assert summary.groups == summary.complete_groups == 2

    seats = {c.crn: c.seats_remaining for c in db.query(models.Course).all()}
    assert seats["10001"] == 2
    assert seats["10003"] == 20
    assert seats["20001"] == 5


def test_a_listing_pages_across_several_pages(db, fast_pacer):
    fake = CatalogBanner(big_catalog(count=1100))
    track(db, "60000", "CS 10000")  # page 1
    track(db, "60600", "CS 10000")  # page 2
    last = track(db, "61099", "CS 10049")  # page 3
    fake.set_enrolled("61099", 12)

    summary = sweep(fake)

    offsets = [int(p["pageOffset"]) for p in fake.listing_searches]
    assert offsets == [0, BANNER_PAGE_SIZE, 2 * BANNER_PAGE_SIZE]
    assert all(int(p["pageMaxSize"]) == BANNER_PAGE_SIZE for p in fake.listing_searches)
    assert "/ssb/classSearch/resetDataForm" not in fake.paths(), "paging must not reset the search"
    assert summary.pages == 3 and summary.complete_groups == 1
    assert summary.checked == 3
    db.refresh(last)
    assert last.seats_remaining == 18


def test_listings_reset_between_groups_and_never_repeat_the_subject_param(db, fast_pacer, monkeypatch):
    """Two listings in one term share a session, so the second needs a reset."""
    inventory(db, "ECE 30000", 2000)
    fake = CatalogBanner([row("10001", "CS 18000"), row("10002", "ECE 20001")])
    track(db, "10001", "CS 18000")
    track(db, "10002", "ECE 20001")

    summary = sweep(fake)

    listings = fake.listing_searches
    assert [(p["txt_subject"], p.get("txt_courseNumber")) for p in listings] == [
        ("CS", None), ("ECE", "20001"),
    ]
    assert fake.paths().count("/ssb/classSearch/resetDataForm") == 1
    assert all(isinstance(p["txt_subject"], str) for p in listings)
    assert summary.checked == 2


def test_the_sweep_uses_the_planned_grouping(db, fast_pacer):
    """A huge subject with one tracked course is fetched by course number."""
    inventory(db, "ECE 30000", 1088)
    inventory(db, "CS 25000", 300, crn_base=70000)
    inventory(db, "MA 16100", 200, crn_base=80000)
    fake = CatalogBanner([row("10001", "ECE 20001"), row("10002", "CS 18000"), row("10003", "MA 26100")])
    for crn, code in (("10001", "ECE 20001"), ("10002", "CS 18000"), ("10003", "MA 26100")):
        track(db, crn, code)

    summary = sweep(fake)

    assert summary.planned_groups == 2
    assert {(p["txt_subject"], p.get("txt_courseNumber")) for p in fake.listing_searches} == {
        ("CS,MA", None), ("ECE", "20001"),
    }
    assert summary.checked == 3


def test_cross_listed_section_writes_the_pool_limit(db, fast_pacer):
    """CRN 29046: the cross-list pool (38) is tighter than its own seats (85)."""
    real = next(r for r in load_json("subject_ece_page0.json")["data"] if r["courseReferenceNumber"] == "29046")
    course = track(db, "29046", "ECE 30834")

    sweep(CatalogBanner([real]))

    db.refresh(course)
    assert course.seats_capacity == 120
    assert course.seats_enrolled == 35
    assert course.seats_remaining == 38


def test_every_http_request_goes_through_the_pacer(db, fast_pacer, clock):
    """Session starts and resets cost requests too, so the pacer must see them."""
    inventory(db, "ECE 30000", 2000)
    fake = CatalogBanner([row("10001", "CS 18000"), row("10002", "ECE 20001"), row("20001", "MA 26100", term=FALL)])
    track(db, "10001", "CS 18000")
    track(db, "10002", "ECE 20001")
    track(db, "20001", "MA 26100", term=FALL)

    summary = sweep(fake)

    # Spring: init, CS listing, reset, ECE 20001 listing. Fall: init, MA listing.
    assert summary.requests == len(fake.calls) == 6
    assert clock.elapsed == pytest.approx(len(fake.calls) / settings.SNIPER_PACER_START_RATE, rel=1e-6)


def test_the_sweep_logs_one_line_with_requests_duration_and_courses(db, fast_pacer, caplog):
    fake = CatalogBanner([row("10001"), row("10002", "MA 26100")])
    track(db, "10001")
    track(db, "10002", "MA 26100")

    with caplog.at_level("INFO", logger="workers.sniper"):
        sweep(fake)

    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith("Sweep complete")]
    assert len(lines) == 1
    assert "refreshed 2/2 tracked course(s) with 2 request(s)" in lines[0]
    assert "1 listing(s) (1 complete, 1 page(s))" in lines[0]


# --- Section-gone semantics -----------------------------------------------

def test_complete_listing_missing_a_crn_counts_toward_the_streak(db, fast_pacer, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    fake = CatalogBanner([row("10001")])
    track(db, "10001")
    gone = track(db, "10002")

    for expected in (1, 2):
        summary = sweep(fake)
        db.refresh(gone)
        assert gone.section_gone_streak == expected
        assert gone.is_listed is True
        assert summary.sections_delisted == 0
    assert fake.searched_crns == [], "no CRN lookups before the delisting miss"

    summary = sweep(fake)

    db.refresh(gone)
    assert fake.searched_crns == ["10002"], "the delisting miss is confirmed by CRN"
    assert gone.is_listed is False
    assert gone.delisted_at is not None
    assert summary.sections_delisted == 1
    assert [subject for _, subject, _ in sent_emails] == ["🚫 Section No Longer Offered: CS 18000"]


def test_a_crn_that_moved_to_another_course_is_refiled_not_cancelled(db, fast_pacer, monkeypatch, sent_emails):
    """The confirming lookup finds it under its new code, so nobody is told it is gone."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner([row("10001", "MA 26100"), row("10002", "STAT 35000", enrolled=20)])
    track(db, "10001", "MA 26100")
    moved = track(db, "10002", "MA 35000")

    summary = sweep(fake)

    db.refresh(moved)
    assert moved.is_listed is True
    assert moved.course_code == "STAT 35000"
    assert moved.section_gone_streak == 0
    assert moved.seats_remaining == 10
    assert sent_emails == []
    assert summary.sections_delisted == 0

    fake.reset_calls()
    sweep(fake)
    assert sorted(p["txt_subject"] for p in fake.listing_searches) == ["MA,STAT"]


def test_a_failed_page_means_a_partial_listing_and_counts_nothing(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(big_catalog(count=1100))
    early = track(db, "60001", "CS 10001")
    gone = track(db, "69999", "CS 10002")
    fake.set_enrolled("60001", 1)
    fake.faults.append(fault_once(listing_page(BANNER_PAGE_SIZE), BLOCKED))

    summary = sweep(fake)

    db.refresh(gone)
    db.refresh(early)
    assert gone.section_gone_streak == 0 and gone.is_listed is True
    assert early.seats_remaining == 29, "pages read before the failure still count"
    assert summary.complete_groups == 0
    assert summary.status_counts[CheckStatus.BLOCKED] == 1


def test_a_total_count_mismatch_means_a_partial_listing(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    catalog = big_catalog(count=1100)
    fake = CatalogBanner(catalog)
    gone = track(db, "69999", "CS 10002")
    # The second page reports one more section than the first: something was
    # added mid-listing, so offsets shifted and a row may have been skipped.
    fake.faults.append(fault_once(
        listing_page(BANNER_PAGE_SIZE),
        search_payload(catalog[BANNER_PAGE_SIZE:2 * BANNER_PAGE_SIZE], total=1101),
    ))

    summary = sweep(fake)

    db.refresh(gone)
    assert gone.section_gone_streak == 0
    assert summary.complete_groups == 0


def test_a_short_listing_counts_nothing(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(big_catalog(count=1100))
    gone = track(db, "69999", "CS 10002")
    fake.faults.append(fault_once(listing_page(2 * BANNER_PAGE_SIZE), search_payload([], total=1100)))

    summary = sweep(fake)

    db.refresh(gone)
    assert gone.section_gone_streak == 0
    assert summary.complete_groups == 0


def test_a_lost_session_mid_listing_reinitialises_and_never_counts_gone(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(big_catalog(count=1100))
    late = track(db, "61050", "CS 10000")
    gone = track(db, "69999", "CS 10002")
    fake.set_enrolled("61050", 3)
    expired = []

    def expire_before_second_page(params):
        if not expired and listing_page(BANNER_PAGE_SIZE)(params):
            expired.append(True)
            fake.expire_sessions()
        return None

    fake.faults.append(expire_before_second_page)

    summary = sweep(fake)

    db.refresh(gone)
    db.refresh(late)
    assert fake.paths().count("/ssb/term/search") == 2, "re-initialised once"
    assert late.seats_remaining == 27, "the rest of the listing is still read"
    assert gone.section_gone_streak == 0 and gone.is_listed is True
    assert summary.complete_groups == 0


def test_an_empty_complete_listing_counts_its_tracked_sections_missing(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    gone = track(db, "10002", "NUCL 49700")

    summary = sweep(CatalogBanner([]))

    db.refresh(gone)
    assert summary.complete_groups == 1
    assert gone.section_gone_streak == 1


def test_one_bad_row_does_not_cost_the_page(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    bad = row("10002")
    bad["seatsAvailable"] = "lots"
    fake = CatalogBanner([row("10001", enrolled=20), bad])
    good = track(db, "10001")
    odd = track(db, "10002")

    summary = sweep(fake)

    db.refresh(good)
    db.refresh(odd)
    assert good.seats_remaining == 10
    assert odd.is_listed is True and odd.section_gone_streak == 0, "present, just unreadable"
    assert summary.complete_groups == 1
    assert not runtime_state.systemic_failure


def test_a_page_where_no_row_parses_is_a_parse_failure(db, fast_pacer):
    bad = row("10001")
    del bad["maximumEnrollment"]
    track(db, "10001")

    summary = sweep(CatalogBanner([bad]))

    assert summary.status_counts == {CheckStatus.PARSE_FAILED: 1}
    assert summary.complete_groups == 0
    assert runtime_state.consecutive_parse_failures == 1


def test_delisted_course_leaves_the_main_sweep(db, fast_pacer):
    """Once delisted it must stop consuming the pacer's budget."""
    track(db, "10001", "CS 18000", is_listed=False)
    track(db, "10002", "MA 26100")
    fake = CatalogBanner([row("10002", "MA 26100")])

    summary = sweep(fake)

    assert summary.total_courses == 1
    assert [p["txt_subject"] for p in fake.listing_searches] == ["MA"]


def test_a_delisted_course_that_is_listed_again_is_relisted(db, fast_pacer):
    """Without the recheck tier a delisted section could never come back."""
    course = track(db, "10001", is_listed=False)
    course.delisted_at = utcnow()
    course.section_gone_streak = 3
    db.commit()

    with make_sniper(CatalogBanner([row("10001", capacity=27, enrolled=27)])) as sniper:
        summary = sniper.recheck_delisted_courses()

    db.refresh(course)
    assert summary.sections_relisted == 1
    assert course.is_listed is True
    assert course.delisted_at is None
    assert course.section_gone_streak == 0
    assert course.seats_capacity == 27, "and its seat data is live again"


def test_recheck_tier_leaves_a_still_missing_section_delisted_and_silent(db, fast_pacer, sent_emails):
    course = track(db, "10001", is_listed=False)
    course.delisted_at = utcnow()
    db.commit()

    for _ in range(3):
        with make_sniper(CatalogBanner([row("10009")])) as sniper:
            summary = sniper.recheck_delisted_courses()

    db.refresh(course)
    assert summary.sections_relisted == 0
    assert summary.complete_groups == 1
    assert course.is_listed is False
    assert sent_emails == [], "rechecking must not re-notify"


def test_recheck_tier_is_rate_limited_by_its_interval(monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_DELISTED_RECHECK_SECONDS", 3600)

    assert runtime_state.due_for_delisted_recheck(0.0) is True
    assert runtime_state.due_for_delisted_recheck(1800.0) is False
    assert runtime_state.due_for_delisted_recheck(3600.0) is True


def test_one_transient_section_gone_lookup_does_not_delist(db, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    course = track(db, "10001", checked=False)

    with make_sniper(FakeBanner(search=[GONE])) as sniper:
        sniper.run_fast_lane(sniper_module.SweepSummary())
    db.refresh(course)
    assert course.section_gone_streak == 1 and course.is_listed is True

    sweep(CatalogBanner([row("10001")]))

    db.refresh(course)
    assert course.section_gone_streak == 0, "a good read resets the streak"


def test_section_cancelled_notification_fires_once_per_user_per_course(db, fast_pacer, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    track(db, "10002", users=(0, 1))
    track(db, "10001")
    fake = CatalogBanner([row("10001")])

    sweep(fake)

    assert sorted(to for to, _, _ in sent_emails) == ["student0@purdue.edu", "student1@purdue.edu"]
    assert all("No Longer Offered" in subject for _, subject, _ in sent_emails)
    logs = db.query(models.NotificationLog).filter_by(notification_type="section_cancelled").all()
    assert len(logs) == 2 and all(log.status == "sent" for log in logs)

    # Every later recheck must stay silent.
    for _ in range(3):
        with make_sniper(fake) as sniper:
            sniper.recheck_delisted_courses()
    assert len(sent_emails) == 2, "no re-notifying on subsequent sweeps"


def test_a_failed_cancellation_email_is_retried(db, fast_pacer, monkeypatch):
    """Only a *sent* log suppresses a retry, so a delivery outage is not silent."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    attempts = []
    outcome = {"ok": False}

    def fake_send(to, subject, html):
        attempts.append(to)
        return (True, None) if outcome["ok"] else (False, "resend down")

    monkeypatch.setattr("workers.notifier.send_email_notification", fake_send)
    course = track(db, "10002")
    track(db, "10001")

    sweep(CatalogBanner([row("10001")]))
    assert len(attempts) == 1

    outcome["ok"] = True
    tracked = db.query(models.Track).filter_by(course_id=course.id).one()
    retry = make_sniper(FakeBanner())
    assert retry.notify_section_cancelled(tracked) is True
    assert len(attempts) == 2
    assert retry.notify_section_cancelled(tracked) is False
    assert len(attempts) == 2


# --- Notifications --------------------------------------------------------

def test_first_reading_of_a_new_track_is_a_baseline_not_a_notification(db, fast_pacer, sent_emails):
    """A new track carries the inventory's stale count; the first read must not alert."""
    course = track(db, "10001", checked=False, notify_on_open=True)
    tracked = db.query(models.Track).one()

    summary = sweep(CatalogBanner([row("10001", enrolled=26)]))

    db.refresh(tracked)
    db.refresh(course)
    assert summary.notifications_sent == 0
    assert sent_emails == []
    assert tracked.last_seats == 4
    assert tracked.last_checked is not None
    assert course.seats_remaining == 4


def test_a_reading_after_a_long_gap_is_a_baseline(db, fast_pacer, sent_emails):
    """After a long outage, "0 then, 4 now" is not news worth an alert."""
    track(db, "10001", notify_on_open=True)
    tracked = db.query(models.Track).one()
    tracked.last_checked = utcnow() - timedelta(days=2)
    db.commit()

    summary = sweep(CatalogBanner([row("10001", enrolled=26)]))

    assert summary.notifications_sent == 0
    assert sent_emails == []


def test_a_seat_opening_notifies_each_track_exactly_once(db, fast_pacer, sent_emails):
    track(db, "10001", users=(0, 1), notify_on_open=True)
    fake = CatalogBanner([row("10001", enrolled=30)])

    assert sweep(fake).notifications_sent == 0, "still full"

    fake.set_enrolled("10001", 27)
    summary = sweep(fake)

    assert summary.notifications_sent == 2
    assert sorted(to for to, _, _ in sent_emails) == ["student0@purdue.edu", "student1@purdue.edu"]
    assert all("SEAT OPEN" in subject for _, subject, _ in sent_emails)
    logs = db.query(models.NotificationLog).filter_by(notification_type="seat_open").all()
    assert len(logs) == 2

    assert sweep(fake).notifications_sent == 0, "still open is not news"
    assert len(sent_emails) == 2


def test_a_seat_reading_through_the_fast_lane_and_a_listing_notifies_once(db, fast_pacer, sent_emails):
    """Reading a course twice in one sweep must not double-notify."""
    course = track(db, "10001", notify_on_open=True)
    course.last_checked = None
    db.commit()
    fake = CatalogBanner([row("10001", enrolled=27)])

    summary = sweep(fake)

    assert fake.searched_crns == ["10001"], "read by CRN first, then again in the listing"
    assert summary.notifications_sent == 1
    assert len(sent_emails) == 1


# --- New tracks -----------------------------------------------------------

def test_never_read_courses_are_read_by_crn_before_the_listings(db, fast_pacer):
    track(db, "10001")
    track(db, "10002", "MA 26100", checked=False)
    fake = CatalogBanner([row("10001"), row("10002", "MA 26100", enrolled=10)])

    summary = sweep(fake)

    assert fake.searches[0].get("txt_keywordlike") == "10002"
    assert summary.single_checks == 1
    assert summary.checked == 2


def test_the_fast_lane_is_capped_so_a_burst_of_new_tracks_waits_for_its_listing(db, fast_pacer):
    for i in range(sniper_module.FAST_LANE_MAX_PER_POLL + 4):
        track(db, str(10000 + i), checked=False)
    fake = CatalogBanner([row(str(10000 + i)) for i in range(sniper_module.FAST_LANE_MAX_PER_POLL + 4)])

    summary = sweep(fake)

    assert len(fake.searched_crns) == sniper_module.FAST_LANE_MAX_PER_POLL
    assert summary.checked == sniper_module.FAST_LANE_MAX_PER_POLL + 4


def test_a_track_created_mid_listing_is_read_within_seconds(db, fast_pacer, clock, monkeypatch):
    """The API never calls Purdue, so the worker must notice new tracks fast,
    even halfway through a long listing - without disturbing that listing."""
    monkeypatch.setattr(settings, "SNIPER_NEW_TRACK_POLL_SECONDS", 1)
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    catalog = big_catalog(count=1100) + [row("20001", "MA 26100", enrolled=5)]
    fake = CatalogBanner(catalog)
    track(db, "60001", "CS 10001")
    gone = track(db, "69999", "CS 10002")
    created = {}

    def user_tracks_a_course(params):
        if not created and listing_page(BANNER_PAGE_SIZE)(params):
            created["course"] = track(db, "20001", "MA 26100", checked=False, users=(3,))
            created["at"] = clock.now
        return None

    fake.faults.append(user_tracks_a_course)

    summary = sweep(fake)

    course = created["course"]
    db.refresh(course)
    db.refresh(gone)
    assert course.seats_remaining == 25
    order = [p.get("txt_keywordlike") or int(p["pageOffset"]) for p in fake.searches]
    assert order == [0, BANNER_PAGE_SIZE, "20001", 2 * BANNER_PAGE_SIZE]
    assert gone.section_gone_streak == 1, "the listing it interrupted is still complete"
    assert summary.complete_groups == 1


def test_idle_time_between_sweeps_runs_the_fast_lane(db, fast_pacer, clock, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MIN_SWEEP_SECONDS", 60)
    monkeypatch.setattr(settings, "SNIPER_NEW_TRACK_POLL_SECONDS", 20)
    fake = CatalogBanner([row("10001"), row("10002", enrolled=1)])
    track(db, "10001")

    with make_sniper(fake) as sniper:
        summary = sniper.run_sweep()
        new = track(db, "10002", checked=False)
        idle = sniper.wait_for_next_sweep(summary.started_at)

    db.refresh(new)
    assert new.seats_remaining == 29
    assert idle.checked == 1
    assert clock.now - summary.started_at == pytest.approx(60, abs=5)


def test_tracks_in_every_open_term_are_swept(db, fast_pacer):
    """Fall tracks keep working while Spring is current, until Fall is View Only."""
    spring = track(db, "10000", term=SPRING)
    fall = track(db, "20000", term=FALL)
    track(db, "30000", term="202630")  # Summer 2026: View Only
    track(db, "40000", term="202713")  # Winter 2026: open, but not Fall/Spring

    keys = set(make_sniper(CatalogBanner()).load_tracked_courses())

    assert keys == {(SPRING, spring.crn), (FALL, fall.crn)}


def test_view_only_terms_are_not_swept(db, fast_pacer):
    track(db, "10000", term="202620")  # Spring 2026: View Only

    fake = CatalogBanner()
    summary = sweep(fake)
    assert summary.total_courses == 0
    assert fake.calls == []


# --- Breaker, systemic guard and backoff ----------------------------------

def test_breaker_trips_on_consecutive_blocked_listings(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 2)
    track(db, "10001", term=SPRING)
    track(db, "20001", term=FALL)

    summary = sweep(FakeBanner(default_search=BLOCKED))

    assert summary.breaker_tripped
    assert summary.attempted == 2
    assert runtime_state.backoff_level == 1
    assert runtime_state.backoff_remaining_seconds() > 0
    assert runtime_state.pacer.rate < settings.SNIPER_PACER_START_RATE


def test_the_breaker_count_carries_across_sweeps(db, no_sleep, fast_pacer, monkeypatch):
    """A sweep is only a few calls, so a per-sweep count would never trip."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 3)
    track(db, "10001")

    tripped = [sweep(FakeBanner(default_search=BLOCKED)).breaker_tripped for _ in range(3)]

    assert tripped == [False, False, True]


def test_a_success_resets_the_breaker_count(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 2)
    track(db, "10001")

    sweep(FakeBanner(default_search=BLOCKED))
    sweep(CatalogBanner([row("10001")]))
    summary = sweep(FakeBanner(default_search=BLOCKED))

    assert not summary.breaker_tripped


def test_cancelled_sections_alone_do_not_trip_anything(db, fast_pacer, monkeypatch):
    """A run of cancelled sections is not a throttle and must not read as one."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 1)
    for i in range(5):
        track(db, str(10000 + i), checked=False)

    summary = sweep(FakeBanner(default_search=GONE))

    assert not summary.breaker_tripped
    assert not summary.systemic_failure
    assert runtime_state.pacer.rate == pytest.approx(settings.SNIPER_PACER_START_RATE), \
        "a dead CRN is not a reason to slow down"


def test_consecutive_parse_failures_stop_contacting_purdue(db, no_sleep, fast_pacer, monkeypatch, caplog):
    """Banner 8's retirement produced two months of PARSE_FAILED, every one sent."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 3)
    track(db, "10001", term=SPRING)
    track(db, "20001", term=FALL)

    with caplog.at_level("INFO", logger="workers.sniper"):
        first = sweep(FakeBanner(default_search=UNPARSEABLE))
        second = sweep(FakeBanner(default_search=UNPARSEABLE))

    assert not first.systemic_failure
    assert second.systemic_failure
    assert second.attempted == 1, "must stop at the threshold"
    assert runtime_state.systemic_failure
    assert runtime_state.backoff_remaining_seconds() > 0, "and back off before trying again"
    critical = [r for r in caplog.records if r.levelname == "CRITICAL"]
    assert any("SYSTEMIC FAILURE" in r.getMessage() for r in critical)


def test_after_a_systemic_trip_each_probe_is_a_single_call(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 2)
    track(db, "10001", term=SPRING)
    track(db, "20001", term=FALL)
    sweep(FakeBanner(default_search=UNPARSEABLE))
    assert runtime_state.systemic_failure

    probe = sweep(FakeBanner(default_search=UNPARSEABLE))

    assert probe.waited_for_backoff_seconds > 0, "the pause is waited out first"
    assert probe.systemic_failure
    assert probe.attempted == 1, "one failed probe re-trips immediately"


def test_a_good_read_clears_the_systemic_state(db, no_sleep, fast_pacer, monkeypatch):
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 1)
    track(db, "10001")
    sweep(FakeBanner(default_search=UNPARSEABLE))
    assert runtime_state.systemic_failure

    summary = sweep(CatalogBanner([row("10001")]))

    assert summary.checked == 1
    assert not runtime_state.systemic_failure
    assert runtime_state.consecutive_parse_failures == 0


def test_backoff_persists_across_snipers_and_clears_after_success(db, no_sleep, fast_pacer, monkeypatch):
    """A fresh SeatSniper per sweep must still be suppressed."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 1)
    track(db, "10001")

    assert sweep(FakeBanner(default_search=BLOCKED)).breaker_tripped
    assert runtime_state.backoff_level == 1

    summary = sweep(CatalogBanner([row("10001")]))

    assert summary.waited_for_backoff_seconds > 0
    assert no_sleep, "the backoff must actually be waited out, not skipped"
    assert runtime_state.backoff_level == 0
    assert runtime_state.backoff_remaining_seconds() == 0
    assert runtime_state.last_success_at is not None


def test_waiting_out_a_backoff_keeps_the_heartbeat_fresh(db, no_sleep, fast_pacer, monkeypatch):
    """A long pause must not make a healthy, patient worker look dead."""
    monkeypatch.setattr(settings, "SNIPER_SYSTEMIC_BACKOFF_SECONDS", 900.0)
    track(db, "10001")
    runtime_state.trip_systemic_backoff()

    sweep(CatalogBanner([row("10001")]))

    assert len(no_sleep) >= 15, "slept in chunks, not one 15 minute block"
    assert max(no_sleep) <= sniper_module.BACKOFF_HEARTBEAT_INTERVAL_SECONDS
    assert read_heartbeat(db)["state"] == "backing_off"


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


def test_pacer_state_survives_across_sniper_constructions(db, no_sleep, fast_pacer):
    """Per-instance pacer state would reset every sweep and buy nothing."""
    track(db, "10001")
    sweep(FakeBanner(search=[BLOCKED]))
    cut_rate = runtime_state.pacer.rate
    assert cut_rate == pytest.approx(settings.SNIPER_PACER_START_RATE * 0.70)

    sweep(CatalogBanner([row("10001")]))

    assert runtime_state.pacer.rate == pytest.approx(cut_rate)


# --- Observability --------------------------------------------------------

def test_dead_sweep_logs_at_critical_with_the_dominant_reason(db, no_sleep, fast_pacer, monkeypatch, caplog):
    """`Courses checked: 0/469` must never again read as a normal cycle."""
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 100)
    track(db, "10001", term=SPRING)
    track(db, "20001", term=FALL)

    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sweep(FakeBanner(default_search=BLOCKED))

    assert summary.checked == 0
    assert summary.dominant_failure is CheckStatus.BLOCKED
    critical = [r for r in caplog.records if r.levelname == "CRITICAL"]
    assert critical, "a dead sweep must escalate above INFO"
    assert "SNIPER NOT FUNCTIONING" in critical[0].getMessage()
    assert "blocked" in critical[0].getMessage()


def test_healthy_sweep_does_not_log_above_info(db, fast_pacer, caplog):
    for crn in ("10001", "10002", "10003"):
        track(db, crn)

    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sweep(CatalogBanner([row("10001"), row("10002"), row("10003")]))

    assert summary.checked == 3
    assert not [r for r in caplog.records if r.levelno > 20]


def test_empty_track_list_is_not_reported_as_a_failure(db, caplog):
    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sweep(CatalogBanner())

    assert summary.total_courses == 0
    assert summary.attempted == 0
    assert not [r for r in caplog.records if r.levelno > 20]


def test_heartbeat_records_the_sweep(db, fast_pacer):
    track(db, "10001")
    track(db, "10002")
    with make_sniper(CatalogBanner([row("10001"), row("10002")])) as sniper:
        summary = sniper.run_sweep()
        sniper.write_heartbeat("running", summary)

    beat = read_heartbeat(db)
    assert beat["state"] == "running"
    assert beat["written_at"]
    assert beat["last_success_at"]
    assert beat["last_sweep_seconds"] is not None
    assert beat["sweep"]["courses_refreshed"] == 2
    assert beat["sweep"]["requests"] == 2
    assert beat["sweep"]["groups"] == 1
    assert beat["sweep"]["status_counts"] == {"ok": 1}


def test_heartbeats_between_sweeps_keep_the_last_sweep(db, fast_pacer):
    """An idle or mid-sweep heartbeat must not erase what the last sweep did."""
    track(db, "10001")
    with make_sniper(CatalogBanner([row("10001")])) as sniper:
        sniper.run_sweep()
        sniper.write_heartbeat("idle")

    assert read_heartbeat(db)["sweep"]["courses_refreshed"] == 1


def test_staleness_percentiles_report_the_user_visible_number(db, fast_pacer):
    courses = [track(db, str(10000 + i)) for i in range(4)]
    now = utcnow()
    for course, minutes in zip(courses, (1, 5, 10, 40)):
        course.last_checked = now - timedelta(minutes=minutes)
    db.commit()

    stats = make_sniper(CatalogBanner()).staleness_percentiles()

    assert stats["courses"] == 4
    assert stats["never_checked"] == 0
    assert stats["p50_seconds"] == pytest.approx(7.5 * 60, abs=5)
    assert stats["max_seconds"] == pytest.approx(40 * 60, abs=5)


def test_staleness_counts_courses_that_have_never_been_checked(db, fast_pacer):
    """CRN 24805 had never been successfully checked at all."""
    for i in range(3):
        track(db, str(10000 + i), checked=False)

    stats = make_sniper(CatalogBanner()).staleness_percentiles()

    assert stats["courses"] == 3
    assert stats["never_checked"] == 3
    assert "p50_seconds" not in stats


def test_section_row_helper_matches_the_real_fixture_shape():
    """Guard the test helper itself against drifting from Banner's shape."""
    real = load_json("keyword_13117.json")["data"][0]
    assert set(section_row("1")) == set(real)


# --- A CRN lookup that cannot prove anything ------------------------------

def test_a_crn_that_is_also_a_course_number_is_not_reported_cancelled(db, fast_pacer, monkeypatch, sent_emails):
    """The 2026-12-10 false cancellation, end to end.

    CRN 16400 is NUTR 30300 Y05 in Fall 2026, but the keyword 16400 also
    matches 34 CM, ME and THTR 16400 sections, and the real row is 33rd. A
    lookup that read 10 rows called the section gone, and its tracker was
    emailed that it had been cancelled.
    """
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(load_json("keyword_16400_202710.json")["data"])
    course = track(db, "16400", "NUTR 30300", term=FALL, checked=False, notify_on_open=True)

    summary = sweep(fake)

    db.refresh(course)
    assert sent_emails == []
    assert summary.sections_delisted == 0
    assert fake.searched_crns == ["16400"], "the fast lane looked it up by CRN, once"
    assert course.is_listed is True
    assert course.section_gone_streak == 0
    assert course.course_code == "NUTR 30300"
    assert course.last_checked is not None
    assert course.seats_capacity == 40 and course.seats_remaining == 0


def inconclusive_lookup(crn):
    """A CRN lookup that comes back short of its totalCount, on both attempts."""
    rows = [row(str(70000 + i), "CM 16400") for i in range(10)]

    def page(offset):
        return lambda p: p.get("txt_keywordlike") == crn and int(p["pageOffset"]) == offset

    return [
        fault_once(page(0), search_payload(rows, total=35)),
        fault_once(page(10), search_payload([], total=35)),
    ] * 2


def test_an_inconclusive_delisting_confirmation_changes_nothing(db, fast_pacer, monkeypatch, sent_emails):
    """No delisting, no streak, no re-filing, no email - and no alarm either."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 3)
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_PARSE_FAILURES", 1)
    monkeypatch.setattr(settings, "SNIPER_MAX_CONSECUTIVE_FAILURES", 1)
    fake = CatalogBanner([row("10001")])
    track(db, "10001")
    course = track(db, "10002")
    course.section_gone_streak = 2
    db.commit()
    fake.faults.extend(inconclusive_lookup("10002"))

    summary = sweep(fake)

    db.refresh(course)
    assert fake.searched_crns == ["10002"] * 4, "two pages, twice"
    assert course.is_listed is True
    assert course.section_gone_streak == 2
    assert course.course_code == "CS 18000"
    assert sent_emails == []
    assert summary.sections_delisted == 0
    assert summary.status_counts[CheckStatus.INCONCLUSIVE] == 1
    assert not summary.systemic_failure and not summary.breaker_tripped
    assert runtime_state.consecutive_parse_failures == 0
    assert runtime_state.backoff_remaining_seconds() == 0


def test_an_inconclusive_fast_lane_lookup_leaves_the_course_for_its_listing(db, fast_pacer, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner([row("10001", enrolled=20)])
    course = track(db, "10001", checked=False)
    fake.faults.extend(inconclusive_lookup("10001"))

    summary = sweep(fake)

    db.refresh(course)
    assert summary.status_counts[CheckStatus.INCONCLUSIVE] == 1
    assert course.section_gone_streak == 0 and course.is_listed is True
    assert course.seats_remaining == 10, "its listing read it"
    assert sent_emails == []


# --- Tracks deleted or deactivated mid-sweep -------------------------------
#
# A sweep takes minutes, and users keep using the site while it runs. On
# 2026-12-10 a user deleted a track mid-sweep; the next reading for it raised
# ObjectDeletedError, and the worker threw the whole sweep away.

def catalog_code(crn):
    """The course code `big_catalog` gives a CRN."""
    return f"CS {10000 + (int(crn) - 60000) % 50}"


def open_seats_across_pages(db, fake):
    """Tracked sections on each of three listing pages, all with a seat opening.

    Users 1 and 2 track the page-two section.
    """
    for crn, users in (("60001", (0,)), ("60600", (1, 2)), ("61050", (3,))):
        track(db, crn, catalog_code(crn), users=users, notify_on_open=True)
        fake.set_enrolled(crn, 25)


def api_track(db, crn, n):
    """The Track a user would delete or pause through the API, fresh from the database."""
    db.expire_all()
    return db.query(models.Track).join(models.Course).filter(
        models.Course.crn == crn, models.Track.user_id == user(db, n).id,
    ).one()


def between_pages(fake, action, offset=BANNER_PAGE_SIZE):
    """Run `action` just before the listing page at `offset` is served."""
    done = []

    def fault(params):
        if not done and listing_page(offset)(params):
            done.append(1)
            action()
        return None

    fake.faults.append(fault)
    return done


def recipients(sent_emails):
    return sorted(to for to, _, _ in sent_emails)


def logs_by_user(db):
    db.expire_all()
    counts = {}
    for log in db.query(models.NotificationLog).all():
        counts[log.user_id] = counts.get(log.user_id, 0) + 1
    return counts


def test_a_track_deleted_between_pages_does_not_abort_the_sweep(db, fast_pacer, sent_emails, caplog):
    fake = CatalogBanner(big_catalog(count=1100))
    open_seats_across_pages(db, fake)

    def user_deletes_track():
        db.delete(api_track(db, "60600", 1))
        db.commit()

    done = between_pages(fake, user_deletes_track)

    with caplog.at_level("INFO", logger="workers.sniper"):
        summary = sweep(fake)

    assert done
    assert summary.complete_groups == 1
    assert recipients(sent_emails) == [
        "student0@purdue.edu", "student2@purdue.edu", "student3@purdue.edu",
    ]
    assert summary.notifications_sent == 3
    assert logs_by_user(db) == {user(db, n).id: 1 for n in (0, 2, 3)}
    assert db.query(models.Course).filter_by(crn="61050").one().seats_remaining == 5
    dropped = [r for r in caplog.records if "deleted" in r.getMessage()]
    assert dropped and all(r.levelname == "INFO" for r in dropped)


def test_a_track_deactivated_between_pages_is_skipped(db, fast_pacer, sent_emails):
    fake = CatalogBanner(big_catalog(count=1100))
    open_seats_across_pages(db, fake)

    def user_pauses_track():
        api_track(db, "60600", 1).is_active = False
        db.commit()

    between_pages(fake, user_pauses_track)

    summary = sweep(fake)

    assert summary.complete_groups == 1
    assert recipients(sent_emails) == [
        "student0@purdue.edu", "student2@purdue.edu", "student3@purdue.edu",
    ]
    assert api_track(db, "60600", 1).last_seats == 0, "a paused track is not written to"
    assert api_track(db, "60600", 2).last_seats == 5


def test_a_course_deleted_between_pages_does_not_abort_the_sweep(db, fast_pacer, sent_emails):
    """Deleting a Course cascades to its tracks."""
    fake = CatalogBanner(big_catalog(count=1100))
    open_seats_across_pages(db, fake)

    def course_deleted():
        db.expire_all()
        db.delete(db.query(models.Course).filter_by(crn="60600").one())
        db.commit()

    between_pages(fake, course_deleted)

    summary = sweep(fake)

    assert summary.complete_groups == 1
    assert recipients(sent_emails) == ["student0@purdue.edu", "student3@purdue.edu"]
    assert db.query(models.Course).filter_by(crn="60600").count() == 0


def test_a_track_deleted_before_its_cancellation_is_not_notified(db, fast_pacer, monkeypatch, sent_emails):
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(big_catalog(count=1100))
    open_seats_across_pages(db, fake)
    gone = track(db, "69999", "CS 10002", users=(4, 5))

    def user_deletes_track():
        db.delete(api_track(db, "69999", 4))
        db.commit()

    between_pages(fake, user_deletes_track, offset=2 * BANNER_PAGE_SIZE)

    summary = sweep(fake)

    db.refresh(gone)
    assert gone.is_listed is False and summary.sections_delisted == 1
    cancelled = [to for to, subject, _ in sent_emails if "No Longer Offered" in subject]
    assert cancelled == ["student5@purdue.edu"]


def test_a_course_whose_tracks_all_go_mid_sweep_is_not_delisted(db, fast_pacer, monkeypatch, sent_emails):
    """Nobody is watching it any more, so there is nobody to tell."""
    monkeypatch.setattr(settings, "SNIPER_SECTION_GONE_THRESHOLD", 1)
    fake = CatalogBanner(big_catalog(count=1100))
    open_seats_across_pages(db, fake)
    gone = track(db, "69999", "CS 10002", users=(4,))

    def user_pauses_track():
        api_track(db, "69999", 4).is_active = False
        db.commit()

    between_pages(fake, user_pauses_track)

    summary = sweep(fake)

    db.refresh(gone)
    assert gone.is_listed is True and gone.section_gone_streak == 0
    assert summary.sections_delisted == 0
    assert not [s for _, s, _ in sent_emails if "No Longer Offered" in s]


def test_a_track_deleted_during_its_fast_lane_lookup(db, fast_pacer, sent_emails):
    fake = CatalogBanner([row("10001"), row("10002", enrolled=20)])
    track(db, "10001")
    course = track(db, "10002", checked=False, users=(0, 1))

    def user_deletes_track(params):
        if params.get("txt_keywordlike") == "10002":
            db.delete(api_track(db, "10002", 0))
            db.commit()
        return None

    fake.faults.append(user_deletes_track)

    summary = sweep(fake)

    db.refresh(course)
    assert fake.searched_crns == ["10002"]
    assert course.seats_remaining == 10
    assert api_track(db, "10002", 1).last_seats == 10
    assert summary.complete_groups == 1


def test_a_track_deleted_during_the_delisted_recheck(db, fast_pacer, sent_emails):
    fake = CatalogBanner([row("10001", enrolled=20)])
    course = track(db, "10001", users=(0, 1), is_listed=False)

    def user_deletes_track(params):
        if "txt_subject" in params:
            fake.faults.remove(user_deletes_track)
            db.delete(api_track(db, "10001", 0))
            db.commit()
        return None

    fake.faults.append(user_deletes_track)

    with make_sniper(fake) as sniper:
        summary = sniper.recheck_delisted_courses()

    db.refresh(course)
    assert course.is_listed is True and summary.sections_relisted == 1
    assert api_track(db, "10001", 1).last_seats == 10


def test_a_track_deleted_while_its_email_is_sent_is_logged_once(db, fast_pacer, monkeypatch):
    """The email went out, so its log must land; nobody else's may double."""
    track(db, "10001", users=(0, 1, 2), notify_on_open=True)
    fake = CatalogBanner([row("10001", enrolled=27)])
    sent = []

    def send(to, subject, html):
        sent.append(to)
        if to == "student1@purdue.edu":
            db.delete(api_track(db, "10001", 1))
            db.commit()
        return True, None

    monkeypatch.setattr("workers.notifier.send_email_notification", send)

    summary = sweep(fake)

    assert sorted(sent) == ["student0@purdue.edu", "student1@purdue.edu", "student2@purdue.edu"]
    assert summary.notifications_sent == 3
    assert logs_by_user(db) == {user(db, n).id: 1 for n in (0, 1, 2)}
    assert api_track(db, "10001", 2).last_status == "open"

    assert sweep(fake).notifications_sent == 0, "nothing is re-sent next sweep"
    assert len(sent) == 3


def test_a_track_deleted_while_another_is_emailed_is_skipped(db, fast_pacer, monkeypatch):
    track(db, "10001", users=(0, 1, 2), notify_on_open=True)
    fake = CatalogBanner([row("10001", enrolled=27)])
    sent = []
    deleted = []

    def send(to, subject, html):
        sent.append(to)
        if not deleted:
            victim = next(n for n in (0, 1, 2) if f"student{n}@purdue.edu" != to)
            db.delete(api_track(db, "10001", victim))
            db.commit()
            deleted.append(f"student{victim}@purdue.edu")
        return True, None

    monkeypatch.setattr("workers.notifier.send_email_notification", send)

    summary = sweep(fake)

    assert len(sent) == 2 and deleted[0] not in sent
    assert summary.notifications_sent == 2
    assert sorted(logs_by_user(db).values()) == [1, 1]


def test_a_course_deleted_while_its_reading_is_written(db, fast_pacer, monkeypatch, sent_emails):
    fake = CatalogBanner([row("10001", enrolled=27), row("10002", enrolled=27)])
    track(db, "10001", notify_on_open=True)
    track(db, "10002", users=(1,), notify_on_open=True)
    present = SeatSniper.mark_section_present

    def deleted_underneath(self, course):
        if course.crn == "10001":
            db.expire_all()
            db.delete(db.query(models.Course).filter_by(crn="10001").one())
            db.commit()
        return present(self, course)

    monkeypatch.setattr(SeatSniper, "mark_section_present", deleted_underneath)

    summary = sweep(fake)

    assert recipients(sent_emails) == ["student1@purdue.edu"]
    assert summary.complete_groups == 1
    assert (SPRING, "10001") not in summary.refreshed
