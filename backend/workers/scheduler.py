"""
Background worker: seat sniper, term resolution and inventory.

- The seat sniper runs continuously in its own thread.
- Terms are resolved from Banner on startup and every TERM_REFRESH_HOURS. When
  the current term changes (including the very first resolution) the new
  term's inventory is scraped automatically.
- The weekly inventory cron is optional (ENABLE_RECURRING_INVENTORY).
"""

import logging
import sys
import threading
from datetime import datetime, timedelta
from pathlib import Path

from apscheduler.schedulers.blocking import BlockingScheduler
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger

# Add parent directory to path for imports
sys.path.append(str(Path(__file__).parent.parent))

from app.config import settings
from app.database import SessionLocal, init_db
from app.migrate import migrate
from app.terms import get_term_state, persist_terms
from .inventory_scraper import run_inventory_scraper
from .purdue_banner import BannerClient, BannerError
from .sniper import _pace, run_sniper_forever


logger = logging.getLogger("workers.scheduler")


def job_inventory_scraper() -> int:
    """Scrape the inventory for the resolved current term."""
    try:
        return run_inventory_scraper(subjects=settings.inventory_subject_list)
    except Exception as e:
        logger.exception("Error in inventory scraper job: %s", e)
        return 0


def resolve_terms() -> bool:
    """Re-read Banner's term list and persist it. Returns True if the current term changed.

    If Banner is unreachable the persisted terms stand untouched.
    """
    db = SessionLocal()
    try:
        with BannerClient(throttle=_pace) as banner:
            terms = banner.get_terms()
        state, changed = persist_terms(db, terms)
        logger.info(
            "Terms resolved: current %s (%s), sniper checks %s.",
            state.current_code, state.current_name, ", ".join(state.checked_term_codes),
        )
        return changed
    except (BannerError, ValueError) as e:
        state = get_term_state(db)
        logger.error(
            "Could not resolve terms from Banner (%s); keeping %s (%s, source %s).",
            e, state.current_code, state.current_name, state.source,
        )
        return False
    except Exception as e:
        db.rollback()
        logger.exception("Unexpected error resolving terms: %s", e)
        return False
    finally:
        db.close()


def job_refresh_terms() -> None:
    """Periodic term refresh; scrapes the new term's inventory on a change."""
    if resolve_terms():
        logger.warning("Current term changed; scraping its inventory now.")
        job_inventory_scraper()


def job_startup_inventory(term_changed: bool) -> None:
    """Startup inventory: always on a term change, else per RUN_STARTUP_INVENTORY_ONCE."""
    if not term_changed and not settings.RUN_STARTUP_INVENTORY_ONCE:
        logger.info("[STARTUP] Inventory scrape not needed (term unchanged, startup scrape disabled).")
        return
    reason = "the current term changed" if term_changed else "RUN_STARTUP_INVENTORY_ONCE is set"
    logger.info("[STARTUP] Scraping inventory because %s.", reason)
    count = job_inventory_scraper()
    if count <= 0:
        logger.warning("[STARTUP] Inventory scrape saved no courses; will retry on next worker start.")


def start_seat_sniper(stop_event: threading.Event) -> threading.Thread:
    """Run the seat sniper as a continuous background walk.

    It runs in a thread so the blocking scheduler can own the term refresh
    and inventory jobs. It starts before any startup inventory: tracked
    courses already exist in the database, and the two share one pacer.
    """
    thread = threading.Thread(
        target=run_sniper_forever,
        kwargs={"stop_event": stop_event},
        name="seat-sniper",
        daemon=True,
    )
    thread.start()
    return thread


def configure_logging():
    """Send worker logs to stdout.

    The sniper reports blocks, breaker trips and dead cycles through the
    `logging` module. Without this the root logger defaults to WARNING with no
    handler, and those lines would be invisible.
    """
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stdout,
        force=True,
    )


def start_scheduler():
    """Start the background worker."""
    configure_logging()
    init_db()
    migrate()

    term_changed = resolve_terms()

    scheduler = BlockingScheduler()
    scheduler.add_job(
        job_refresh_terms,
        trigger=IntervalTrigger(hours=max(0.25, settings.TERM_REFRESH_HOURS)),
        id="refresh_terms",
        name="Refresh terms",
        max_instances=1,
        coalesce=True,
        replace_existing=True,
    )
    scheduler.add_job(
        job_startup_inventory,
        kwargs={"term_changed": term_changed},
        trigger="date",
        run_date=datetime.now() + timedelta(seconds=5),
        id="startup_inventory",
        name="Startup inventory",
        replace_existing=True,
    )
    if settings.ENABLE_RECURRING_INVENTORY:
        scheduler.add_job(
            job_inventory_scraper,
            trigger=CronTrigger.from_crontab(settings.INVENTORY_CRON),
            id='inventory_scraper',
            name='Inventory Scraper',
            max_instances=1,
            coalesce=True,
            replace_existing=True
        )

    logger.info(
        "BoilerSnipe worker starting. Term refresh every %sh; recurring inventory %s; "
        "seat sniper continuous at %s req/s (adaptive %s-%s), queue refresh every %ss; "
        "alerts %s; healthcheck ping %s.",
        settings.TERM_REFRESH_HOURS,
        settings.INVENTORY_CRON if settings.ENABLE_RECURRING_INVENTORY else "disabled",
        settings.SNIPER_PACER_START_RATE, settings.SNIPER_PACER_MIN_RATE,
        settings.SNIPER_PACER_MAX_RATE, settings.SNIPER_COURSE_REFRESH_SECONDS,
        "to " + settings.ALERT_EMAIL if settings.ALERT_EMAIL else "disabled",
        "enabled" if settings.HEALTHCHECK_PING_URL else "disabled",
    )

    sniper_stop = threading.Event()
    start_seat_sniper(sniper_stop)

    try:
        scheduler.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Shutting down worker...")
        sniper_stop.set()
        scheduler.shutdown()
        logger.info("Worker stopped.")


if __name__ == "__main__":
    start_scheduler()
