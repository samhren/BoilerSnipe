"""
Client for Purdue's public Banner 9 class search.

Purdue retired the Banner 8 schedule pages (`bwckschd.p_disp_detail_sched` and
`bwckschd.p_disp_dyn_sched`) on 2026-10-10. Their replacement is the Banner 9
"Browse Classes" search under `apps.mypurdue.purdue.edu/StudentRegistrationSsb`,
which is public and needs no login, but is stateful:

1. `POST /ssb/term/search?mode=search` binds a cookie session and a
   client-chosen `uniqueSessionId` to one term.
2. `GET /ssb/searchResults/searchResults` runs a search inside that session.
   Banner caches the session's first search, so a different search needs
   `POST /ssb/classSearch/resetDataForm` first.
3. Without step 1, or after Banner's 30-minute idle timeout, searchResults
   still answers `success: true, totalCount: 0` - but with `pathMode: null`.
   That is "session lost", not "section gone", and confusing the two would
   delist live sections. A valid session that finds nothing answers
   `pathMode: "search"`.

Every outcome is classified explicitly (`CheckStatus`) so callers can tell a
throttle from a broken endpoint from a cancelled section. The host sits behind
an F5 BIG-IP with an undocumented rate limiter, so every HTTP request goes
through the caller's `throttle` hook - the sniper passes its adaptive pacer.
"""

import html
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Callable, Dict, Iterator, List, Optional, Sequence

import requests

from app.config import settings
from app.sweep_plan import BANNER_PAGE_SIZE
from app.terms import Term, parse_terms


logger = logging.getLogger(__name__)


class CheckStatus(str, Enum):
    """Outcome of one request to Banner.

    These are deliberately distinct: PARSE_FAILED means Banner answered with
    something we do not understand (an endpoint change, which is systemic),
    BLOCKED means Purdue is throttling us, and SECTION_GONE means a valid
    search session found no such section. Collapsing them into `None` is what
    made the 2026-08-25 outage silent for 24 hours, and collapsing
    SECTION_GONE into PARSE_FAILED is what kept four cancelled sections
    silently unwatched for up to 21 days.

    INCONCLUSIVE means every request was answered and understood, but the
    answers did not add up to proof either way: a CRN lookup whose keyword
    matched other sections, and whose pages came back short of totalCount,
    shifted between pages, or spanned two sessions. It is neither a reading
    nor a cancellation, and nothing is wrong with Banner or with us, so it
    counts toward no streak, breaker or systemic guard.
    """

    OK = "ok"
    BLOCKED = "blocked"
    NETWORK_ERROR = "network_error"
    PARSE_FAILED = "parse_failed"
    SECTION_GONE = "section_gone"
    INCONCLUSIVE = "inconclusive"


# Banner's idle timeout is 30 minutes. Re-initialising a little early costs one
# request and avoids ever reading a timed-out session as an empty result.
SESSION_MAX_AGE_SECONDS = 25 * 60

# A multi-page listing starts on a session with at least this much life left,
# so the 25-minute renewal does not land halfway through it. A listing whose
# pages came from two sessions is still read, but cannot prove a section gone.
LISTING_SESSION_HEADROOM_SECONDS = 5 * 60

# A CRN lookup reads at most this many pages of its keyword's matches (2,000
# rows at Banner's 500-row page size). A five-digit keyword matches one CRN
# and a few course numbers - 35 rows for 16400 - so this only bounds a
# pathological answer, which is then inconclusive rather than unbounded.
GET_SECTION_MAX_PAGES = 4

# Status codes that mean "stop asking for a while". 403 is how F5 ASM rejects
# a request it has decided to block.
BLOCKED_STATUS_CODES = (403, 429, 503)

# F5 BIG-IP ASM serves its rejection as a small HTML page with HTTP 200:
#   "The requested URL was rejected. Please consult with your administrator.
#    Your support ID is: ..."
F5_REJECTION_MARKERS = (
    "the requested url was rejected",
    "support id",
)
F5_REJECTION_MAX_BYTES = 8192

DAY_LETTERS = (
    ("monday", "M"),
    ("tuesday", "T"),
    ("wednesday", "W"),
    ("thursday", "R"),
    ("friday", "F"),
    ("saturday", "S"),
    ("sunday", "U"),
)


class BannerError(Exception):
    """A request that did not produce a usable answer, with its classification."""

    def __init__(self, status: CheckStatus, detail: str):
        super().__init__(f"{status.value}: {detail}")
        self.status = status
        self.detail = detail


def _unescape(value) -> str:
    """Banner HTML-entity encodes strings ("Engr/Science &amp; Tech")."""
    if value is None:
        return ""
    return html.unescape(str(value)).strip()


def format_clock(hhmm: Optional[str]) -> Optional[str]:
    """"1530" -> "3:30 pm", matching what the UI and the old scraper used."""
    if not hhmm:
        return None
    text = str(hhmm).strip()
    if len(text) != 4 or not text.isdigit():
        return None
    hours, minutes = int(text[:2]), int(text[2:])
    if hours > 23 or minutes > 59:
        return None
    suffix = "am" if hours < 12 else "pm"
    display_hour = hours % 12 or 12
    return f"{display_hour}:{minutes:02d} {suffix}"


@dataclass(frozen=True)
class Meeting:
    begin_time: Optional[str]
    end_time: Optional[str]
    days: str
    building: str = ""
    room: str = ""

    @property
    def time_range(self) -> Optional[str]:
        start, end = format_clock(self.begin_time), format_clock(self.end_time)
        if not start or not end:
            return None
        return f"{start} - {end}"


@dataclass(frozen=True)
class SectionSnapshot:
    """One section row from searchResults, decoded and typed."""

    term_code: str
    crn: str
    subject: str
    course_number: str
    sequence_number: str
    title: str
    schedule_type: str
    maximum_enrollment: int
    enrollment: int
    seats_available: int
    cross_list: Optional[str]
    cross_list_available: Optional[int]
    wait_count: int
    instructor: str
    meetings: Sequence[Meeting] = field(default_factory=tuple)

    @property
    def course_code(self) -> str:
        return f"{self.subject} {self.course_number}"

    @property
    def seats_remaining(self) -> int:
        """Seats a student could actually take right now.

        A cross-listed section shares a pool with its siblings, so it is
        limited by whichever is tighter: its own seats or the pool's.
        """
        remaining = self.seats_available
        if self.cross_list and self.cross_list_available is not None:
            remaining = min(remaining, self.cross_list_available)
        return max(0, remaining)

    @property
    def primary_meeting(self) -> Optional[Meeting]:
        for meeting in self.meetings:
            if meeting.time_range:
                return meeting
        return None

    @property
    def time(self) -> str:
        meeting = self.primary_meeting
        return meeting.time_range if meeting else "TBA"

    @property
    def days(self) -> str:
        meeting = self.primary_meeting
        return meeting.days if meeting and meeting.days else "TBA"

    def seat_data(self) -> Dict[str, int]:
        return {
            "seats_capacity": self.maximum_enrollment,
            "seats_enrolled": self.enrollment,
            "seats_remaining": self.seats_remaining,
        }


@dataclass
class BannerResult:
    """Result of one `get_section` call."""

    status: CheckStatus
    section: Optional[SectionSnapshot] = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status is CheckStatus.OK


def _require_int(row: Dict, key: str) -> int:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"field {key!r} is {value!r}, expected an integer")
    return value


def _optional_int(row: Dict, key: str) -> Optional[int]:
    value = row.get(key)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"field {key!r} is {value!r}, expected an integer")
    return value


def _require_str(row: Dict, key: str) -> str:
    value = row.get(key)
    if value is None or isinstance(value, (dict, list)) or str(value).strip() == "":
        raise ValueError(f"field {key!r} is missing")
    return _unescape(value)


def _instructor(row: Dict) -> str:
    faculty = [f for f in (row.get("faculty") or []) if isinstance(f, dict) and f.get("displayName")]
    for person in faculty:
        if person.get("primaryIndicator"):
            return _unescape(person["displayName"])
    if faculty:
        return _unescape(faculty[0]["displayName"])
    return "TBA"


def _meetings(row: Dict) -> List[Meeting]:
    meetings = []
    for entry in row.get("meetingsFaculty") or []:
        mt = (entry or {}).get("meetingTime") or {}
        days = "".join(letter for key, letter in DAY_LETTERS if mt.get(key))
        meetings.append(Meeting(
            begin_time=mt.get("beginTime"),
            end_time=mt.get("endTime"),
            days=days,
            building=_unescape(mt.get("buildingDescription")),
            room=_unescape(mt.get("room")),
        ))
    return meetings


def parse_section(row: Dict) -> SectionSnapshot:
    """Decode one searchResults row. Raises ValueError on an unexpected shape."""
    if not isinstance(row, dict):
        raise ValueError(f"section row is {type(row).__name__}, expected an object")

    cross_list = row.get("crossList")
    cross_list = _unescape(cross_list) or None

    return SectionSnapshot(
        term_code=_require_str(row, "term") if row.get("term") else "",
        crn=_require_str(row, "courseReferenceNumber"),
        subject=_require_str(row, "subject"),
        course_number=_require_str(row, "courseNumber"),
        sequence_number=_require_str(row, "sequenceNumber"),
        title=_require_str(row, "courseTitle"),
        schedule_type=_unescape(row.get("scheduleTypeDescription")) or "Lecture",
        maximum_enrollment=_require_int(row, "maximumEnrollment"),
        enrollment=_require_int(row, "enrollment"),
        seats_available=_require_int(row, "seatsAvailable"),
        cross_list=cross_list,
        cross_list_available=_optional_int(row, "crossListAvailable"),
        wait_count=_optional_int(row, "waitCount") or 0,
        instructor=_instructor(row),
        meetings=tuple(_meetings(row)),
    )


def row_crn(row) -> Optional[str]:
    """The CRN of a raw row, if it has a readable one."""
    if not isinstance(row, dict):
        return None
    value = row.get("courseReferenceNumber")
    if value is None or isinstance(value, (dict, list, bool)):
        return None
    text = str(value).strip()
    return text or None


@dataclass
class ListingPage:
    """One page of a multi-section listing, as Banner returned it.

    `session_id` identifies the Banner session that served the page. A
    listing whose pages came from more than one session was re-initialised
    partway (a lost or renewed session), so it is not proof of absence.
    """

    offset: int
    total: int
    rows: List[Dict]
    session_id: str

    def parse(self) -> "ParsedPage":
        """Decode the rows one by one, keeping the good ones.

        One odd row must not cost a whole 500-row page of readings, so a row
        that fails to parse is reported alongside its CRN (if readable)
        instead of failing the page.
        """
        parsed = ParsedPage()
        for row in self.rows:
            try:
                parsed.sections.append(parse_section(row))
            except ValueError as exc:
                parsed.bad_rows.append((row_crn(row), str(exc)))
        return parsed


@dataclass
class ParsedPage:
    sections: List[SectionSnapshot] = field(default_factory=list)
    # (CRN or None, reason) for each row that did not parse.
    bad_rows: List[tuple] = field(default_factory=list)


def looks_like_f5_rejection(body: str) -> bool:
    """Whether a response body is F5 ASM's "request rejected" page."""
    if not body:
        return False
    if len(body.encode("utf-8", errors="ignore")) > F5_REJECTION_MAX_BYTES:
        return False
    lowered = body.lower()
    return all(marker in lowered for marker in F5_REJECTION_MARKERS)


@dataclass
class _KeywordScan:
    """What one pass over a CRN's keyword search found."""

    # The CRN's own raw row, if any page had it.
    match: Optional[Dict] = None
    # totalCount, if every page agreed on it.
    total: Optional[int] = None
    # Why the pages do not prove the CRN absent; empty when they do.
    problem: str = ""


@dataclass
class _TermSession:
    http: requests.Session
    session_id: str
    started_at: float
    # True once a search has run, meaning the next one needs a reset first.
    dirty: bool = False


class BannerClient:
    """A small, explicit client for the Banner 9 class search.

    `throttle` is called before every HTTP request so the caller's pacer sees
    the true request count. `http_factory` and `clock` are injectable for tests.
    """

    def __init__(
        self,
        base_url: Optional[str] = None,
        user_agent: Optional[str] = None,
        throttle: Optional[Callable[[], object]] = None,
        timeout: float = 20.0,
        proxy_url: Optional[str] = None,
        http_factory: Callable[[], requests.Session] = requests.Session,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.base_url = (base_url or settings.BANNER_BASE_URL).rstrip("/")
        self.user_agent = user_agent or settings.USER_AGENT
        self.throttle = throttle
        self.timeout = timeout
        self.proxy_url = proxy_url
        self.http_factory = http_factory
        self.clock = clock
        self._sessions: Dict[str, _TermSession] = {}
        self._anonymous: Optional[requests.Session] = None
        # Every HTTP request this client has issued, for per-sweep accounting.
        self.request_count = 0

    # --- Transport ----------------------------------------------------------

    def _new_http(self) -> requests.Session:
        http = self.http_factory()
        http.headers.update({
            "User-Agent": self.user_agent,
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        })
        if self.proxy_url:
            http.proxies = {"http": self.proxy_url, "https": self.proxy_url}
        return http

    def _request(
        self,
        http: requests.Session,
        method: str,
        path: str,
        *,
        params: Optional[Dict] = None,
        data: Optional[Dict] = None,
        expect_json: bool = True,
    ):
        """Issue one paced request. Returns decoded JSON (or text) or raises BannerError."""
        if self.throttle is not None:
            self.throttle()
        self.request_count += 1

        url = f"{self.base_url}{path}"
        try:
            response = http.request(
                method, url, params=params, data=data,
                timeout=self.timeout, allow_redirects=False,
            )
        except requests.RequestException as exc:
            # Read timeouts and dropped connections are how a throttle tends to
            # escalate once it stops answering politely.
            raise BannerError(CheckStatus.NETWORK_ERROR, f"{path}: {exc}") from exc

        status = response.status_code
        if status in BLOCKED_STATUS_CODES:
            raise BannerError(CheckStatus.BLOCKED, f"{path}: HTTP {status}")

        if 300 <= status < 400:
            # Banner sends a lost or unauthorised session to a login or error
            # page rather than failing, so a redirect is never a real answer.
            location = response.headers.get("Location", "")
            raise BannerError(
                CheckStatus.PARSE_FAILED, f"{path}: HTTP {status} redirect to {location or '?'}"
            )

        if status >= 400:
            raise BannerError(CheckStatus.NETWORK_ERROR, f"{path}: HTTP {status}")

        body = response.text or ""
        if looks_like_f5_rejection(body):
            raise BannerError(CheckStatus.BLOCKED, f"{path}: F5 'request rejected' page")

        if not expect_json:
            return body

        try:
            return json.loads(body)
        except ValueError:
            snippet = " ".join(body[:120].split())
            raise BannerError(
                CheckStatus.PARSE_FAILED, f"{path}: non-JSON response ({len(body)} bytes): {snippet!r}"
            )

    # --- Session ------------------------------------------------------------

    def _ensure_session(self, term_code: str, headroom: float = 0.0) -> _TermSession:
        """A live session for the term with at least `headroom` seconds of life left."""
        session = self._sessions.get(term_code)
        if session is not None and self.clock() - session.started_at < SESSION_MAX_AGE_SECONDS - headroom:
            return session
        return self._start_session(term_code)

    def _start_session(self, term_code: str) -> _TermSession:
        self._drop_session(term_code)
        http = self._new_http()
        session_id = uuid.uuid4().hex
        try:
            payload = self._request(
                http, "POST", "/ssb/term/search",
                params={"mode": "search"},
                data={"term": term_code, "uniqueSessionId": session_id},
            )
        except BannerError:
            http.close()
            raise
        if not isinstance(payload, dict) or "fwdURL" not in payload:
            http.close()
            raise BannerError(
                CheckStatus.PARSE_FAILED,
                f"term/search for {term_code} answered {str(payload)[:120]!r}, expected fwdURL",
            )
        session = _TermSession(http=http, session_id=session_id, started_at=self.clock())
        self._sessions[term_code] = session
        return session

    def _drop_session(self, term_code: str) -> None:
        session = self._sessions.pop(term_code, None)
        if session is not None:
            session.http.close()

    def _search(
        self, term_code: str, criteria: Dict, page_offset: int, page_size: int, headroom: float = 0.0
    ) -> Dict:
        """One searchResults page inside a valid session.

        Re-initialises once if Banner reports the session lost. Raises
        BannerError on anything it cannot classify as a real result.
        """
        for attempt in (1, 2):
            session = self._ensure_session(term_code, headroom=headroom)
            if session.dirty and page_offset == 0:
                self._request(
                    session.http, "POST", "/ssb/classSearch/resetDataForm",
                    data={}, expect_json=False,
                )
                session.dirty = False

            params = dict(criteria)
            params.update({
                "txt_term": term_code,
                "uniqueSessionId": session.session_id,
                "pageOffset": page_offset,
                "pageMaxSize": page_size,
                "sortColumn": "subjectDescription",
                "sortDirection": "asc",
            })
            payload = self._request(session.http, "GET", "/ssb/searchResults/searchResults", params=params)
            session.dirty = True

            if not isinstance(payload, dict):
                raise BannerError(
                    CheckStatus.PARSE_FAILED, f"searchResults answered a {type(payload).__name__}"
                )
            for key in ("success", "totalCount", "data"):
                if key not in payload:
                    raise BannerError(CheckStatus.PARSE_FAILED, f"searchResults missing {key!r}")
            if payload.get("success") is not True:
                raise BannerError(CheckStatus.PARSE_FAILED, "searchResults success is not true")

            if payload.get("pathMode") != "search":
                # The session-lost signature. Never a statement about the section.
                self._drop_session(term_code)
                if attempt == 1:
                    logger.info("Banner session for term %s lost; re-initialising.", term_code)
                    continue
                raise BannerError(
                    CheckStatus.PARSE_FAILED,
                    "searchResults still reports no session (pathMode null) after re-initialising",
                )

            if not isinstance(payload["totalCount"], int) or not (
                payload["data"] is None or isinstance(payload["data"], list)
            ):
                raise BannerError(CheckStatus.PARSE_FAILED, "searchResults has an unexpected shape")
            return payload

        raise AssertionError("unreachable")

    # --- Public API -----------------------------------------------------------

    def get_terms(self, max_terms: int = 30) -> List[Term]:
        """Terms Banner offers, newest first. Needs no session."""
        if self._anonymous is None:
            self._anonymous = self._new_http()
        payload = self._request(
            self._anonymous, "GET", "/ssb/classSearch/getTerms",
            params={"searchTerm": "", "offset": 1, "max": max_terms},
        )
        try:
            return parse_terms(payload)
        except ValueError as exc:
            raise BannerError(CheckStatus.PARSE_FAILED, f"getTerms: {exc}") from exc

    def get_section(self, term_code: str, crn: str, page_size: int = BANNER_PAGE_SIZE) -> BannerResult:
        """Look one CRN up. Never raises for Banner-side problems.

        Banner ignores txt_crn, so this is a keyword search, and the keyword
        matches course numbers and titles too: on 2026-12-10 CRN 16400 (NUTR
        30300) came back 33rd of 35, behind every CM and ME 16400 section.
        So the lookup pages until it reads the CRN or runs out of matches,
        and reports SECTION_GONE only on proof: a valid session answering
        totalCount 0, or one session serving every one of totalCount distinct
        rows without the CRN, on a fresh session (stale search state looks
        exactly like that). Anything short of proof is INCONCLUSIVE.
        """
        crn = str(crn).strip()
        try:
            for attempt in (1, 2):
                scan = self._scan_keyword(term_code, crn, page_size)

                if scan.match is not None:
                    try:
                        section = parse_section(scan.match)
                    except ValueError as exc:
                        return BannerResult(CheckStatus.PARSE_FAILED, detail=f"CRN {crn}: {exc}")
                    return BannerResult(CheckStatus.OK, section=section)

                if not scan.problem and scan.total == 0:
                    return BannerResult(
                        CheckStatus.SECTION_GONE,
                        detail=f"no section {crn} in term {term_code} (valid session)",
                    )

                # Other sections, or a partial answer. Start a clean session
                # once before believing either.
                self._drop_session(term_code)
                if attempt == 2:
                    if scan.problem:
                        return BannerResult(
                            CheckStatus.INCONCLUSIVE,
                            detail=f"keyword search for {crn} proves nothing: {scan.problem}",
                        )
                    return BannerResult(
                        CheckStatus.SECTION_GONE,
                        detail=(
                            f"keyword search for {crn} returned all {scan.total} matching "
                            f"section(s), none of them CRN {crn}"
                        ),
                    )
        except BannerError as exc:
            return BannerResult(exc.status, detail=exc.detail)

        raise AssertionError("unreachable")

    def _scan_keyword(self, term_code: str, crn: str, page_size: int) -> "_KeywordScan":
        """Page a CRN's keyword search until the CRN turns up or the matches
        run out, noting anything that keeps the pages from proving absence.

        Raises BannerError if a page fails outright.
        """
        scan = _KeywordScan()
        totals = set()
        sessions = set()
        crns = []
        offset = 0
        for _ in range(GET_SECTION_MAX_PAGES):
            payload = self._search(
                term_code, {"txt_keywordlike": crn}, page_offset=offset, page_size=page_size,
            )
            sessions.add(self._sessions[term_code].session_id)
            total = payload["totalCount"]
            totals.add(total)
            rows = payload.get("data") or []
            for row in rows:
                if row_crn(row) == crn:
                    scan.match = row
                    return scan
            crns.extend(row_crn(row) for row in rows)
            offset += len(rows)
            if not rows or offset >= total:
                break
        else:
            scan.problem = f"more than {GET_SECTION_MAX_PAGES} pages of matches"
            return scan

        scan.total = next(iter(totals)) if len(totals) == 1 else None
        readable = {c for c in crns if c is not None}
        if len(sessions) > 1:
            scan.problem = "the session was re-initialised mid-search"
        elif scan.total is None:
            scan.problem = f"totalCount changed mid-search ({sorted(totals)})"
        elif len(crns) != scan.total:
            scan.problem = f"read {len(crns)} of {scan.total} matching sections"
        elif len(readable) != len(crns):
            scan.problem = f"{len(crns)} rows but {len(readable)} distinct readable CRNs"
        return scan

    def iter_listing_pages(
        self,
        term_code: str,
        subjects: Sequence[str],
        course_number: Optional[str] = None,
        page_size: int = BANNER_PAGE_SIZE,
    ) -> Iterator[ListingPage]:
        """Raw pages of one listing - several subjects, or one subject's course
        number - paging until Banner's totalCount.

        Raises BannerError if a page fails, a page comes back empty before
        totalCount, or a row belongs to a subject or course number that was
        not asked for (stale search state). Whether the pages add up to a
        complete listing - one session, one totalCount, every CRN once - is
        the caller's call, because only the caller knows what it is about to
        conclude from it.
        """
        wanted = tuple(dict.fromkeys(s.strip().upper() for s in subjects if s and s.strip()))
        if not wanted:
            raise ValueError("a listing needs at least one subject")
        if course_number is not None and len(wanted) != 1:
            raise ValueError("a course-number listing takes exactly one subject")
        # A comma list is the only multi-subject form Banner honours; a
        # repeated parameter answers a valid, empty listing.
        criteria = {"txt_subject": ",".join(wanted)}
        if course_number is not None:
            criteria["txt_courseNumber"] = course_number
        label = ",".join(wanted) + (f" {course_number}" if course_number else "")

        offset = 0
        total: Optional[int] = None
        while total is None or offset < total:
            payload = self._search(
                term_code, criteria, page_offset=offset, page_size=page_size,
                headroom=LISTING_SESSION_HEADROOM_SECONDS if offset == 0 else 0.0,
            )
            rows = payload.get("data") or []
            total = payload["totalCount"]
            if not rows:
                if offset < total:
                    raise BannerError(
                        CheckStatus.PARSE_FAILED,
                        f"{label} listing stopped at {offset} of {total} sections",
                    )
                if offset == 0:
                    # A valid session found nothing: an empty, complete listing.
                    yield ListingPage(
                        offset=0, total=total, rows=[],
                        session_id=self._sessions[term_code].session_id,
                    )
                break
            for row in rows:
                if not isinstance(row, dict):
                    continue
                subject = _unescape(row.get("subject")).upper()
                number = _unescape(row.get("courseNumber")).upper()
                wrong_subject = bool(subject) and subject not in wanted
                wrong_number = course_number is not None and bool(number) and number != course_number
                if wrong_subject or wrong_number:
                    raise BannerError(
                        CheckStatus.PARSE_FAILED,
                        f"search for {label} returned {subject} {number} "
                        f"(CRN {row_crn(row)}); search state is stale",
                    )
            yield ListingPage(
                offset=offset, total=total, rows=rows,
                session_id=self._sessions[term_code].session_id,
            )
            offset += len(rows)

    def iter_subject_sections(
        self, term_code: str, subject: str, page_size: int = BANNER_PAGE_SIZE
    ) -> Iterator[SectionSnapshot]:
        """Every section of one subject, strictly.

        Raises BannerError if a page fails, a row does not parse, or the
        pages do not add up to one consistent listing of totalCount distinct
        sections, so a caller never mistakes a partial listing for the whole
        subject.
        """
        subject = subject.strip().upper()
        totals = set()
        seen = set()
        for page in self.iter_listing_pages(term_code, [subject], page_size=page_size):
            totals.add(page.total)
            for row in page.rows:
                try:
                    section = parse_section(row)
                except ValueError as exc:
                    raise BannerError(CheckStatus.PARSE_FAILED, f"{subject} row: {exc}") from exc
                if section.crn in seen:
                    raise BannerError(
                        CheckStatus.PARSE_FAILED,
                        f"{subject} listing repeated CRN {section.crn}; the listing shifted mid-paging",
                    )
                seen.add(section.crn)
                yield section
        if len(totals) > 1:
            raise BannerError(
                CheckStatus.PARSE_FAILED,
                f"{subject} totalCount changed mid-paging ({sorted(totals)})",
            )

    def fetch_subject_sections(self, term_code: str, subject: str) -> List[SectionSnapshot]:
        """`iter_subject_sections`, materialised. All or nothing."""
        return list(self.iter_subject_sections(term_code, subject))

    def sibling(self) -> "BannerClient":
        """A second client with the same configuration and its own sessions.

        A Banner session holds one search at a time, so work that must not
        disturb a listing in progress needs a session of its own.
        """
        return BannerClient(
            base_url=self.base_url,
            user_agent=self.user_agent,
            throttle=self.throttle,
            timeout=self.timeout,
            proxy_url=self.proxy_url,
            http_factory=self.http_factory,
            clock=self.clock,
        )

    def close(self) -> None:
        for term_code in list(self._sessions):
            self._drop_session(term_code)
        if self._anonymous is not None:
            self._anonymous.close()
            self._anonymous = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()
