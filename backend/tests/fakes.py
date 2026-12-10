"""Test doubles for the Banner 9 host.

`FakeBanner` behaves like the real endpoints closely enough to exercise the
client's session handling: term/search registers a session id, searchResults
answers the "session lost" shape (`pathMode: null`) for an unregistered id,
and resetDataForm answers "true". Search answers come from a scripted queue,
falling back to `default_search` once it is empty.

`CatalogBanner` answers searches from an in-memory catalog instead, with
Banner's per-cookie search caching, comma-list subjects and paging, for tests
of the sniper's grouped sweeps.
"""

import copy
import functools
import json
from pathlib import Path
from typing import Callable, List, Optional

import requests


FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures" / "banner"
BASE_MARKER = "/StudentRegistrationSsb"

F5_REJECTION_PAGE = (
    "<html><head><title>Request Rejected</title></head><body>"
    "The requested URL was rejected. Please consult with your administrator."
    "<br><br>Your support ID is: 4418290127734892115<br><br>"
    "<a href='javascript:history.back();'>[Go Back]</a></body></html>"
)

NON_JSON_PAGE = "<html><body>" + ("<p>Banner maintenance</p>" * 200) + "</body></html>"


def load_json(name: str):
    return json.loads((FIXTURE_DIR / name).read_text(encoding="utf-8"))


class FakeResponse:
    """Stand-in for `requests.Response` covering what the client touches."""

    def __init__(self, status_code=200, text="", headers=None, json_body=None):
        if json_body is not None:
            text = json.dumps(json_body)
        self.status_code = status_code
        self.text = text
        self.headers = headers or {}


def section_row(
    crn: str,
    *,
    capacity: int = 27,
    enrolled: int = 27,
    available: Optional[int] = None,
    cross_list: Optional[str] = None,
    cross_available: Optional[int] = None,
    subject: str = "CS",
    course_number: str = "15900",
    term: str = "202720",
) -> dict:
    """A real searchResults row (CRN 13117) with the seat fields rewritten."""
    row = copy.deepcopy(_template_row())
    row.update({
        "courseReferenceNumber": str(crn),
        "subject": subject,
        "courseNumber": course_number,
        "subjectCourse": f"{subject}{course_number}",
        "term": term,
        "maximumEnrollment": capacity,
        "enrollment": enrolled,
        "seatsAvailable": capacity - enrolled if available is None else available,
        "crossList": cross_list,
        "crossListCapacity": capacity if cross_list else None,
        "crossListAvailable": cross_available,
        "crossListCount": None if cross_available is None else capacity - cross_available,
    })
    return row


@functools.lru_cache(maxsize=None)
def _template_row() -> dict:
    return load_json("keyword_13117.json")["data"][0]


def search_payload(rows: List[dict], total: Optional[int] = None, path_mode: Optional[str] = "search") -> dict:
    payload = copy.deepcopy(load_json("keyword_no_match.json"))
    payload["data"] = rows
    payload["totalCount"] = len(rows) if total is None else total
    payload["sectionsFetchedCount"] = payload["totalCount"]
    payload["pathMode"] = path_mode
    return payload


def echo_seats(**kwargs) -> Callable[[dict], dict]:
    """A search answer that returns a row for whichever CRN was asked for."""
    def answer(params):
        return search_payload([section_row(params["txt_keywordlike"], **kwargs)])
    return answer


class FakeBanner:
    """Routes Banner 9 requests the way the real host does."""

    def __init__(self, search=None, default_search=None, terms=None):
        self.search_queue = list(search or [])
        self.default_search = default_search
        self.terms = terms
        self.init_queue: list = []
        self.reset_queue: list = []
        self.calls: list = []
        self.sessions: set = set()
        self.headers: dict = {}
        self.proxies: dict = {}

    # Acts as BannerClient's http_factory.
    def __call__(self):
        return self

    def close(self):
        pass

    @property
    def searches(self) -> List[dict]:
        return [params for method, path, params, data in self.calls if path.endswith("searchResults")]

    @property
    def searched_crns(self) -> List[str]:
        return [p.get("txt_keywordlike") for p in self.searches]

    def paths(self) -> List[str]:
        return [path for _, path, _, _ in self.calls]

    @staticmethod
    def _resolve(item, params):
        if callable(item):
            item = item(params)
        if isinstance(item, BaseException):
            raise item
        if isinstance(item, FakeResponse):
            return item
        return FakeResponse(200, json_body=item)

    def request(self, method, url, params=None, data=None, **kwargs):
        path = url.split(BASE_MARKER, 1)[1]
        params = dict(params or {})
        data = dict(data or {})
        self.calls.append((method, path, params, data))

        if path == "/ssb/term/search":
            if self.init_queue:
                return self._resolve(self.init_queue.pop(0), params)
            self.sessions.add(data.get("uniqueSessionId"))
            return FakeResponse(200, json_body={"fwdURL": "/StudentRegistrationSsb/ssb/classSearch/classSearch"})

        if path == "/ssb/classSearch/resetDataForm":
            if self.reset_queue:
                return self._resolve(self.reset_queue.pop(0), params)
            return FakeResponse(200, "true")

        if path == "/ssb/classSearch/getTerms":
            if isinstance(self.terms, (FakeResponse, BaseException)) or callable(self.terms):
                return self._resolve(self.terms, params)
            return FakeResponse(200, json_body=self.terms if self.terms is not None else load_json("terms.json"))

        if path == "/ssb/searchResults/searchResults":
            if params.get("uniqueSessionId") not in self.sessions:
                return FakeResponse(200, json_body=load_json("session_lost.json"))
            if self.search_queue:
                item = self.search_queue.pop(0)
            elif self.default_search is not None:
                item = self.default_search
            else:
                raise AssertionError(f"unexpected extra search {params}")
            return self._resolve(item, params)

        raise AssertionError(f"unexpected request {method} {path}")


def blocked_429():
    return FakeResponse(429, "")


def network_error():
    return requests.exceptions.ReadTimeout("read timed out")


# --- A catalog-backed Banner ------------------------------------------------

PAGING_PARAMS = ("pageOffset", "pageMaxSize", "uniqueSessionId", "sortColumn", "sortDirection")


class _CookieJar:
    """One `requests.Session` as Banner sees it: a cookie that term/search
    binds to a session id, and that caches one search until a reset."""

    def __init__(self, banner: "CatalogBanner"):
        self.banner = banner
        self.headers: dict = {}
        self.proxies: dict = {}
        self.session_id: Optional[str] = None
        self.cached: Optional[dict] = None

    def request(self, method, url, params=None, data=None, **kwargs):
        return self.banner.handle(self, method, url, params, data)

    def close(self):
        pass


class CatalogBanner:
    """Serves searchResults from an in-memory catalog, the way Banner does.

    - term/search binds the cookie to a session id.
    - searchResults with an unknown session id answers the "session lost"
      shape (`pathMode: null`); `expire_sessions()` simulates the timeout.
    - A search with different criteria and no reset in between answers the
      cached search again, as the real host does, so a client that forgets a
      reset gets the wrong data here too.
    - txt_subject takes a comma list; a repeated txt_subject parameter answers
      a valid, empty listing; txt_courseNumber matches exactly.
    - `faults` holds callables `(params) -> answer or None`, consulted before
      every searchResults; the first non-None answer is served instead, and
      that fault is used up.
    """

    def __init__(self, catalog: Optional[List[dict]] = None):
        self.catalog: List[dict] = list(catalog or [])
        self.faults: list = []
        self.calls: list = []
        self.live_sessions: set = set()
        self.jars: List[_CookieJar] = []

    # Acts as BannerClient's http_factory: each new requests.Session is a new cookie.
    def __call__(self):
        jar = _CookieJar(self)
        self.jars.append(jar)
        return jar

    @property
    def searches(self) -> List[dict]:
        return [params for _, path, params, _ in self.calls if path.endswith("searchResults")]

    @property
    def searched_crns(self) -> List[str]:
        return [p["txt_keywordlike"] for p in self.searches if "txt_keywordlike" in p]

    @property
    def listing_searches(self) -> List[dict]:
        return [p for p in self.searches if "txt_subject" in p]

    def paths(self) -> List[str]:
        return [path for _, path, _, _ in self.calls]

    def reset_calls(self) -> None:
        self.calls.clear()

    def expire_sessions(self) -> None:
        self.live_sessions.clear()

    def row(self, crn: str) -> dict:
        return next(r for r in self.catalog if r["courseReferenceNumber"] == crn)

    def set_enrolled(self, crn: str, enrolled: int) -> None:
        row = self.row(crn)
        row["enrollment"] = enrolled
        row["seatsAvailable"] = row["maximumEnrollment"] - enrolled

    def remove(self, crn: str) -> None:
        self.catalog = [r for r in self.catalog if r["courseReferenceNumber"] != crn]

    @staticmethod
    def _matches(row, criteria) -> bool:
        if row.get("term") != criteria.get("txt_term"):
            return False
        if "txt_keywordlike" in criteria:
            # Like the real host, a keyword matches course numbers and titles
            # as well as CRNs: CRN 16400 also finds every "CM 16400" section.
            keyword = str(criteria["txt_keywordlike"])
            return (
                row["courseReferenceNumber"] == keyword
                or row["courseNumber"] == keyword
                or keyword.lower() in row["courseTitle"].lower()
            )
        subjects = criteria.get("txt_subject")
        if isinstance(subjects, (list, tuple)):
            return False  # Banner answers a repeated parameter with nothing.
        if subjects is not None and row["subject"] not in str(subjects).split(","):
            return False
        number = criteria.get("txt_courseNumber")
        if number is not None and row["courseNumber"] != str(number):
            return False
        return True

    def handle(self, jar: _CookieJar, method, url, params, data):
        path = url.split(BASE_MARKER, 1)[1]
        params = dict(params or {})
        data = dict(data or {})
        self.calls.append((method, path, params, data))

        if path == "/ssb/term/search":
            jar.session_id = data.get("uniqueSessionId")
            jar.cached = None
            self.live_sessions.add(jar.session_id)
            return FakeResponse(200, json_body={"fwdURL": "/StudentRegistrationSsb/ssb/classSearch/classSearch"})

        if path == "/ssb/classSearch/resetDataForm":
            jar.cached = None
            return FakeResponse(200, "true")

        if path != "/ssb/searchResults/searchResults":
            raise AssertionError(f"unexpected request {method} {path}")

        for fault in list(self.faults):
            answer = fault(params)
            if answer is not None:
                self.faults.remove(fault)
                return FakeBanner._resolve(answer, params)

        session_id = params.get("uniqueSessionId")
        if session_id not in self.live_sessions or session_id != jar.session_id:
            return FakeResponse(200, json_body=load_json("session_lost.json"))

        if jar.cached is None:
            jar.cached = {k: v for k, v in params.items() if k not in PAGING_PARAMS}
        matched = [row for row in self.catalog if self._matches(row, jar.cached)]
        offset = int(params.get("pageOffset", 0))
        size = int(params.get("pageMaxSize", 10))
        return FakeResponse(200, json_body=search_payload(
            copy.deepcopy(matched[offset:offset + size]), total=len(matched),
        ))


def fault_once(predicate: Callable[[dict], bool], answer) -> Callable[[dict], object]:
    """A CatalogBanner fault: serve `answer` for the first search matching `predicate`."""
    def fault(params):
        return answer if predicate(params) else None
    return fault


def listing_page(offset: int, subject: Optional[str] = None) -> Callable[[dict], bool]:
    """Matches a listing search for the page at `offset` (of `subject`'s listing)."""
    def predicate(params):
        if "txt_subject" not in params or int(params.get("pageOffset", 0)) != offset:
            return False
        return subject is None or subject in str(params["txt_subject"]).split(",")
    return predicate
