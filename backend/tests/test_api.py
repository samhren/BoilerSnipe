"""API tests: health endpoints, the term endpoint, and track creation."""

from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app import models
from app.auth import create_access_token
from app.health import write_heartbeat
from app.main import app
from app.timeutil import utcnow


@pytest.fixture
def client():
    return TestClient(app)


@pytest.fixture
def world(db_session, resolved_terms):
    """A healthy deployment: resolved terms, an inventory, a fresh heartbeat."""
    db = db_session
    user = models.User(email="student@purdue.edu", hashed_password="x")
    db.add(user)
    db.flush()
    course = models.Course(
        crn="29046", course_code="ECE 30834", title="Fundamentals Of Computer Graphics",
        term_code="202720", term_name="Spring 2027", section="001",
        seats_capacity=120, seats_enrolled=35, seats_remaining=38,
        last_checked=utcnow() - timedelta(minutes=1),
    )
    other = models.Course(
        crn="13117", course_code="CS 18000", title="Problem Solving And Object-Oriented Programming",
        term_code="202720", term_name="Spring 2027", section="L01",
        seats_capacity=24, seats_enrolled=24, seats_remaining=0,
    )
    db.add_all([course, other])
    db.flush()
    db.add(models.Track(user_id=user.id, course_id=course.id, is_active=True,
                        last_seats=38, last_checked=utcnow()))
    db.commit()
    write_heartbeat(db, {"state": "running"})
    return {"db": db, "user": user, "course": course, "other": other}


def auth_header(user):
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user.id)})}"}


def set_heartbeat_age(db, minutes):
    written = utcnow() - timedelta(minutes=minutes)
    write_heartbeat(db, {"state": "running", "written_at": written.isoformat()})


# --- Health ---------------------------------------------------------------

def test_healthy_sniper_is_200(client, world):
    response = client.get("/api/health/sniper")

    assert response.status_code == 200
    body = response.json()
    assert body["healthy"] is True
    assert body["reasons"] == []
    assert body["tracked_courses"] == 1
    assert body["term"]["code"] == "202720"


def test_stale_heartbeat_is_503_but_liveness_stays_200(client, world):
    """A dead worker must page someone, but must not fail the deploy."""
    set_heartbeat_age(world["db"], minutes=60)

    sniper = client.get("/api/health/sniper")
    assert sniper.status_code == 503
    assert any("heartbeat" in r for r in sniper.json()["reasons"])

    liveness = client.get("/api/health")
    assert liveness.status_code == 200
    assert liveness.json()["status"] == "healthy"
    assert liveness.json()["sniper"]["healthy"] is False


def test_missing_heartbeat_is_503(client, world):
    world["db"].query(models.AppState).filter_by(key="sniper_heartbeat").delete()
    world["db"].commit()

    assert client.get("/api/health/sniper").status_code == 503


def test_tracks_with_no_recent_successful_check_are_503(client, world):
    course = world["course"]
    course.last_checked = utcnow() - timedelta(hours=3)
    world["db"].commit()

    response = client.get("/api/health/sniper")
    assert response.status_code == 503
    assert any("staleness budget" in r for r in response.json()["reasons"])


def test_staleness_budget_is_minutes_scaled_to_the_planned_sweep(monkeypatch):
    """The per-CRN budget for ~650 tracks was ~3.6 hours; a sweep plan is a few dozen requests."""
    from app import health
    from app.config import settings

    monkeypatch.setattr(settings, "SNIPER_PACER_MIN_RATE", 0.2)
    monkeypatch.setattr(settings, "SNIPER_MIN_SWEEP_SECONDS", 60)

    # Two terms of the stand-in production mix: ~36 + ~10 requests.
    assert health.expected_sweep_seconds(46) == pytest.approx(230.0)
    assert health.staleness_budget_seconds(46) == health.STALENESS_FLOOR_SECONDS
    # A tiny tracked list is bounded below by the gap between sweeps, then the floor.
    assert health.expected_sweep_seconds(2) == 60.0
    assert health.staleness_budget_seconds(0) == health.STALENESS_FLOOR_SECONDS
    # A much larger tracked list scales: two sweeps at the pacer's floor rate.
    assert health.staleness_budget_seconds(400) == pytest.approx(2 * 400 / 0.2)
    assert health.STALENESS_FLOOR_SECONDS <= 600


def test_health_reports_the_planned_sweep(client, world):
    body = client.get("/api/health/sniper").json()

    assert body["planned_listings"] == 1
    assert body["planned_requests_per_sweep"] == 2
    assert body["stale_after_seconds"] == 600
    assert body["expected_sweep_seconds"] >= 60


def test_a_course_unread_for_fifteen_minutes_is_stale(client, world):
    """Under the per-CRN budget this would have passed for hours."""
    course = world["course"]
    course.last_checked = utcnow() - timedelta(minutes=15)
    world["db"].commit()

    response = client.get("/api/health/sniper")
    assert response.status_code == 503
    assert any("staleness budget" in r for r in response.json()["reasons"])


def test_a_section_pending_cancellation_does_not_count_as_stale(client, world):
    """Banner stopped listing it; the sniper counts the misses every sweep, so
    its old last reading is not starvation. On deploy this would otherwise
    raise a DOWN alert for every section already on its way out."""
    course = world["course"]
    course.last_checked = utcnow() - timedelta(hours=3)
    course.section_gone_streak = 1
    world["db"].commit()

    response = client.get("/api/health/sniper")
    assert response.status_code == 200
    assert response.json()["pending_cancellation"] == 1


def test_a_long_tracked_course_never_checked_is_503(client, world):
    db = world["db"]
    db.add(models.Track(
        user_id=world["user"].id, course_id=world["other"].id, is_active=True,
        created_at=utcnow() - timedelta(hours=2),
    ))
    db.commit()

    response = client.get("/api/health/sniper")
    assert response.status_code == 503
    assert response.json()["never_checked_overdue"] == 1


def test_fall_tracks_count_toward_health_while_fall_is_open(client, world):
    db = world["db"]
    fall = models.Course(crn="11111", course_code="MA 26100", title="Multivariate Calculus",
                         term_code="202710", last_checked=utcnow() - timedelta(hours=5))
    db.add(fall)
    db.flush()
    db.add(models.Track(user_id=world["user"].id, course_id=fall.id, is_active=True))
    db.commit()

    body = client.get("/api/health/sniper").json()
    assert body["tracked_courses"] == 2
    assert body["healthy"] is False


def test_zero_tracks_does_not_mask_unresolved_terms(client, db_session):
    """No tracks plus a never-resolved term used to read as healthy."""
    write_heartbeat(db_session, {"state": "idle"})

    response = client.get("/api/health/sniper")
    assert response.status_code == 503
    assert any("never been resolved" in r for r in response.json()["reasons"])


def test_zero_tracks_does_not_mask_an_empty_current_term(client, db_session, resolved_terms):
    write_heartbeat(db_session, {"state": "idle"})

    response = client.get("/api/health/sniper")
    assert response.status_code == 503
    assert any("no listed courses" in r for r in response.json()["reasons"])


def test_systemic_failure_flag_is_503(client, world):
    write_heartbeat(world["db"], {"state": "running", "systemic_failure": True})
    assert client.get("/api/health/sniper").status_code == 503


# --- Term -----------------------------------------------------------------

def test_term_endpoint_reports_the_resolved_term(client, world):
    body = client.get("/api/term").json()

    assert body["checked_terms"] == ["202720", "202710"]

    assert body["code"] == "202720"
    assert body["name"] == "Spring 2027"
    assert body["source"] == "banner"
    assert {"code": "202710", "name": "Fall 2026"} in body["open_terms"]


def test_course_search_defaults_to_the_resolved_term(client, world):
    db = world["db"]
    db.add(models.Course(crn="99999", course_code="ECE 30834", title="Old term copy", term_code="202620"))
    db.commit()

    results = client.get("/api/courses", params={"query": "ECE"}).json()
    assert [c["crn"] for c in results] == ["29046"]


def test_untracked_seats_are_masked_and_tracked_seats_are_real(client, world):
    by_code = {c["crn"]: c for c in client.get("/api/courses", params={"query": "CS"}).json()}

    tracked = client.get("/api/courses/29046").json()
    assert (tracked["seats_capacity"], tracked["seats_enrolled"], tracked["seats_remaining"]) == (120, 35, 38)
    assert "seats_available" not in tracked

    untracked = by_code["13117"]
    assert (untracked["seats_capacity"], untracked["seats_enrolled"], untracked["seats_remaining"]) == (999, 999, 999)


# --- Tracks ---------------------------------------------------------------

def test_creating_a_track_never_calls_purdue(client, world, monkeypatch):
    """The API used to check seats itself, bypassing the worker's pacer."""
    import workers.purdue_banner as banner

    def explode(*args, **kwargs):
        raise AssertionError("the API must not call Purdue")

    monkeypatch.setattr(banner.BannerClient, "get_section", explode)
    monkeypatch.setattr(banner.BannerClient, "_request", explode)

    response = client.post(
        "/api/tracks", json={"crn": "13117", "term_code": "202720"},
        headers=auth_header(world["user"]),
    )

    assert response.status_code == 201, response.text
    track = world["db"].query(models.Track).filter_by(course_id=world["other"].id).one()
    assert track.last_checked is None, "the worker's first read is a baseline"
    assert track.last_seats == 0


def test_reactivating_a_track_resets_its_baseline(client, world):
    db = world["db"]
    track = db.query(models.Track).filter_by(course_id=world["course"].id).one()
    track.is_active = False
    db.commit()

    response = client.post(
        "/api/tracks", json={"crn": "29046", "term_code": "202720"},
        headers=auth_header(world["user"]),
    )

    assert response.status_code == 201
    db.refresh(track)
    assert track.is_active and track.last_checked is None
    assert track.last_seats == 38


def test_my_tracks_include_every_open_term(client, world):
    db = world["db"]
    fall = models.Course(crn="11111", course_code="MA 26100", title="Multivariate Calculus", term_code="202710")
    old = models.Course(crn="22222", course_code="MA 16500", title="Calculus I", term_code="202620")
    db.add_all([fall, old])
    db.flush()
    db.add_all([
        models.Track(user_id=world["user"].id, course_id=fall.id, is_active=True),
        models.Track(user_id=world["user"].id, course_id=old.id, is_active=True),
    ])
    db.commit()

    tracks = client.get("/api/tracks", headers=auth_header(world["user"])).json()
    assert sorted(t["course"]["term_code"] for t in tracks) == ["202710", "202720"]


def test_a_brand_new_track_does_not_flap_health(client, world):
    """The worker reaches a new track within seconds; until then it is not a failure."""
    db = world["db"]
    db.add(models.Track(user_id=world["user"].id, course_id=world["other"].id, is_active=True))
    world["course"].last_checked = None
    db.commit()

    response = client.get("/api/health/sniper")
    assert response.status_code == 200, response.json()["reasons"]
    assert response.json()["never_checked"] == 2
