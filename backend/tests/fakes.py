"""Test doubles for the Banner 9 host.

`FakeBanner` behaves like the real endpoints closely enough to exercise the
client's session handling: term/search registers a session id, searchResults
answers the "session lost" shape (`pathMode: null`) for an unregistered id,
and resetDataForm answers "true". Search answers come from a scripted queue,
falling back to `default_search` once it is empty.
"""

import copy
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
    row = copy.deepcopy(load_json("keyword_13117.json")["data"][0])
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
