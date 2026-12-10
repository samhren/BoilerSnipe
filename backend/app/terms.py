"""
Automatic term selection.

Banner's `getTerms` lists every term it knows, newest first, and marks the ones
students can no longer register for with "(View Only)". From that list:

- Only Fall (code ending in 10) and Spring (20) terms count. Summer (30) and
  short sessions such as Winter (13) are ignored everywhere.
- An *open* term is a Fall or Spring term that is not View Only. The sniper
  checks active tracks in every open term, and health is computed over the
  same set, so Fall tracks keep working while Spring registration is already
  underway, until Purdue flips Fall to View Only.
- The *current* term is the newest open term. It is the default for course
  search, the inventory and the UI.

The worker resolves terms on startup and periodically, and persists the result
in `app_state` so the API process, which never talks to Purdue, agrees with it.
If Banner is unreachable the last persisted value stands; the config fallback is
used only when nothing has ever been persisted. `CURRENT_TERM_CODE` remains as
an explicit override for when automatic selection gets it wrong.
"""

import json
import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import List, Optional, Sequence, Tuple

from sqlalchemy.orm import Session

from .config import settings
from .models import AppState


logger = logging.getLogger(__name__)

TERM_STATE_KEY = "banner_terms"
VIEW_ONLY_MARKER = "view only"
# Fall and Spring only; Summer (30) and short sessions (13) are skipped.
REGULAR_TERM_SUFFIXES = ("10", "20")


@dataclass(frozen=True)
class Term:
    code: str
    name: str
    view_only: bool = False

    @property
    def is_open(self) -> bool:
        return not self.view_only

    @property
    def is_regular(self) -> bool:
        return self.code.endswith(REGULAR_TERM_SUFFIXES)

    def as_dict(self) -> dict:
        return {"code": self.code, "name": self.name}


def _clean_name(description: str) -> str:
    """"Summer 2027 (View Only)" -> "Summer 2027"."""
    name = description
    lowered = name.lower()
    index = lowered.find("(" + VIEW_ONLY_MARKER)
    if index >= 0:
        name = name[:index]
    return " ".join(name.split())


def parse_terms(payload) -> List[Term]:
    """Decode a getTerms response. Raises ValueError on an unexpected shape."""
    if not isinstance(payload, list):
        raise ValueError(f"expected a list of terms, got {type(payload).__name__}")
    terms = []
    for item in payload:
        if not isinstance(item, dict):
            raise ValueError("term entry is not an object")
        code = str(item.get("code") or "").strip()
        description = str(item.get("description") or "").strip()
        if not code.isdigit() or len(code) != 6 or not description:
            raise ValueError(f"unexpected term entry {item!r}")
        terms.append(Term(
            code=code,
            name=_clean_name(description),
            view_only=VIEW_ONLY_MARKER in description.lower(),
        ))
    if not terms:
        raise ValueError("getTerms returned no terms")
    return terms


def open_terms(terms: Sequence[Term]) -> List[Term]:
    """Open Fall/Spring terms, newest first."""
    return sorted((t for t in terms if t.is_open and t.is_regular), key=lambda t: t.code, reverse=True)


def select_current_term(terms: Sequence[Term]) -> Optional[Term]:
    """The newest open Fall/Spring term, or None if there is none."""
    candidates = open_terms(terms)
    return candidates[0] if candidates else None


@dataclass
class TermState:
    """What the rest of the app should treat as the current and open terms."""

    current_code: str
    current_name: str
    open_terms: List[Term] = field(default_factory=list)
    # "banner" (resolved and persisted), "override" (CURRENT_TERM_CODE set) or
    # "fallback" (never resolved; config default).
    source: str = "banner"
    resolved_at: Optional[str] = None

    @property
    def checked_term_codes(self) -> List[str]:
        """Terms whose active tracks the sniper checks."""
        codes = [t.code for t in self.open_terms]
        if self.current_code and self.current_code not in codes:
            codes.append(self.current_code)
        return sorted(set(codes), reverse=True)

    def as_dict(self) -> dict:
        return {
            "code": self.current_code,
            "name": self.current_name,
            "open_terms": [t.as_dict() for t in self.open_terms],
            "checked_terms": self.checked_term_codes,
            "source": self.source,
            "resolved_at": self.resolved_at,
        }


def _load_persisted(db: Session) -> Optional[dict]:
    row = db.get(AppState, TERM_STATE_KEY)
    if row is None or not row.value:
        return None
    try:
        data = json.loads(row.value)
    except ValueError:
        logger.warning("Ignoring unreadable persisted term state: %r", row.value[:200])
        return None
    if not isinstance(data, dict) or not data.get("current", {}).get("code"):
        return None
    return data


def get_term_state(db: Session) -> TermState:
    """The term state every reader should use. Never calls Purdue."""
    persisted = _load_persisted(db)
    persisted_open = []
    if persisted:
        persisted_open = [
            Term(code=t["code"], name=t.get("name") or t["code"])
            for t in persisted.get("open", [])
            if isinstance(t, dict) and t.get("code")
        ]

    override = (settings.CURRENT_TERM_CODE or "").strip()
    if override:
        name = (settings.CURRENT_TERM_NAME or "").strip()
        if not name:
            name = next((t.name for t in persisted_open if t.code == override), override)
        return TermState(
            current_code=override,
            current_name=name,
            open_terms=persisted_open,
            source="override",
            resolved_at=persisted.get("resolved_at") if persisted else None,
        )

    if persisted:
        current = persisted["current"]
        return TermState(
            current_code=current["code"],
            current_name=current.get("name") or current["code"],
            open_terms=persisted_open,
            source="banner",
            resolved_at=persisted.get("resolved_at"),
        )

    return TermState(
        current_code=settings.FALLBACK_TERM_CODE,
        current_name=settings.FALLBACK_TERM_NAME,
        open_terms=[Term(settings.FALLBACK_TERM_CODE, settings.FALLBACK_TERM_NAME)],
        source="fallback",
    )


def persist_terms(db: Session, terms: Sequence[Term], now: Optional[datetime] = None) -> Tuple[TermState, bool]:
    """Store a freshly fetched term list. Returns (state, current_term_changed).

    "Changed" compares the effective current term before and after, so a
    first-ever resolution counts as a change and triggers that term's
    inventory, while an override pins the term and suppresses changes.
    """
    current = select_current_term(terms)
    if current is None:
        raise ValueError("Banner lists no open Fall or Spring term")

    before = get_term_state(db)

    now = now or datetime.now(timezone.utc)
    data = {
        "current": current.as_dict(),
        "open": [t.as_dict() for t in open_terms(terms)],
        "resolved_at": now.isoformat(),
    }
    row = db.get(AppState, TERM_STATE_KEY)
    if row is None:
        row = AppState(key=TERM_STATE_KEY)
        db.add(row)
    row.value = json.dumps(data)
    db.commit()

    after = get_term_state(db)
    changed = before.source == "fallback" or before.current_code != after.current_code
    if changed:
        previous = (
            "first resolution from Banner" if before.source == "fallback"
            else f"was {before.current_code} ({before.current_name})"
        )
        logger.warning("Current term is now %s (%s); %s.", after.current_code, after.current_name, previous)
    return after, changed
