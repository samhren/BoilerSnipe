# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Purdue students during registration and the add/drop window.
They are trying to get into a section that is full, and to pick between sections of a course they need.
Most visits are short and repeated: search a course, track a CRN, come back to the dashboard to see whether anything opened.
Many visits happen on a phone, often late at night when registration windows open.
(Inferred from the repo and README; not separately confirmed.)

## Product Purpose

BoilerSnipe watches the Purdue sections a student asks it to watch and emails them when a full section gets an open seat.
Search results also show historical grade distributions so students can compare instructors before they commit to a section.
Success is a student getting the seat they wanted, and choosing it with real information.

## Positioning

Free, built by a Purdue student, not a business.
Openly documents exactly what it reads from Purdue and how often (About page, TRANSPARENCY.md).
Combines live seat status with per-instructor grade history in one place.

## Operating Context

Used alongside myPurdue / Banner registration.
Students copy CRNs from BoilerSnipe into Purdue's registration system.
Terms are named like "Spring 2027"; courses like "CS 18000"; days use Purdue's letters M T W R F S U.

## Capabilities and Constraints

- Search by subject, course code, CRN, or text; filter by day and schedule type.
- Track a section; toggle notify-on-open and notify-on-close; remove a track.
- Sections Purdue cancels are flagged and no longer checked.
- Weekly schedule view of tracked sections.
- Grade data: per-section percentages (A+ through F, W, and S/U for pass/fail courses) from Fall 2021 to Spring 2026, no enrollment counts, so averages across sections are unweighted.
- Google sign-in plus email/password.
- Frontend: React 18, Vite, Tailwind 3.

## Brand Commitments

Name: BoilerSnipe.
"Not affiliated with Purdue University" must stay visible.
Existing mark at `frontend/public/boilersnipe.svg`.

## Evidence on Hand

Real grade data (`backend/data/purdue_grades_recent.json`), real course inventory via the API.
No testimonials, user counts, or press; do not invent them.

## Product Principles

- Tell the truth about state: never show a stale number as live.
- Help the student decide fast: the seat count and the grade picture should read at a glance.
- Transparency over polish when they conflict.
