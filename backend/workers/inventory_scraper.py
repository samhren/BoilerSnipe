"""
Inventory Collector
Builds the searchable course inventory from Purdue's Banner 9 class search.

Each subject is paged through `BannerClient.iter_subject_sections` - one
JSON request per 500 sections - and upserted. A subject whose listing comes
back complete also delists the sections that dropped out of it; a subject
whose fetch failed delists nothing, because a partial or failed listing says
nothing about which sections still exist.

Requests share the sniper's adaptive pacer, because the worker's seat checks
and its inventory hit the same rate-limited host from the same IP. The
inventory is a background caller: it yields to the sniper's sweeps, so a long
run over every subject cannot stretch how stale tracked seat counts get.
"""

import logging
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

from app.config import settings
from app.database import SessionLocal
from app.models import Course
from app.timeutil import utcnow
from workers.purdue_banner import BannerClient, BannerError, CheckStatus, SectionSnapshot


logger = logging.getLogger(__name__)

# Consecutive failed subjects after which the run gives up rather than keep
# hammering a host that is refusing us or has changed.
MAX_CONSECUTIVE_SUBJECT_FAILURES = 5

# Only one inventory run at a time per process: the startup run, the term
# change run and the weekly cron can otherwise overlap.
_run_lock = threading.Lock()


def section_to_course(section: SectionSnapshot, term_code: str, term_name: str) -> Dict:
    """Map one Banner section to the Course columns the inventory owns."""
    return {
        "crn": section.crn,
        "course_code": section.course_code,
        "title": section.title,
        "section": section.sequence_number,
        "instructor": section.instructor or "TBA",
        "time": section.time,
        "days": section.days,
        "schedule_type": section.schedule_type or "Lecture",
        "term_code": term_code,
        "term_name": term_name,
        "seats_capacity": section.maximum_enrollment,
        "seats_enrolled": section.enrollment,
        "seats_remaining": section.seats_remaining,
    }


@dataclass
class InventoryResult:
    sections: int = 0
    subjects_ok: List[str] = field(default_factory=list)
    subjects_failed: Dict[str, str] = field(default_factory=dict)
    aborted: bool = False


class InventoryScraper:
    """Scrapes Purdue's course schedule to build the inventory."""

    def __init__(self, banner: Optional[BannerClient] = None):
        self.db = SessionLocal()
        if banner is None:
            from workers.sniper import _pace_background
            banner = BannerClient(throttle=_pace_background)
        self.banner = banner

    def scrape_term_subjects(
        self, term_code: str, term_name: str, subjects: List[str]
    ) -> InventoryResult:
        """Scrape every listed subject for one term."""
        result = InventoryResult()
        consecutive_failures = 0

        for subject in subjects:
            try:
                sections = self.banner.fetch_subject_sections(term_code, subject)
            except BannerError as exc:
                result.subjects_failed[subject] = f"{exc.status.value}: {exc.detail}"
                consecutive_failures += 1
                logger.error(
                    "Inventory %s %s: fetch failed (%s) - keeping existing rows, "
                    "delisting nothing.", term_code, subject, exc,
                )
                if exc.status is CheckStatus.BLOCKED:
                    from workers.sniper import runtime_state
                    runtime_state.pacer.record_block()
                if consecutive_failures >= MAX_CONSECUTIVE_SUBJECT_FAILURES:
                    logger.critical(
                        "Inventory aborted after %d consecutive failed subjects.",
                        consecutive_failures,
                    )
                    result.aborted = True
                    break
                continue

            consecutive_failures = 0
            courses = [section_to_course(s, term_code, term_name) for s in sections]
            self._save_courses(courses)
            self._sync_subject_courses(term_code, subject, courses)
            result.subjects_ok.append(subject)
            result.sections += len(courses)
            logger.info("Inventory %s %s: %d section(s).", term_code, subject, len(courses))

        return result

    def _save_courses(self, courses: List[Dict]):
        """Save or update courses in the database"""
        for course_data in courses:
            try:
                existing_course = self.db.query(Course).filter(
                    Course.term_code == course_data['term_code'],
                    Course.crn == course_data['crn']
                ).first()

                if existing_course:
                    for key, value in course_data.items():
                        setattr(existing_course, key, value)
                    # Seeing it in the catalog again clears any cancellation the
                    # sniper recorded, so the UI stops badging it.
                    existing_course.is_listed = True
                    existing_course.delisted_at = None
                    existing_course.section_gone_streak = 0
                else:
                    self.db.add(Course(**course_data, is_listed=True))

                self.db.commit()

            except Exception as e:
                logger.error("Error saving course %s: %s", course_data.get('crn'), e)
                self.db.rollback()

    def _sync_subject_courses(self, term_code: str, subject: str, courses: List[Dict]):
        """Mark stale subject rows as unlisted after a complete subject fetch.

        Only ever called with a listing Banner returned in full. An empty but
        complete listing (a subject with no sections this term) does delist,
        because Banner said so with a valid session.
        """
        try:
            seen_crns = {course["crn"] for course in courses}
            existing_courses = self.db.query(Course).filter(
                Course.term_code == term_code,
                Course.course_code.like(f"{subject} %")
            ).all()

            now = utcnow()
            for course in existing_courses:
                still_listed = course.crn in seen_crns
                if still_listed:
                    course.delisted_at = None
                    course.section_gone_streak = 0
                elif course.is_listed:
                    # Dropping out of the catalog is the same user-visible event
                    # as the sniper confirming a cancellation, so stamp it the
                    # same way - otherwise the UI badges the section with no
                    # date to show for it.
                    course.delisted_at = now
                course.is_listed = still_listed

            self.db.commit()
        except Exception as e:
            logger.error("Error syncing %s listings: %s", subject, e)
            self.db.rollback()

    def close(self):
        """Clean up resources"""
        if self.banner:
            self.banner.close()
        if self.db:
            self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        self.close()


def run_inventory_scraper(
    term_code: Optional[str] = None,
    term_name: Optional[str] = None,
    subjects: Optional[List[str]] = None,
) -> int:
    """
    Scrape the inventory for one term. Returns the number of sections saved.

    Defaults to the resolved current term (see app.terms). Returns 0 without
    doing anything if another inventory run is already in progress.
    """
    if term_code is None:
        from app.terms import get_term_state

        db = SessionLocal()
        try:
            state = get_term_state(db)
        finally:
            db.close()
        term_code, term_name = state.current_code, state.current_name
    term_name = term_name or term_code

    if subjects is None:
        subjects = settings.inventory_subject_list

    if not _run_lock.acquire(blocking=False):
        logger.warning("Inventory already running; skipping this run for %s.", term_code)
        return 0

    try:
        logger.info(
            "Starting inventory for %s (%s): %d subject(s).",
            term_name, term_code, len(subjects),
        )
        with InventoryScraper() as scraper:
            result = scraper.scrape_term_subjects(term_code, term_name, subjects)

        level = logging.WARNING if result.subjects_failed else logging.INFO
        logger.log(
            level,
            "Inventory for %s complete: %d section(s) across %d subject(s); "
            "%d subject(s) failed%s.",
            term_code, result.sections, len(result.subjects_ok),
            len(result.subjects_failed),
            f" ({', '.join(sorted(result.subjects_failed))})" if result.subjects_failed else "",
        )
        return result.sections
    finally:
        _run_lock.release()


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    run_inventory_scraper()
