# Purdue Course Sniper - Backend

FastAPI backend for tracking Purdue course seat availability.

## Setup

1. **Create virtual environment:**
   ```bash
   python -m venv venv
   source venv/bin/activate  # On Windows: venv\Scripts\activate
   ```

2. **Install dependencies:**
   ```bash
   pip install -r requirements-dev.txt   # requirements.txt plus pytest
   ```

3. **Configure environment:**
   ```bash
   cp .env.example .env
   # Edit .env with your settings
   ```

4. **Run the tests:**
   ```bash
   python -m pytest
   ```
   They use a throwaway SQLite file and never touch the network.

## Running the Application

### 1. Start the API Server

```bash
uvicorn app.main:app --reload --port 8000
```

API will be available at: http://localhost:8000
API docs: http://localhost:8000/docs

### 2. Run Background Workers

Start the scheduler for automated scraping and seat checking:

```bash
python -m workers.scheduler
```

This runs:
- **Term resolution**: On startup and every 6 hours; scrapes the inventory when the current term changes
- **Inventory Scraper**: Optionally weekly on Sunday at 2 AM (configurable)
- **Seat Sniper**: Continuously, paced by an adaptive rate limiter

### 3. Manual Worker Execution

**Run Inventory Scraper manually:**
```bash
python -m workers.inventory_scraper
```

**Run Seat Sniper manually:**
```bash
python -m workers.sniper
```

**Test email notifications:**
```bash
python -m workers.notifier you@example.com
```
Requires `RESEND_API_KEY` to be set.
The sender address is configured in `workers/notifier.py`.

## API Endpoints

### Authentication
- `POST /api/auth/register` - Register new user
- `POST /api/auth/login` - Login and get JWT token
- `GET /api/auth/me` - Get current user info

### Courses
- `GET /api/courses` - Search courses (query params: `query`, `term_code`; defaults to current term)
- `GET /api/courses/{crn}` - Get course details by CRN for a term (`term_code` query param)

### Term and health
- `GET /api/term` - The current term (picked automatically) and the open terms
- `GET /api/health` - Liveness; always 200 while the API is up
- `GET /api/health/sniper` - 200 when the seat sniper is working, 503 with reasons when not

### Tracking
- `POST /api/tracks` - Start tracking a course
- `GET /api/tracks` - Get tracked courses in every open term
- `PATCH /api/tracks/{track_id}` - Update track settings
- `DELETE /api/tracks/{track_id}` - Stop tracking a course

## Architecture

All Purdue data comes from the public Banner 9 class search at `https://apps.mypurdue.purdue.edu/StudentRegistrationSsb` (`BANNER_BASE_URL`), through one client in `workers/purdue_banner.py`.
Banner 8 (`selfservice.mypurdue.purdue.edu`), which this backend used to scrape, was retired on 2026-10-10.
Every request goes through one adaptive pacer, shared by the sniper and the inventory.

### Term resolution
- `GET /ssb/classSearch/getTerms`, on worker startup and every `TERM_REFRESH_HOURS`
- The current term is the newest Fall (`..10`) or Spring (`..20`) term not marked "View Only"; Summer and short sessions are ignored
- Stored in `app_state` so the API process agrees with the worker; `CURRENT_TERM_CODE` overrides it
- A change of current term triggers that term's inventory

### Inventory Collector
- Starts a search session (`POST /ssb/term/search`), then pages `GET /ssb/searchResults/searchResults?txt_subject=...` 500 sections at a time
- Saves CRN, course code, title, section, primary instructor, meeting days and time, schedule type and seat counts
- Delists sections that dropped out of a subject, but only after a complete fetch of that subject

### Seat Sniper
- Sweeps active tracks in every open Fall or Spring term in bulk: `app/sweep_plan.py` groups them into the fewest `searchResults` listings (usually one `txt_subject=CS,MA,...` listing per term, 500 sections per page), each preceded by one `POST /ssb/classSearch/resetDataForm`
- Brand-new tracks are read within seconds by a CRN keyword search on a second session, so a listing in progress is never disturbed
- Remaining seats are `seatsAvailable`, capped by `crossListAvailable` for cross-listed sections
- A lost session (`pathMode: null`) is re-initialised, never mistaken for a cancelled section
- A tracked section counts as missing only from a complete listing (one session, one totalCount, every row accounted for), and the miss that would delist it is confirmed by a CRN lookup first
- A track's first reading is a baseline; later transitions (closed to open, open to closed) send email via Resend
- Consecutive unparseable responses pause all requests (systemic failure guard)
- Writes a heartbeat to `app_state` every sweep (and at least once a minute) and emails `ALERT_EMAIL` once per incident

## Database Schema

### Users
- id, google_id, email, hashed_password, is_active, created_at

### Courses
- id, crn, course_code, title, instructor, time, days, term_code, term_name, section, is_listed
- seats_capacity, seats_enrolled, seats_remaining
- last_checked, created_at, updated_at

### Tracks
- id, user_id, course_id
- last_status, last_seats, last_notified, last_checked
- notify_on_open, notify_on_close, is_active
- created_at

### NotificationLogs
- id, user_id, course_id
- notification_type, message, status, error_message
- created_at

### AppState
- key, value (resolved terms, sniper heartbeat, alert state)

## Configuration

Edit `.env` to configure:

- **DATABASE_URL**: SQLite (default) or PostgreSQL connection string
- **SECRET_KEY**: JWT signing secret. Required, with no default: the app raises a `ValidationError` at startup if it is missing
- **GOOGLE_CLIENT_ID**: OAuth Client ID, used as the expected audience when validating Google ID tokens. Must match the frontend's `VITE_GOOGLE_CLIENT_ID`
- **RESEND_API_KEY**: Resend credentials for email notifications
- **PROXY_URL**: Optional proxy for rotating IPs
- **INVENTORY_CRON**: Cron expression for inventory scraper schedule
- **SNIPER_PACER_START_RATE** / **SNIPER_PACER_MIN_RATE** / **SNIPER_PACER_MAX_RATE**: Request rate band for the adaptive pacer (every HTTP request counts)
- **SNIPER_MIN_SWEEP_SECONDS**: Shortest gap between the starts of two bulk sweeps of every tracked course
- **CURRENT_TERM_CODE** / **CURRENT_TERM_NAME**: Leave empty for automatic term selection; set only to override
- **ALERT_EMAIL**: Admin address for "sniper not functioning" and "recovered" emails
- **HEALTHCHECK_PING_URL**: Optional dead-man's switch pinged after every healthy sweep
- **INVENTORY_SUBJECTS**: Comma-separated subject list for the inventory scraper
- **RUN_STARTUP_INVENTORY_ONCE**: Run current-term inventory once on each worker start
- **ENABLE_RECURRING_INVENTORY**: Keep inventory scraping on cron after the startup scrape

## Development

**Database migrations** (if using Alembic):
```bash
alembic revision --autogenerate -m "Description"
alembic upgrade head
```

**Reset database**:
```bash
rm purdue_courses.db
# Restart the API server to recreate tables
```
