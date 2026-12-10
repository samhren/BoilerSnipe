"""Tests for the Banner 9 inventory: field mapping and safe delisting."""

import copy

from app import models
from workers.inventory_scraper import InventoryScraper, section_to_course
from workers.purdue_banner import BannerClient, parse_section
from tests.fakes import FakeBanner, FakeResponse, load_json, search_payload, section_row


def ece(crn):
    rows = load_json("subject_ece_page0.json")["data"]
    return copy.deepcopy(next(r for r in rows if r["courseReferenceNumber"] == crn))


def mapped(row):
    return section_to_course(parse_section(row), "202720", "Spring 2027")


# --- Mapping --------------------------------------------------------------

def test_lecture_maps_like_the_old_inventory():
    course = mapped(ece("29046"))

    assert course == {
        "crn": "29046",
        "course_code": "ECE 30834",
        "title": "Fundamentals Of Computer Graphics",
        "section": "001",
        "instructor": "Aniket Bera",
        "time": "3:00 pm - 4:15 pm",
        "days": "TR",
        "schedule_type": "Lecture",
        "term_code": "202720",
        "term_name": "Spring 2027",
        "seats_capacity": 120,
        "seats_enrolled": 35,
        "seats_remaining": 38,
    }


def test_thursday_is_r_and_days_are_in_week_order():
    row = ece("29046")
    meeting = row["meetingsFaculty"][0]["meetingTime"]
    meeting.update({"monday": True, "wednesday": True, "friday": True, "saturday": True, "sunday": True})
    assert mapped(row)["days"] == "MTWRFSU"


def test_titles_are_unescaped():
    assert mapped(ece("24813"))["title"] == "Introduction To Nanotechnology And Quantum Science & Technology"


def test_a_section_without_a_meeting_time_is_tba():
    course = mapped(ece("58891"))
    assert (course["time"], course["days"]) == ("TBA", "TBA")
    assert course["schedule_type"] == "Experiential"


def test_the_first_meeting_with_a_time_is_used():
    """CRN 13648 has a timed Friday meeting and an untimed second one."""
    course = mapped(ece("13648"))
    assert (course["time"], course["days"]) == ("9:30 am - 10:20 am", "F")


def test_primary_instructor_wins_over_list_order():
    row = ece("20400")
    row["faculty"] = list(reversed(row["faculty"]))
    assert row["faculty"][0]["primaryIndicator"] is False
    assert mapped(row)["instructor"] == "Arya Deepak Keni"


def test_first_instructor_when_none_is_primary():
    row = ece("20400")
    for person in row["faculty"]:
        person["primaryIndicator"] = False
    assert mapped(row)["instructor"] == "Arya Deepak Keni"


def test_no_instructor_is_tba():
    row = load_json("subject_cs18000.json")["data"][0]
    assert row["faculty"] == []
    course = mapped(row)
    assert course["instructor"] == "TBA"
    assert course["section"] == "001"
    assert course["time"] == "3:30 pm - 5:20 pm"
    assert course["days"] == "T"
    assert course["schedule_type"] == "Laboratory"


def test_the_weekly_schedule_can_parse_the_time_format():
    """WeeklySchedule.jsx splits on ' - ', then on ' ', then on ':'."""
    start, end = mapped(ece("29046"))["time"].split(" - ")
    for part in (start, end):
        clock, modifier = part.split(" ")
        hours, minutes = clock.split(":")
        assert modifier in ("am", "pm")
        assert 1 <= int(hours) <= 12 and 0 <= int(minutes) <= 59


# --- Scraping and delisting -----------------------------------------------

def make_scraper(fake):
    return InventoryScraper(banner=BannerClient(
        base_url="https://example.test/StudentRegistrationSsb", http_factory=fake,
    ))


def test_a_complete_subject_upserts_and_delists_what_dropped_out(db_session):
    db = db_session
    stale = models.Course(crn="77777", course_code="CS 99900", title="Gone", term_code="202720", is_listed=True)
    db.add(stale)
    db.commit()

    page = load_json("subject_cs18000.json")
    page["totalCount"] = len(page["data"])
    with make_scraper(FakeBanner(search=[page])) as scraper:
        result = scraper.scrape_term_subjects("202720", "Spring 2027", ["CS"])

    assert result.subjects_ok == ["CS"]
    assert result.sections == 3
    db.expire_all()
    full = db.query(models.Course).filter_by(crn="13117").one()
    assert (full.course_code, full.section, full.seats_capacity, full.seats_enrolled, full.seats_remaining) == \
        ("CS 18000", "L01", 24, 24, 0)
    gone = db.query(models.Course).filter_by(crn="77777").one()
    assert gone.is_listed is False and gone.delisted_at is not None


def test_a_failed_subject_delists_nothing(db_session):
    """A throttled or broken fetch says nothing about which sections exist."""
    db = db_session
    db.add(models.Course(crn="29046", course_code="ECE 30834", title="Graphics", term_code="202720", is_listed=True))
    db.commit()

    fake = FakeBanner(search=[FakeResponse(503, "")])
    with make_scraper(fake) as scraper:
        result = scraper.scrape_term_subjects("202720", "Spring 2027", ["ECE"])

    assert "ECE" in result.subjects_failed
    db.expire_all()
    assert db.query(models.Course).filter_by(crn="29046").one().is_listed is True


def test_a_partial_listing_delists_nothing(db_session):
    db = db_session
    db.add(models.Course(crn="20009", course_code="ECE 20001", title="Kept", term_code="202720", is_listed=True))
    db.commit()

    rows = [section_row(str(20000 + i), subject="ECE", course_number="20001") for i in range(3)]
    fake = FakeBanner(search=[search_payload(rows, total=10), search_payload([], total=10)])
    with make_scraper(fake) as scraper:
        result = scraper.scrape_term_subjects("202720", "Spring 2027", ["ECE"])

    assert "ECE" in result.subjects_failed
    db.expire_all()
    assert db.query(models.Course).filter_by(crn="20009").one().is_listed is True


def test_one_failed_subject_does_not_stop_the_rest(db_session):
    page = load_json("subject_cs18000.json")
    page["totalCount"] = len(page["data"])
    fake = FakeBanner(search=[FakeResponse(500, ""), page])
    with make_scraper(fake) as scraper:
        result = scraper.scrape_term_subjects("202720", "Spring 2027", ["ECE", "CS"])

    assert result.subjects_ok == ["CS"]
    assert list(result.subjects_failed) == ["ECE"]


def test_a_run_of_failures_aborts(db_session):
    fake = FakeBanner(default_search=FakeResponse(500, ""))
    subjects = [f"S{i}" for i in range(20)]
    with make_scraper(fake) as scraper:
        result = scraper.scrape_term_subjects("202720", "Spring 2027", subjects)

    assert result.aborted
    assert len(result.subjects_failed) == 5


def test_reappearing_section_clears_its_cancellation(db_session):
    db = db_session
    db.add(models.Course(crn="13117", course_code="CS 18000", title="x", term_code="202720",
                         is_listed=False, section_gone_streak=3))
    db.commit()

    page = load_json("subject_cs18000.json")
    page["totalCount"] = len(page["data"])
    with make_scraper(FakeBanner(search=[page])) as scraper:
        scraper.scrape_term_subjects("202720", "Spring 2027", ["CS"])

    db.expire_all()
    course = db.query(models.Course).filter_by(crn="13117").one()
    assert course.is_listed is True and course.section_gone_streak == 0 and course.delisted_at is None

