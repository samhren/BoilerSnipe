"""
How the seat sniper groups tracked courses into Banner queries.

The worker used to look up every tracked CRN on its own: a reset plus a
keyword search, two requests per course, so ~650 tracked courses cost ~1,300
requests and 40-80 minutes per sweep. Banner's searchResults can instead list
many sections at once, 500 per page, with the same seat fields. This module
decides which listings to ask for.

Query shapes Banner supports (verified live on 2026-12-10)
---------------------------------------------------------
- `txt_subject=CS,MA,ECE` - several subjects in one listing. totalCount is the
  sum of the subjects' sections, and paging through it is stable: one listing
  of all 159 subjects in term 202710 came back as 21,714 rows with 21,714
  distinct CRNs over 44 pages.
- `txt_subject=ECE&txt_courseNumber=20001` - one course number in one subject.
- Not supported: a repeated `txt_subject` parameter (answers a valid but empty
  listing, which would read as "every section cancelled") and a comma list of
  course numbers (answers an unrelated, larger listing). Neither is ever sent.

Cost model
----------
Every query costs one `resetDataForm` (Banner caches a session's search, so a
different search needs a reset first) plus one request per page of up to
500 rows:

    requests(group) = 1 + max(1, ceil(rows / 500))

Session initialisation (one `term/search` per term every 25 minutes) is the
same whatever the grouping, so it is left out. A term's tracked courses are
covered by at most one multi-subject listing (`merged`) plus one
course-number query per tracked course of each subject left out of it:

    cost = [merged] * (1 + ceil(sum of merged subjects' rows / 500))
         + sum over other subjects s, tracked course numbers c of s:
               1 + ceil(rows(s, c) / 500)

The objective is requests first - they are what Purdue's rate limiter counts
and what the pacer budgets - and rows fetched second, as a tie-break, because
rows are bytes and server time. Starting from "every subject merged", a local
search moves one subject in or out at a time while that strictly improves the
cost. In practice the merged listing nearly always wins: taking a subject out
saves about rows/500 requests and costs about two per tracked course number,
so only a very large subject with one or two tracked courses comes out.

Row counts come from the inventory (listed sections per subject and course in
the database). They only need to be close: the real listing always pages to
Banner's own totalCount.
"""

import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

from sqlalchemy import func
from sqlalchemy.orm import Session

from . import models


# Rows per searchResults page. 500 is what Banner's own Browse Classes page
# allows and what the inventory has always used.
BANNER_PAGE_SIZE = 500

# One reset before each different search.
RESETS_PER_GROUP = 1

# A single-CRN keyword lookup: reset plus search.
REQUESTS_PER_SINGLE_CHECK = 2


def split_course_code(course_code: Optional[str]) -> Optional[Tuple[str, str]]:
    """"CS 18000" -> ("CS", "18000"). None if it is not "<SUBJECT> <NUMBER>"."""
    parts = (course_code or "").split()
    if len(parts) != 2:
        return None
    subject, number = parts[0].upper(), parts[1].upper()
    if not subject.isalnum() or not number.isalnum():
        return None
    return subject, number


def pages_for(rows: int) -> int:
    """Pages Banner needs for a listing; an empty listing still costs one."""
    return max(1, math.ceil(max(0, rows) / BANNER_PAGE_SIZE))


def requests_for(rows: int) -> int:
    return RESETS_PER_GROUP + pages_for(rows)


@dataclass(frozen=True)
class SweepGroup:
    """One Banner listing: several whole subjects, or one subject's course number."""

    term_code: str
    subjects: Tuple[str, ...]
    course_number: Optional[str] = None
    estimated_rows: int = 0

    @property
    def estimated_pages(self) -> int:
        return pages_for(self.estimated_rows)

    @property
    def estimated_requests(self) -> int:
        return requests_for(self.estimated_rows)

    def covers(self, term_code: str, subject: str, course_number: str) -> bool:
        """Whether a complete listing of this group must contain that course's sections."""
        if term_code != self.term_code or subject not in self.subjects:
            return False
        return self.course_number is None or self.course_number == course_number

    def describe(self) -> str:
        if self.course_number is not None:
            return f"{self.term_code} {self.subjects[0]} {self.course_number}"
        if len(self.subjects) <= 6:
            return f"{self.term_code} {','.join(self.subjects)}"
        return f"{self.term_code} {len(self.subjects)} subjects"


@dataclass
class SweepPlan:
    groups: List[SweepGroup] = field(default_factory=list)

    @property
    def estimated_requests(self) -> int:
        return sum(g.estimated_requests for g in self.groups)

    @property
    def estimated_rows(self) -> int:
        return sum(g.estimated_rows for g in self.groups)

    def describe(self) -> str:
        return "; ".join(
            f"{g.describe()} (~{g.estimated_rows} rows, {g.estimated_requests} req)"
            for g in self.groups
        )


@dataclass(frozen=True)
class SectionCounts:
    """Listed section counts per (term, subject) and (term, subject, course number)."""

    subjects: Dict[Tuple[str, str], int]
    courses: Dict[Tuple[str, str, str], int]


def load_section_counts(db: Session, term_codes: Sequence[str]) -> SectionCounts:
    """Section counts from the inventory, for sizing listings."""
    subjects: Dict[Tuple[str, str], int] = {}
    courses: Dict[Tuple[str, str, str], int] = {}
    if not term_codes:
        return SectionCounts(subjects, courses)
    rows = db.query(
        models.Course.term_code, models.Course.course_code, func.count(models.Course.id)
    ).filter(
        models.Course.term_code.in_(list(term_codes)),
        models.Course.is_listed == True,
    ).group_by(models.Course.term_code, models.Course.course_code).all()
    for term_code, course_code, count in rows:
        parts = split_course_code(course_code)
        if parts is None:
            continue
        subject, number = parts
        subjects[(term_code, subject)] = subjects.get((term_code, subject), 0) + count
        courses[(term_code, subject, number)] = courses.get((term_code, subject, number), 0) + count
    return SectionCounts(subjects, courses)


def _plan_term(
    term_code: str,
    tracked: Dict[str, List[str]],
    counts: SectionCounts,
) -> List[SweepGroup]:
    """Cheapest groups for one term. `tracked` maps subject -> tracked course numbers."""
    subjects = sorted(tracked)
    course_rows = {
        (s, c): max(1, counts.courses.get((term_code, s, c), 0))
        for s in subjects for c in tracked[s]
    }
    # A subject is at least as big as the tracked courses we know are in it.
    subject_rows = {
        s: max(counts.subjects.get((term_code, s), 0), sum(course_rows[(s, c)] for c in tracked[s]))
        for s in subjects
    }
    split_cost = {
        s: (
            sum(requests_for(course_rows[(s, c)]) for c in tracked[s]),
            sum(course_rows[(s, c)] for c in tracked[s]),
        )
        for s in subjects
    }

    def cost(merged: frozenset) -> Tuple[int, int]:
        requests = rows = 0
        if merged:
            merged_rows = sum(subject_rows[s] for s in merged)
            requests += requests_for(merged_rows)
            rows += merged_rows
        for s in subjects:
            if s not in merged:
                requests += split_cost[s][0]
                rows += split_cost[s][1]
        return requests, rows

    merged = frozenset(subjects)
    best = cost(merged)
    while True:
        candidates = []
        for s in subjects:
            toggled = merged - {s} if s in merged else merged | {s}
            candidates.append((cost(toggled), s, toggled))
        candidate_cost, _, candidate = min(candidates, key=lambda item: (item[0], item[1]))
        if candidate_cost >= best:
            break
        best, merged = candidate_cost, candidate

    groups: List[SweepGroup] = []
    if merged:
        ordered = tuple(sorted(merged))
        groups.append(SweepGroup(
            term_code=term_code,
            subjects=ordered,
            estimated_rows=sum(subject_rows[s] for s in ordered),
        ))
    for s in subjects:
        if s in merged:
            continue
        for c in sorted(tracked[s]):
            groups.append(SweepGroup(
                term_code=term_code, subjects=(s,), course_number=c,
                estimated_rows=course_rows[(s, c)],
            ))
    return groups


def plan_sweep(
    tracked: Iterable[Tuple[str, str, str]],
    counts: SectionCounts,
) -> SweepPlan:
    """Group tracked (term, subject, course number) keys into the cheapest listings."""
    by_term: Dict[str, Dict[str, set]] = {}
    for term_code, subject, number in tracked:
        by_term.setdefault(term_code, {}).setdefault(subject, set()).add(number)

    plan = SweepPlan()
    for term_code in sorted(by_term):
        tracked_numbers = {s: sorted(numbers) for s, numbers in by_term[term_code].items()}
        plan.groups.extend(_plan_term(term_code, tracked_numbers, counts))
    return plan


def plan_for_courses(db: Session, courses: Iterable[models.Course]) -> Tuple[SweepPlan, List[models.Course]]:
    """Plan a sweep over these courses. Returns (plan, courses no listing can cover).

    A course whose code does not split into subject and number cannot be
    matched to a listing, so it is checked on its own by CRN instead.
    """
    keys = []
    unplannable = []
    for course in courses:
        parts = split_course_code(course.course_code)
        if parts is None:
            unplannable.append(course)
            continue
        keys.append((course.term_code, parts[0], parts[1]))
    term_codes = sorted({term for term, _, _ in keys})
    return plan_sweep(keys, load_section_counts(db, term_codes)), unplannable
