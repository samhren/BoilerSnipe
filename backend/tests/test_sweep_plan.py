"""Tests for grouping tracked courses into Banner listings (app.sweep_plan)."""

import json
from pathlib import Path

import pytest

from app import models
from app.sweep_plan import (
    SectionCounts,
    SweepGroup,
    load_section_counts,
    pages_for,
    plan_for_courses,
    plan_sweep,
    requests_for,
    split_course_code,
)

SPRING = "202720"
FALL = "202710"

# Sections per subject in term 202710, measured live on 2026-12-10 from one
# complete multi-subject listing (21,714 sections, 159 subjects): the 50
# largest, a stand-in for the production tracked-subject mix.
STAND_IN_202710 = json.loads(
    (Path(__file__).parent / "fixtures" / "banner" / "subject_counts_202710.json").read_text()
)


def counts(subjects=None, courses=None):
    return SectionCounts(subjects=dict(subjects or {}), courses=dict(courses or {}))


def test_split_course_code():
    assert split_course_code("CS 18000") == ("CS", "18000")
    assert split_course_code("ece 2k001") == ("ECE", "2K001")
    assert split_course_code("CS18000") is None
    assert split_course_code("CS 180 00") is None
    assert split_course_code("") is None
    assert split_course_code(None) is None
    assert split_course_code("C&S 18000") is None


def test_cost_model():
    assert pages_for(0) == 1, "an empty listing still costs a request"
    assert pages_for(500) == 1
    assert pages_for(501) == 2
    assert requests_for(1088) == 1 + 3


def test_small_subjects_share_one_listing_per_term():
    plan = plan_sweep(
        [(SPRING, "CS", "18000"), (SPRING, "MA", "26100"), (SPRING, "CS", "25100"),
         (FALL, "MA", "16500"), (FALL, "PHYS", "17200")],
        counts(
            {(SPRING, "CS"): 120, (SPRING, "MA"): 200, (FALL, "MA"): 210, (FALL, "PHYS"): 90},
            {(SPRING, "CS", "18000"): 40, (SPRING, "CS", "25100"): 17, (SPRING, "MA", "26100"): 30,
             (FALL, "MA", "16500"): 60, (FALL, "PHYS", "17200"): 25},
        ),
    )

    assert plan.groups == [
        SweepGroup(FALL, ("MA", "PHYS"), None, 300),
        SweepGroup(SPRING, ("CS", "MA"), None, 320),
    ]
    assert plan.estimated_requests == 4


def test_a_lone_course_is_cheaper_to_list_by_course_number():
    """Same requests as listing its whole subject, a fraction of the rows."""
    plan = plan_sweep(
        [(FALL, "MA", "16500")],
        counts({(FALL, "MA"): 210}, {(FALL, "MA", "16500"): 60}),
    )

    assert plan.groups == [SweepGroup(FALL, ("MA",), "16500", 60)]
    assert plan.estimated_requests == 2


def test_a_huge_subject_with_one_tracked_course_is_fetched_by_course_number():
    plan = plan_sweep(
        [(SPRING, "ECE", "20001"), (SPRING, "CS", "18000"), (SPRING, "MA", "26100")],
        counts(
            {(SPRING, "ECE"): 1088, (SPRING, "CS"): 300, (SPRING, "MA"): 150},
            {(SPRING, "ECE", "20001"): 6},
        ),
    )

    assert plan.groups == [
        SweepGroup(SPRING, ("CS", "MA"), None, 450),
        SweepGroup(SPRING, ("ECE",), "20001", 6),
    ]
    # 2 + 2 requests, against 1 + 4 for one listing of all 1,538 sections.
    assert plan.estimated_requests == 4


def test_a_big_subject_with_many_tracked_courses_stays_in_the_listing():
    tracked = [(SPRING, "ECE", str(20000 + i)) for i in range(5)] + [(SPRING, "CS", "18000")]
    plan = plan_sweep(tracked, counts({(SPRING, "ECE"): 1088, (SPRING, "CS"): 300}))

    assert [g.subjects for g in plan.groups] == [("CS", "ECE")]


def test_equal_request_counts_prefer_fetching_fewer_rows():
    # One listing of 950 rows is 1 + 2 requests; a 450-row listing plus a
    # course-number query is 2 + 2, so it must not split. With 1,000 rows in
    # the big subject the split is 2 + 2 against 1 + 3: equal requests, far
    # fewer rows, so it splits. (CS has two tracked courses, so listing it
    # whole stays cheaper than two course-number queries.)
    no_split = plan_sweep(
        [(SPRING, "ECE", "20001"), (SPRING, "CS", "18000")],
        counts({(SPRING, "ECE"): 500, (SPRING, "CS"): 450}),
    )
    assert len(no_split.groups) == 1

    split = plan_sweep(
        [(SPRING, "ECE", "20001"), (SPRING, "CS", "18000"), (SPRING, "CS", "25100")],
        counts({(SPRING, "ECE"): 1000, (SPRING, "CS"): 450}, {(SPRING, "ECE", "20001"): 3}),
    )
    assert [(g.subjects, g.course_number) for g in split.groups] == [(("CS",), None), (("ECE",), "20001")]


def test_a_lone_tracked_course_in_a_lone_subject_needs_no_listing_of_everything():
    plan = plan_sweep(
        [(SPRING, "ECE", "20001")],
        counts({(SPRING, "ECE"): 1088}, {(SPRING, "ECE", "20001"): 6}),
    )

    assert plan.groups == [SweepGroup(SPRING, ("ECE",), "20001", 6)]
    assert plan.estimated_requests == 2


def test_unknown_sizes_fall_back_to_the_tracked_courses():
    plan = plan_sweep([(SPRING, "NEW", "10000"), (SPRING, "NEW", "20000")], counts())

    assert plan.groups == [SweepGroup(SPRING, ("NEW",), None, 2)]


def test_no_tracked_courses_plans_nothing():
    plan = plan_sweep([], counts())
    assert plan.groups == [] and plan.estimated_requests == 0


def test_groups_cover_exactly_their_courses():
    merged = SweepGroup(SPRING, ("CS", "MA"))
    course = SweepGroup(SPRING, ("ECE",), "20001")

    assert merged.covers(SPRING, "CS", "99999")
    assert not merged.covers(FALL, "CS", "18000")
    assert not merged.covers(SPRING, "ECE", "20001")
    assert course.covers(SPRING, "ECE", "20001")
    assert not course.covers(SPRING, "ECE", "20002")


def test_stand_in_production_mix_is_a_few_dozen_requests():
    """647 tracked courses across the 50 biggest Fall 2026 subjects.

    The per-CRN walk spent two requests per course: ~1,300 per sweep.
    """
    assert len(STAND_IN_202710) == 50
    subjects = {(FALL, s): n for s, n in STAND_IN_202710.items()}
    names = sorted(STAND_IN_202710)
    tracked = [(FALL, names[i % 50], str(10000 + i)) for i in range(647)]

    plan = plan_sweep(tracked, counts(subjects))

    assert sum(STAND_IN_202710.values()) == 17447
    assert len(plan.groups) == 1
    assert plan.estimated_requests == 1 + 35


@pytest.fixture
def db(db_session):
    return db_session


def test_section_counts_come_from_the_listed_inventory(db):
    for i, code in enumerate(["CS 18000", "CS 18000", "CS 25100", "MA 26100", "bogus"]):
        db.add(models.Course(crn=str(10000 + i), course_code=code, title="x", term_code=SPRING))
    db.add(models.Course(crn="20000", course_code="CS 18000", title="x", term_code=SPRING, is_listed=False))
    db.add(models.Course(crn="30000", course_code="CS 18000", title="x", term_code=FALL))
    db.commit()

    found = load_section_counts(db, [SPRING])

    assert found.subjects == {(SPRING, "CS"): 3, (SPRING, "MA"): 1}
    assert found.courses == {(SPRING, "CS", "18000"): 2, (SPRING, "CS", "25100"): 1, (SPRING, "MA", "26100"): 1}


def test_plan_for_courses_sets_aside_codes_it_cannot_match(db):
    good = models.Course(crn="1", course_code="CS 18000", title="x", term_code=SPRING)
    odd = models.Course(crn="2", course_code="CS18000", title="x", term_code=SPRING)
    db.add_all([good, odd])
    db.commit()

    plan, unplannable = plan_for_courses(db, [good, odd])

    assert [g.subjects for g in plan.groups] == [("CS",)]
    assert unplannable == [odd]
