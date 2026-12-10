# BoilerSnipe - Usage Guide

Operational guide for running BoilerSnipe locally.
For deployment and Google OAuth setup, see the main [README.md](README.md).

---

## Running the Application

The app has three processes: the API, the frontend, and the background scheduler.
The first two are enough to browse and track courses; the scheduler is what actually checks seats and sends alerts.

### 1. Start the Backend API

```bash
cd backend
source venv/bin/activate
uvicorn app.main:app --reload --port 8000
```

API docs are served at http://localhost:8000/docs

If startup fails with a Pydantic `ValidationError` for `SECRET_KEY`, that is intentional.
The key has no fallback default, so set it in `backend/.env`:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(64))"
```

### 2. Start the Frontend

```bash
cd frontend
npm run dev
```

Visit http://localhost:5173

### 3. Start the Scheduler

```bash
cd backend
source venv/bin/activate
python -m workers.scheduler
```

This runs all background work:

- **Term resolution**: on startup and every `TERM_REFRESH_HOURS`, picks the current term from Purdue's term list and scrapes the inventory when it changes
- **Inventory Scraper**: optionally weekly on Sunday at 2 AM (`INVENTORY_CRON`)
- **Seat Sniper**: continuous bulk sweeps of every tracked course, paced by `SNIPER_PACER_*`

---

## Running the Scrapers Manually

### Inventory Scraper

Populates the database with course sections from Purdue's Banner 9 class search, one subject at a time, for the current term.
It uses plain JSON requests, paced like the sniper, so a full run over every subject takes a while.

```bash
cd backend
source venv/bin/activate
python -m workers.inventory_scraper
```

Scraped subjects come from the `INVENTORY_SUBJECTS` environment variable.
Leave it unset to use the full built-in list in `app/config.py` (`DEFAULT_INVENTORY_SUBJECTS`), or narrow it while testing:

```env
INVENTORY_SUBJECTS=CS,MA,STAT
```

### Seat Sniper

Checks seat counts for actively tracked courses only, in every open Fall or Spring term, one CRN per check.
Courses that have never been checked go first, so a new track gets its first reading within seconds.

```bash
cd backend
source venv/bin/activate
python -m workers.sniper
```

---

## Email Notifications

Notifications are sent by email through [Resend](https://resend.com).

1. Create an API key at https://resend.com
2. Set it in `backend/.env`:

```env
RESEND_API_KEY=re_your_key_here
```

3. Send a test email:

```bash
cd backend
source venv/bin/activate
python -m workers.notifier you@example.com
```

The sender address is configured in `workers/notifier.py`, and its domain must be verified in Resend before delivery will work.

---

## Using the App

### Create an account

Either sign in with Google, or register with an email and a password of at least 8 characters.
Google sign-in requires `VITE_GOOGLE_CLIENT_ID` (frontend) and `GOOGLE_CLIENT_ID` (backend) to be set to the same Client ID.
See the Google OAuth section of the [README](README.md) if the button does not appear or logins return 401.

### Search for courses

Search accepts several formats:

- Subject: `MA`, `CS`, `ECON`
- Course code: `MA 26100`, `CS 18000`
- CRN: `22126`
- Title: `Linear Algebra`

Results are scoped to the current term, which the worker picks automatically (see Term below).

### Track a course

Open a course and click **Track This Course**.
You will get an email when it opens up, and optionally when it closes again.

### Manage tracked courses

The **Dashboard** lists everything you track, and lets you toggle notifications per course or stop tracking.

---

## Configuration

All settings live in `backend/.env`.
See `backend/.env.example` for the annotated full list.

### Scraper schedule

```env
INVENTORY_CRON=0 2 * * 0           # Weekly, Sunday 2 AM
RUN_STARTUP_INVENTORY_ONCE=true    # One inventory scrape when the worker starts
ENABLE_RECURRING_INVENTORY=false   # Whether to also honor INVENTORY_CRON
```

The seat sniper is not on a schedule.
It sweeps every tracked course in bulk, a few multi-subject listings of up to 500 sections per request, and starts the next sweep as soon as the last one is done but no sooner than `SNIPER_MIN_SWEEP_SECONDS` after it began.
An AIMD pacer decides how fast requests go out:

```env
SNIPER_PACER_START_RATE=0.5        # Requests per second to start at
SNIPER_PACER_MIN_RATE=0.2          # Floor, never backs off below this
SNIPER_PACER_MAX_RATE=0.9          # Ceiling, never climbs above this
SNIPER_PACER_RECOVERY_SECONDS=15   # Idle pause after Purdue throttles us
SNIPER_MIN_SWEEP_SECONDS=60        # Shortest gap between the starts of two sweeps
```

Be conservative with `SNIPER_PACER_MAX_RATE`.
It directly bounds request volume against Purdue's servers.
The Banner 9 host's rate limit is undocumented and unmeasured, and every request counts, including the reset before each listing.

### Term

Leave these empty and the worker picks the term itself:

```env
CURRENT_TERM_CODE=
CURRENT_TERM_NAME=
```

The current term is the newest Fall or Spring term on Purdue's term list that is not marked "View Only".
Summer and short sessions such as Winter are ignored.
The sniper checks tracks in every open Fall or Spring term, so Fall tracks keep working while Spring is current, until Purdue makes Fall View Only.
Set `CURRENT_TERM_CODE` only to override the automatic choice.
`GET /api/term` shows what was picked.

### Monitoring and alerts

- `GET /api/health` is a liveness check and always answers 200 while the API is up.
- `GET /api/health/sniper` answers 503, with the reasons, when the sniper is not keeping tracked seat counts fresh or the worker heartbeat is stale.
- `ALERT_EMAIL` gets one email when the sniper stops functioning and one when it recovers.
- `HEALTHCHECK_PING_URL` is pinged after every healthy sniper sweep, as a dead-man's switch.

---

## Database Management

### Count courses

```bash
cd backend
source venv/bin/activate
python -c "from app.database import SessionLocal; from app.models import Course; db = SessionLocal(); print(f'Total courses: {db.query(Course).count()}')"
```

### Reset the database

```bash
cd backend
rm purdue_courses.db
# Restart the API server; tables are recreated on startup
```

This drops user accounts and tracked courses along with the course inventory.

---

## Troubleshooting

### Backend will not start, `ValidationError: SECRET_KEY Field required`

Working as designed.
Set `SECRET_KEY` in `backend/.env` rather than relying on a default.

### "No courses found"

The inventory scraper has not run yet.
Run `python -m workers.inventory_scraper` and check the count as shown above.

### Google sign-in button missing

Check the browser console for `CRITICAL: Google Client ID is missing`.
`VITE_GOOGLE_CLIENT_ID` is compiled into the bundle at build time, so restart the dev server after changing it.

### Google sign-in returns 401

The backend's `GOOGLE_CLIENT_ID` does not match the frontend's `VITE_GOOGLE_CLIENT_ID`, or is unset.
It is validated as the token audience, and a mismatch is rejected by design.

### `origin_mismatch` from Google

The origin you are browsing from is not in the OAuth client's Authorized JavaScript origins.
`localhost` and `127.0.0.1` count as different origins.
Newly added origins can take a few hours to propagate.

### Login works, then every request returns 401

`SECRET_KEY` changed between the token being issued and validated.
Rotating it invalidates all existing sessions, and the Backend and Workers services must share the same value.

### Inventory or seat checks failing

Check the worker log for `BLOCKED`, `PARSE FAILED` or `SYSTEMIC FAILURE` lines, and `GET /api/health/sniper` for the reasons.
`PARSE FAILED` in a row usually means Purdue changed the class search, which is what happened to Banner 8 on 2026-10-10.

---

## Tips

- Track courses that are already full. The sniper exists to tell you the moment one frees up.
- Act fast on a notification. Popular sections refill in minutes.
- Watch the scheduler output, or `/api/health/sniper`, to confirm checks are actually running.
