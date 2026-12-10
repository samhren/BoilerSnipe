---
version: 1
slug: "frontend-src-pages-search-jsx"
primary_target: "frontend/src/pages/Search.jsx"
related_targets: ["frontend/src/pages/Dashboard.jsx","frontend/src/pages/Home.jsx"]
---

# Search surface (and the rest of BoilerSnipe)

Scope: whole site, frontend only. Mode: Operate (search, dashboard), Persuade (home). Audience: Purdue students during registration, often on phones at night. Job: pick a section with real information, track it, get the seat. Constraints: search API caps at 50 sections and hides seat counts for untracked sections; grade data is unweighted per-section percentages. Dark mode follows system with a remembered toggle.

## Direction contract

THESIS: Seats are shown as seats. Search results are grouped by course like a stadium seating chart, refusing the generic SaaS card grid with pills.

OWN-WORLD: Night-game near-black (#0f1012) or day-game concrete (#ecebe6) ground; Purdue old gold for brand, Rush gold (#daaa00) only for the main action; green/amber/grey for open/limited/full. Barlow for UI, Barlow Condensed for course codes, seat counts and times. Ticket field labels (SEC / CRN / DAYS) over values, 1px hairline rules, no nested boxes.

STORY: The student searches a subject or course, scans course rows with a section-mix bar, opens one to see instructors ranked by GPA, a week grid of when sections meet, the grade distribution on a fixed scale, and a dense section table; they track a section and see it on their dashboard.

FIRST VIEWPORT: Top bar, search field with gold Search button, filter chips, then course rows; the single-course result opens automatically with the week grid in its header.

FORM: Course list (course-first, week grid), grounded candidate 1 (user re-roll steer: "variations of the original first one"), seed:3f33d8c16fb69e35.

FINISH: "unreviewed and undocumented is unfinished; this build ends with the finish review, the verdict, DESIGN.md, and every shipping raster carrying its provenance"
