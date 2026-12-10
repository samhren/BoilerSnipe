"""Tests for automatic term selection and its persistence."""

import pytest

from app.config import settings
from app.terms import (
    Term,
    get_term_state,
    open_terms,
    parse_terms,
    persist_terms,
    select_current_term,
)
from tests.fakes import FakeBanner, FakeResponse, load_json


def terms(*pairs):
    return parse_terms([{"code": c, "description": d} for c, d in pairs])


def test_real_term_list_picks_spring_2027():
    """2026-12-10: Summer 2027 is View Only and Winter 2026 is a short session."""
    current = select_current_term(parse_terms(load_json("terms.json")))
    assert current == Term("202720", "Spring 2027")


def test_view_only_terms_are_not_open_and_lose_the_suffix():
    parsed = parse_terms(load_json("terms.json"))
    summer = next(t for t in parsed if t.code == "202730")

    assert summer.view_only
    assert summer.name == "Summer 2027"
    assert [t.code for t in open_terms(parsed)] == ["202720", "202710"], \
        "Winter is open but is not a Fall or Spring term"


def test_short_sessions_are_never_current():
    listed = terms(("202713", "Winter 2026"), ("202710", "Fall 2026"))
    assert select_current_term(listed).code == "202710"


def test_newest_open_fall_or_spring_term_wins():
    listed = terms(
        ("202810", "Fall 2027"),
        ("202720", "Spring 2027"),
        ("202710", "Fall 2026"),
    )
    assert select_current_term(listed).code == "202810"


def test_an_open_summer_term_is_never_current_or_checked():
    listed = terms(
        ("202730", "Summer 2027"),
        ("202720", "Spring 2027"),
        ("202710", "Fall 2026"),
    )
    assert select_current_term(listed).code == "202720"
    assert [t.code for t in open_terms(listed)] == ["202720", "202710"]


def test_only_summer_and_winter_open_selects_nothing():
    listed = terms(("202730", "Summer 2027"), ("202713", "Winter 2026"), ("202720", "Spring 2027 (View Only)"))
    assert select_current_term(listed) is None


def test_order_in_the_response_does_not_matter():
    listed = terms(("202710", "Fall 2026"), ("202720", "Spring 2027"))
    assert select_current_term(listed).code == "202720"


def test_no_open_regular_term_selects_nothing():
    listed = terms(("202730", "Summer 2027 (View Only)"), ("202713", "Winter 2026"))
    assert select_current_term(listed) is None


@pytest.mark.parametrize("payload", [
    {"code": "202720"},
    [],
    [{"code": "abc", "description": "Spring"}],
    [{"code": "202720"}],
    ["202720"],
])
def test_garbage_term_lists_are_rejected(payload):
    with pytest.raises(ValueError):
        parse_terms(payload)


def test_nothing_persisted_falls_back_to_config(db_session):
    state = get_term_state(db_session)

    assert state.source == "fallback"
    assert state.current_code == settings.FALLBACK_TERM_CODE


def test_persisted_terms_are_what_everyone_reads(db_session):
    state, changed = persist_terms(db_session, parse_terms(load_json("terms.json")))

    assert changed, "the first resolution counts as a change"
    assert state.source == "banner"
    assert (state.current_code, state.current_name) == ("202720", "Spring 2027")
    assert state.checked_term_codes == ["202720", "202710"]

    # A fresh read - as the API process would do - agrees.
    again = get_term_state(db_session)
    assert again.current_code == "202720"
    assert again.checked_term_codes == state.checked_term_codes


def test_re_resolving_the_same_term_is_not_a_change(db_session):
    persist_terms(db_session, parse_terms(load_json("terms.json")))
    _, changed = persist_terms(db_session, parse_terms(load_json("terms.json")))
    assert not changed


def test_a_new_term_is_a_change(db_session):
    persist_terms(db_session, parse_terms(load_json("terms.json")))
    later = terms(("202810", "Fall 2027"), ("202730", "Summer 2027"), ("202720", "Spring 2027 (View Only)"))
    state, changed = persist_terms(db_session, later)

    assert changed
    assert state.current_code == "202810"
    assert state.checked_term_codes == ["202810"], "Summer is never checked"


def test_override_pins_the_current_term(db_session, monkeypatch):
    persist_terms(db_session, parse_terms(load_json("terms.json")))
    monkeypatch.setattr(settings, "CURRENT_TERM_CODE", "202710")
    monkeypatch.setattr(settings, "CURRENT_TERM_NAME", "")

    state = get_term_state(db_session)
    assert state.source == "override"
    assert (state.current_code, state.current_name) == ("202710", "Fall 2026")
    assert "202720" in state.checked_term_codes, "open terms are still checked"

    _, changed = persist_terms(db_session, parse_terms(load_json("terms.json")))
    assert not changed, "an override suppresses automatic term changes"


def test_override_term_is_checked_even_if_banner_does_not_list_it(db_session, monkeypatch):
    monkeypatch.setattr(settings, "CURRENT_TERM_CODE", "202810")
    monkeypatch.setattr(settings, "CURRENT_TERM_NAME", "Fall 2027")

    state = get_term_state(db_session)
    assert state.current_name == "Fall 2027"
    assert "202810" in state.checked_term_codes


# --- The worker's resolve step --------------------------------------------

def _patch_banner(monkeypatch, fake):
    from workers import scheduler
    from workers.purdue_banner import BannerClient

    def factory(**kwargs):
        return BannerClient(base_url="https://example.test/StudentRegistrationSsb", http_factory=fake)

    monkeypatch.setattr(scheduler, "BannerClient", factory)
    return scheduler


def test_resolve_terms_persists_and_reports_a_change(db_session, monkeypatch):
    scheduler = _patch_banner(monkeypatch, FakeBanner())

    assert scheduler.resolve_terms() is True
    assert get_term_state(db_session).current_code == "202720"
    assert scheduler.resolve_terms() is False


def test_unreachable_banner_keeps_the_persisted_terms(db_session, monkeypatch):
    persist_terms(db_session, terms(("202710", "Fall 2026")))
    scheduler = _patch_banner(monkeypatch, FakeBanner(terms=FakeResponse(503, "")))

    assert scheduler.resolve_terms() is False
    db_session.expire_all()
    state = get_term_state(db_session)
    assert (state.current_code, state.source) == ("202710", "banner")


def test_unreachable_banner_with_nothing_persisted_uses_the_fallback(db_session, monkeypatch):
    scheduler = _patch_banner(monkeypatch, FakeBanner(terms=FakeResponse(200, "<html>down</html>")))

    assert scheduler.resolve_terms() is False
    assert get_term_state(db_session).source == "fallback"


def test_a_term_change_scrapes_the_new_terms_inventory(db_session, monkeypatch):
    scheduler = _patch_banner(monkeypatch, FakeBanner())
    scraped = []
    monkeypatch.setattr(scheduler, "job_inventory_scraper", lambda: scraped.append(1) or 1)

    scheduler.job_refresh_terms()
    scheduler.job_refresh_terms()

    assert scraped == [1], "only the change triggers a scrape"
