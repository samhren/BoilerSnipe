"""Tests for the Banner 9 client: parsing, session handling and classification.

Fixtures are trimmed copies of real responses captured 2026-12-10 from
apps.mypurdue.purdue.edu for term 202720 (Spring 2027).
"""

import copy

import pytest
import requests

from workers import purdue_banner
from workers.purdue_banner import (
    LISTING_SESSION_HEADROOM_SECONDS,
    SESSION_MAX_AGE_SECONDS,
    BannerClient,
    BannerError,
    CheckStatus,
    ListingPage,
    format_clock,
    looks_like_f5_rejection,
    parse_section,
)
from tests.fakes import (
    F5_REJECTION_PAGE,
    NON_JSON_PAGE,
    CatalogBanner,
    FakeBanner,
    FakeResponse,
    load_json,
    search_payload,
    section_row,
)


class Clock:
    def __init__(self):
        self.now = 0.0

    def __call__(self):
        return self.now


def make_client(fake, **kwargs):
    return BannerClient(base_url="https://example.test/StudentRegistrationSsb", http_factory=fake, **kwargs)


def ece_row(crn):
    rows = load_json("subject_ece_page0.json")["data"]
    return copy.deepcopy(next(r for r in rows if r["courseReferenceNumber"] == crn))


# --- Parsing --------------------------------------------------------------

def test_real_keyword_response_parses():
    """CRN 13117, CS 18000 L01: full (24 of 24)."""
    fake = FakeBanner(search=[load_json("keyword_13117.json")])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.OK
    section = result.section
    assert section.crn == "13117"
    assert section.course_code == "CS 18000"
    assert section.maximum_enrollment == 24
    assert section.enrollment == 24
    assert section.seats_remaining == 0
    assert section.seat_data() == {"seats_capacity": 24, "seats_enrolled": 24, "seats_remaining": 0}


def test_cross_list_pool_caps_remaining_seats():
    """CRN 29046: 85 of its own seats left, but only 38 in its cross-list pool."""
    section = parse_section(ece_row("29046"))

    assert section.seats_available == 85
    assert section.cross_list == "66"
    assert section.cross_list_available == 38
    assert section.seats_remaining == 38
    assert section.seat_data() == {"seats_capacity": 120, "seats_enrolled": 35, "seats_remaining": 38}


def test_cross_list_is_ignored_when_less_restrictive():
    row = ece_row("29046")
    row["crossListAvailable"] = 100
    assert parse_section(row).seats_remaining == 85


def test_cross_list_seats_are_ignored_without_a_cross_list():
    row = section_row("12345", capacity=30, enrolled=20, cross_available=1)
    row["crossList"] = None
    assert parse_section(row).seats_remaining == 10


def test_negative_seats_clamp_to_zero():
    """Banner reports overfilled sections as negative availability."""
    row = section_row("12345", capacity=30, enrolled=32, available=-2)
    assert parse_section(row).seats_remaining == 0


def test_strings_are_html_unescaped():
    section = parse_section(ece_row("24813"))
    assert section.title == "Introduction To Nanotechnology And Quantum Science & Technology"


@pytest.mark.parametrize("missing", ["courseReferenceNumber", "maximumEnrollment", "enrollment", "seatsAvailable", "courseTitle"])
def test_a_row_missing_a_required_field_is_rejected(missing):
    row = section_row("12345")
    del row[missing]
    with pytest.raises(ValueError):
        parse_section(row)


def test_a_non_integer_seat_count_is_rejected():
    row = section_row("12345")
    row["seatsAvailable"] = "lots"
    with pytest.raises(ValueError):
        parse_section(row)


@pytest.mark.parametrize("raw, expected", [
    ("1530", "3:30 pm"),
    ("0930", "9:30 am"),
    ("1200", "12:00 pm"),
    ("0000", "12:00 am"),
    ("2359", "11:59 pm"),
    (None, None),
    ("", None),
    ("930", None),
    ("2500", None),
])
def test_format_clock(raw, expected):
    assert format_clock(raw) == expected


# --- Outcome classification ----------------------------------------------

def test_valid_session_with_no_match_is_section_gone():
    fake = FakeBanner(search=[load_json("keyword_no_match.json")])
    result = make_client(fake).get_section("202720", "99999")

    assert result.status is CheckStatus.SECTION_GONE
    assert result.section is None


def test_lost_session_reinitialises_instead_of_reporting_the_section_gone():
    """pathMode null is Banner's "no session" answer, not a statement about the CRN."""
    fake = FakeBanner(search=[load_json("session_lost.json"), load_json("keyword_13117.json")])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.OK
    assert fake.paths().count("/ssb/term/search") == 2, "a fresh session was started"


def test_a_session_that_never_comes_back_is_parse_failed_not_gone():
    fake = FakeBanner(search=[load_json("session_lost.json"), load_json("session_lost.json")])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.PARSE_FAILED
    assert result.status is not CheckStatus.SECTION_GONE


def test_searching_without_a_session_reads_as_lost_session():
    """The real host's behaviour: an unregistered session id gets pathMode null."""
    fake = FakeBanner(search=[load_json("keyword_13117.json")])
    # The first term/search "succeeds" without registering the session id; the
    # client must notice pathMode null on the search and start over.
    fake.init_queue = [FakeResponse(200, json_body={"fwdURL": "x"})]
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.OK
    assert fake.paths().count("/ssb/term/search") == 2


def test_other_sections_but_no_exact_match_retry_on_a_fresh_session():
    """Keyword search can match titles; stale search state looks the same."""
    other = search_payload([section_row("11111")])
    fake = FakeBanner(search=[other, load_json("keyword_13117.json")])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.OK
    assert fake.paths().count("/ssb/term/search") == 2


def test_other_sections_twice_is_section_gone():
    other = search_payload([section_row("11111")])
    fake = FakeBanner(search=[other, other])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.SECTION_GONE


# --- A keyword that also matches course numbers ---------------------------
#
# Banner ignores txt_crn, so a CRN is looked up with txt_keywordlike, and the
# keyword also matches course numbers. On 2026-12-10 the lookup for CRN 16400
# (NUTR 30300 Y05, Fall 2026) answered totalCount 35: CM, ME and THTR 16400
# sections, with the real CRN 33rd. Reading only the first 10 rows reported a
# live section cancelled and emailed its tracker.

def keyword_16400_catalog():
    return load_json("keyword_16400_202710.json")["data"]


def test_real_keyword_response_for_a_crn_that_is_also_a_course_number():
    page = load_json("keyword_16400_202710.json")

    assert page["totalCount"] == len(page["data"]) == 35
    crns = [row["courseReferenceNumber"] for row in page["data"]]
    assert crns.index("16400") == 32
    assert all(row["courseNumber"] == "16400" for row in page["data"][:10])


def test_a_crn_past_the_first_ten_keyword_matches_is_found():
    fake = CatalogBanner(keyword_16400_catalog())

    result = make_client(fake).get_section("202710", "16400")

    assert result.status is CheckStatus.OK
    assert result.section.crn == "16400"
    assert result.section.course_code == "NUTR 30300"
    assert result.section.title == "Essentials Of Nutrition"
    assert [p["pageMaxSize"] for p in fake.searches] == [500], "one page, one request"


def test_a_crn_on_a_later_page_is_found():
    fake = CatalogBanner(keyword_16400_catalog())

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.OK
    assert [int(p["pageOffset"]) for p in fake.searches] == [0, 10, 20, 30]


def test_a_crn_missing_from_every_page_of_a_complete_answer_is_section_gone():
    fake = CatalogBanner(missing_16400())

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.SECTION_GONE
    assert "34" in result.detail
    # Every page, twice: once more on a fresh session before believing it.
    assert [int(p["pageOffset"]) for p in fake.searches] == [0, 10, 20, 30] * 2
    assert fake.paths().count("/ssb/term/search") == 2


def missing_16400():
    """The 34 other matches, with NUTR's row gone."""
    return [r for r in keyword_16400_catalog() if r["courseReferenceNumber"] != "16400"]


def test_a_page_that_comes_back_short_is_inconclusive():
    """Rows stop before totalCount: proof of nothing."""
    rows = missing_16400()
    page0 = search_payload(rows[:10], total=34)
    early_end = search_payload([], total=34)
    fake = FakeBanner(search=[page0, early_end, page0, early_end])

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.INCONCLUSIVE
    assert "10 of 34" in result.detail


def test_a_total_count_that_changes_mid_paging_is_inconclusive():
    rows = missing_16400()
    answers = [search_payload(rows[:10], total=34), search_payload(rows[10:20], total=33),
               search_payload(rows[20:30], total=33), search_payload(rows[30:33], total=33)]
    fake = FakeBanner(search=answers * 2)

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.INCONCLUSIVE
    assert "totalCount" in result.detail


def test_a_repeated_row_is_inconclusive():
    """The answer shifted under us: a row twice means another was never seen."""
    rows = missing_16400()
    answers = [search_payload(rows[:10], total=34), search_payload(rows[5:15], total=34),
               search_payload(rows[15:25], total=34), search_payload(rows[25:34], total=34)]
    fake = FakeBanner(search=answers * 2)

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.INCONCLUSIVE


def test_a_session_lost_mid_paging_is_inconclusive():
    """Pages from two sessions are not one consistent answer."""
    fake = CatalogBanner(missing_16400())
    pages_served = []

    def expire_after_first_page(params):
        pages_served.append(int(params["pageOffset"]))
        # The second page of each attempt finds its session gone.
        if len(pages_served) in (2, 7):
            fake.expire_sessions()
        return None

    fake.faults.append(expire_after_first_page)

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.INCONCLUSIVE
    assert "session" in result.detail


def test_a_session_lost_mid_paging_still_finds_a_crn_it_reads():
    """Reading the CRN itself is proof enough, whichever session served it."""
    fake = CatalogBanner(keyword_16400_catalog())
    served = []

    def expire_once(params):
        served.append(1)
        if len(served) == 2:
            fake.expire_sessions()
        return None

    fake.faults.append(expire_once)

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.OK


def test_a_first_attempt_that_is_inconclusive_retries_on_a_fresh_session():
    rows = missing_16400()
    fake = FakeBanner(search=[
        search_payload(rows[:10], total=34), search_payload([], total=34),
        search_payload(rows, total=34),
    ])

    result = make_client(fake).get_section("202710", "16400")

    assert result.status is CheckStatus.SECTION_GONE
    assert fake.paths().count("/ssb/term/search") == 2


def test_rows_with_a_zero_total_count_are_inconclusive():
    inconsistent = search_payload([section_row("11111")], total=0)
    fake = FakeBanner(search=[inconsistent, inconsistent])

    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.INCONCLUSIVE


def test_a_lookup_with_too_many_pages_of_matches_is_inconclusive(monkeypatch):
    monkeypatch.setattr(purdue_banner, "GET_SECTION_MAX_PAGES", 3)
    fake = CatalogBanner(missing_16400())

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.INCONCLUSIVE
    assert "more than 3 pages" in result.detail
    assert len(fake.searches) == 6, "three pages per attempt, no more"


def test_a_failed_later_page_keeps_its_classification():
    """A throttle on page two is a throttle, not an inconclusive answer."""
    rows = missing_16400()
    fake = FakeBanner(search=[search_payload(rows[:10], total=34), FakeResponse(429, "")])

    result = make_client(fake).get_section("202710", "16400", page_size=10)

    assert result.status is CheckStatus.BLOCKED


@pytest.mark.parametrize("status_code", [403, 429, 503])
def test_throttle_status_codes_are_blocked(status_code):
    fake = FakeBanner(search=[FakeResponse(status_code, "")])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.BLOCKED
    assert str(status_code) in result.detail


def test_f5_rejection_page_on_200_is_blocked():
    fake = FakeBanner(search=[FakeResponse(200, F5_REJECTION_PAGE)])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.BLOCKED


def test_f5_sniffing_needs_both_markers_and_a_small_page():
    assert looks_like_f5_rejection(F5_REJECTION_PAGE)
    assert not looks_like_f5_rejection("The requested URL was rejected")
    assert not looks_like_f5_rejection(F5_REJECTION_PAGE + "x" * 10000)
    assert not looks_like_f5_rejection("")


def test_a_blocked_session_init_is_blocked():
    fake = FakeBanner()
    fake.init_queue = [FakeResponse(403, "")]
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.BLOCKED


def test_non_json_200_is_parse_failed():
    fake = FakeBanner(search=[FakeResponse(200, NON_JSON_PAGE)])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.PARSE_FAILED
    assert "non-JSON" in result.detail


def test_a_redirect_is_parse_failed():
    """Banner sends lost sessions and retired pages to login/error pages."""
    fake = FakeBanner(search=[FakeResponse(302, "", headers={"Location": "/ssb-404"})])
    result = make_client(fake).get_section("202720", "13117")

    assert result.status is CheckStatus.PARSE_FAILED
    assert "redirect" in result.detail


def test_json_with_an_unexpected_shape_is_parse_failed():
    fake = FakeBanner(search=[{"success": True, "rows": []}])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.PARSE_FAILED


def test_a_malformed_matching_row_is_parse_failed():
    row = section_row("13117")
    del row["seatsAvailable"]
    fake = FakeBanner(search=[search_payload([row])])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.PARSE_FAILED


@pytest.mark.parametrize("exc", [
    requests.exceptions.ReadTimeout("read timed out"),
    requests.exceptions.ConnectionError("RemoteDisconnected"),
])
def test_transport_failures_are_network_errors(exc):
    fake = FakeBanner(search=[exc])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.NETWORK_ERROR


def test_server_error_is_network_error_not_blocked():
    fake = FakeBanner(search=[FakeResponse(500, "boom")])
    assert make_client(fake).get_section("202720", "13117").status is CheckStatus.NETWORK_ERROR


# --- Session handling -----------------------------------------------------

def test_reset_runs_between_searches_but_not_before_the_first():
    fake = FakeBanner(default_search=lambda p: search_payload([section_row(p["txt_keywordlike"])]))
    client = make_client(fake)
    client.get_section("202720", "11111")
    client.get_section("202720", "22222")

    assert fake.paths() == [
        "/ssb/term/search",
        "/ssb/searchResults/searchResults",
        "/ssb/classSearch/resetDataForm",
        "/ssb/searchResults/searchResults",
    ]


def test_session_is_renewed_before_banner_times_it_out():
    clock = Clock()
    fake = FakeBanner(default_search=lambda p: search_payload([section_row(p["txt_keywordlike"])]))
    client = make_client(fake, clock=clock)

    client.get_section("202720", "11111")
    clock.now += SESSION_MAX_AGE_SECONDS - 1
    client.get_section("202720", "11111")
    assert fake.paths().count("/ssb/term/search") == 1

    clock.now += 2
    client.get_section("202720", "11111")
    assert fake.paths().count("/ssb/term/search") == 2


def test_each_term_gets_its_own_session():
    fake = FakeBanner(default_search=lambda p: search_payload([section_row(p["txt_keywordlike"], term=p["txt_term"])]))
    client = make_client(fake)
    client.get_section("202720", "11111")
    client.get_section("202710", "22222")
    client.get_section("202720", "33333")

    inits = [data["term"] for _, path, _, data in fake.calls if path == "/ssb/term/search"]
    assert inits == ["202720", "202710"]


def test_every_request_goes_through_the_throttle():
    throttled = []
    fake = FakeBanner(default_search=lambda p: search_payload([section_row(p["txt_keywordlike"])]))
    client = make_client(fake, throttle=lambda: throttled.append(1))
    client.get_section("202720", "11111")
    client.get_section("202720", "22222")

    assert len(throttled) == len(fake.calls) == 4


def test_requests_identify_themselves():
    fake = FakeBanner(search=[load_json("keyword_13117.json")])
    make_client(fake, user_agent="BoilerSnipe/test").get_section("202720", "13117")
    assert fake.headers["User-Agent"] == "BoilerSnipe/test"


# --- Subject paging -------------------------------------------------------

def test_subject_listing_pages_until_total_count():
    rows = [section_row(str(20000 + i), subject="ECE", course_number="20001") for i in range(7)]
    fake = FakeBanner(search=[
        search_payload(rows[0:3], total=7),
        search_payload(rows[3:6], total=7),
        search_payload(rows[6:7], total=7),
    ])
    sections = make_client(fake).fetch_subject_sections("202720", "ECE")

    assert [s.crn for s in sections] == [r["courseReferenceNumber"] for r in rows]
    assert [int(p["pageOffset"]) for p in fake.searches] == [0, 3, 6]
    assert all(p["txt_subject"] == "ECE" for p in fake.searches)
    assert "/ssb/classSearch/resetDataForm" not in fake.paths(), "paging must not reset the search"


def test_real_subject_page_parses():
    page = load_json("subject_ece_page0.json")
    page["totalCount"] = len(page["data"])
    fake = FakeBanner(search=[page])
    sections = make_client(fake).fetch_subject_sections("202720", "ECE")

    assert len(sections) == 6
    assert {s.subject for s in sections} == {"ECE"}


def test_a_short_listing_raises_instead_of_returning_a_partial_subject():
    rows = [section_row(str(20000 + i), subject="ECE") for i in range(3)]
    fake = FakeBanner(search=[search_payload(rows, total=7), search_payload([], total=7)])

    with pytest.raises(BannerError) as excinfo:
        make_client(fake).fetch_subject_sections("202720", "ECE")
    assert excinfo.value.status is CheckStatus.PARSE_FAILED


def test_a_page_failure_raises_with_its_classification():
    rows = [section_row(str(20000 + i), subject="ECE") for i in range(3)]
    fake = FakeBanner(search=[search_payload(rows, total=7), FakeResponse(429, "")])

    with pytest.raises(BannerError) as excinfo:
        make_client(fake).fetch_subject_sections("202720", "ECE")
    assert excinfo.value.status is CheckStatus.BLOCKED


def test_a_wrong_subject_row_means_stale_search_state():
    fake = FakeBanner(search=[search_payload([section_row("1", subject="MA")])])
    with pytest.raises(BannerError):
        make_client(fake).fetch_subject_sections("202720", "CS")


def test_an_empty_subject_is_an_empty_complete_listing():
    fake = FakeBanner(search=[load_json("keyword_no_match.json")])
    assert make_client(fake).fetch_subject_sections("202720", "XYZ") == []


def test_a_listing_that_shifts_mid_paging_is_not_a_complete_subject():
    """A repeated CRN means offsets moved under us and some row was skipped."""
    rows = [section_row(str(20000 + i), subject="ECE") for i in range(3)]
    fake = FakeBanner(search=[search_payload(rows[:2], total=4), search_payload(rows[1:3], total=4)])

    with pytest.raises(BannerError, match="repeated CRN"):
        make_client(fake).fetch_subject_sections("202720", "ECE")


def test_a_subject_whose_total_changes_mid_paging_raises():
    rows = [section_row(str(20000 + i), subject="ECE") for i in range(3)]
    fake = FakeBanner(search=[search_payload(rows[:2], total=3), search_payload(rows[2:3], total=4),
                              search_payload([], total=4)])

    with pytest.raises(BannerError):
        make_client(fake).fetch_subject_sections("202720", "ECE")


# --- Multi-subject and course-number listings -----------------------------

def test_real_multi_subject_page_parses():
    """A real `txt_subject=AAS,ASAM` answer for 202710, trimmed to 4 of its 8 rows.

    Live, totalCount was 8: AAS's 6 sections plus ASAM's 2.
    """
    page = load_json("listing_aas_asam.json")
    assert page["totalCount"] == 8
    page["totalCount"] = len(page["data"])
    fake = FakeBanner(search=[page])

    pages = list(make_client(fake).iter_listing_pages("202710", ["AAS", "ASAM"]))

    assert len(pages) == 1
    parsed = pages[0].parse()
    assert not parsed.bad_rows
    assert {s.subject for s in parsed.sections} == {"AAS", "ASAM"}
    # The ASAM sections are cross-listed with one seat left in each pool.
    assert {s.crn: s.seats_remaining for s in parsed.sections} == {
        "22015": 15, "24396": 7, "19080": 1, "27791": 1,
    }


def test_a_multi_subject_listing_sends_one_comma_list():
    """A repeated txt_subject parameter answers an empty listing, so never send one."""
    fake = CatalogBanner([section_row("1", subject="CS"), section_row("2", subject="MA"),
                          section_row("3", subject="ECE")])

    pages = list(make_client(fake).iter_listing_pages("202720", ["cs", "MA"]))

    assert [p["txt_subject"] for p in fake.searches] == ["CS,MA"]
    assert "txt_courseNumber" not in fake.searches[0]
    assert sorted(r["courseReferenceNumber"] for r in pages[0].rows) == ["1", "2"]


def test_a_course_number_listing():
    fake = CatalogBanner([section_row("1", subject="ECE", course_number="20001"),
                          section_row("2", subject="ECE", course_number="20002")])

    pages = list(make_client(fake).iter_listing_pages("202720", ["ECE"], course_number="20001"))

    assert fake.searches[0]["txt_courseNumber"] == "20001"
    assert [r["courseReferenceNumber"] for r in pages[0].rows] == ["1"]


def test_a_course_number_listing_takes_one_subject():
    with pytest.raises(ValueError):
        list(make_client(CatalogBanner()).iter_listing_pages("202720", ["CS", "MA"], course_number="1"))


def test_a_row_from_another_course_means_stale_search_state():
    fake = FakeBanner(search=[search_payload([section_row("1", subject="ECE", course_number="20002")])])

    with pytest.raises(BannerError) as excinfo:
        list(make_client(fake).iter_listing_pages("202720", ["ECE"], course_number="20001"))
    assert excinfo.value.status is CheckStatus.PARSE_FAILED


def test_an_empty_listing_yields_one_empty_page():
    """Callers need to see an empty answer to treat it as a complete listing."""
    pages = list(make_client(CatalogBanner()).iter_listing_pages("202720", ["NUCL"]))

    assert len(pages) == 1
    assert pages[0].rows == [] and pages[0].total == 0


def test_pages_report_the_session_that_served_them():
    fake = CatalogBanner([section_row(str(i), subject="CS") for i in range(5)])
    client = make_client(fake)
    seen = []
    for page in client.iter_listing_pages("202720", ["CS"], page_size=2):
        seen.append(page.session_id)
        if len(seen) == 1:
            fake.expire_sessions()

    assert len(seen) == 3
    assert seen[0] != seen[1] == seen[2]


def test_a_listing_starts_on_a_session_with_headroom():
    """The 25-minute renewal must not land halfway through a listing."""
    clock = Clock()
    fake = CatalogBanner([section_row("1", subject="CS")])
    client = make_client(fake, clock=clock)
    client.get_section("202720", "1")
    clock.now += SESSION_MAX_AGE_SECONDS - LISTING_SESSION_HEADROOM_SECONDS + 1

    client.get_section("202720", "1")
    assert fake.paths().count("/ssb/term/search") == 1, "a single lookup can still use it"

    list(client.iter_listing_pages("202720", ["CS"]))
    assert fake.paths().count("/ssb/term/search") == 2


def test_unparseable_rows_are_reported_not_fatal():
    good = section_row("1")
    bad = section_row("2")
    bad["enrollment"] = None
    page = ListingPage(offset=0, total=3, rows=[good, bad, "junk"], session_id="s")

    parsed = page.parse()

    assert [s.crn for s in parsed.sections] == ["1"]
    assert [crn for crn, _ in parsed.bad_rows] == ["2", None]


def test_sibling_clients_keep_separate_sessions():
    fake = CatalogBanner([section_row("1"), section_row("2", course_number="25100")])
    main = make_client(fake)
    fast = main.sibling()

    pages = main.iter_listing_pages("202720", ["CS"], page_size=1)
    first = next(pages)
    assert fast.get_section("202720", "2").ok
    second = next(pages)

    assert [first.rows[0]["courseReferenceNumber"], second.rows[0]["courseReferenceNumber"]] == ["1", "2"]
    assert first.session_id == second.session_id
    assert main.request_count == 3 and fast.request_count == 2


# --- Terms ----------------------------------------------------------------

def test_get_terms_needs_no_session():
    fake = FakeBanner()
    terms = make_client(fake).get_terms()

    assert fake.paths() == ["/ssb/classSearch/getTerms"]
    assert terms[0].code == "202730" and terms[0].view_only
    assert terms[1].code == "202720" and terms[1].name == "Spring 2027"


def test_get_terms_garbage_is_parse_failed():
    fake = FakeBanner(terms=FakeResponse(200, json_body={"not": "a list"}))
    with pytest.raises(BannerError) as excinfo:
        make_client(fake).get_terms()
    assert excinfo.value.status is CheckStatus.PARSE_FAILED
