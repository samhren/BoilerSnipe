---
name: BoilerSnipe
description: Purdue section seat tracker that draws seats as seats and puts each instructor's grade history beside the section.
colors:
  ground: "#ecebe6"
  surface: "#fbfaf7"
  surface-raised: "#f3f2ee"
  hairline: "#d9d7d0"
  hairline-strong: "#bdbab2"
  ink: "#141517"
  ink-muted: "#4a4944"
  ink-faint: "#68665f"
  old-gold: "#cfb991"
  old-gold-ink: "#7a5c00"
  rush-gold: "#daaa00"
  rush-gold-hover: "#e8ba16"
  open-green: "#196e40"
  open-green-fill: "#237a4c"
  limited-orange: "#9e4b00"
  limited-orange-fill: "#e88014"
  full-grey: "#78766f"
  empty-seat: "#d9d7d0"
  danger: "#b42318"
  danger-tint: "#fdecea"
  night: "#0f1012"
  night-surface: "#17191c"
  night-surface-raised: "#1e2024"
  night-hairline: "#2a2d31"
  night-hairline-strong: "#3e4147"
  night-ink: "#ebe9e3"
  night-ink-muted: "#a8a59d"
  night-ink-faint: "#8a877f"
  night-rush-gold-hover: "#ecc01e"
  night-open-green: "#5fbf86"
  night-limited-orange: "#f59a3e"
  night-empty-seat: "#2c2f34"
  night-danger: "#f97066"
  night-danger-tint: "#341816"
typography:
  display:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "4.5rem"
    fontWeight: 700
    lineHeight: 0.95
    letterSpacing: "-0.01em"
  headline:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "2.25rem"
    fontWeight: 600
    lineHeight: 1.1
  title:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "1.5rem"
    fontWeight: 600
    lineHeight: 1.25
  seat-count:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "3rem"
    fontWeight: 700
    lineHeight: 1
  course-code:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "1.25rem"
    fontWeight: 700
    lineHeight: 1
  time:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "1.125rem"
    fontWeight: 600
    lineHeight: 1.55
  body:
    fontFamily: "Barlow, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "1rem"
    fontWeight: 400
    lineHeight: 1.5
    fontFeature: "\"tnum\" 1"
  body-sm:
    fontFamily: "Barlow, system-ui, -apple-system, Segoe UI, sans-serif"
    fontSize: "0.875rem"
    fontWeight: 400
    lineHeight: 1.43
    fontFeature: "\"tnum\" 1"
  label:
    fontFamily: "Barlow Condensed, Barlow, system-ui, sans-serif"
    fontSize: "0.75rem"
    fontWeight: 600
    lineHeight: 1.33
    letterSpacing: "0.08em"
rounded:
  cell: "1px"
  seat: "2px"
  block: "4px"
  md: "6px"
  lg: "8px"
  xl: "12px"
  full: "9999px"
spacing:
  cell-gap: "2px"
  seat-gap: "3px"
  row-y: "12px"
  gutter: "16px"
  gutter-wide: "24px"
  section: "40px"
components:
  button-primary:
    backgroundColor: "{colors.rush-gold}"
    textColor: "{colors.night}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.lg}"
    padding: "10px 16px"
  button-primary-hover:
    backgroundColor: "{colors.rush-gold-hover}"
  button-secondary:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
    padding: "10px 16px"
  button-secondary-hover:
    backgroundColor: "{colors.surface-raised}"
  button-quiet:
    textColor: "{colors.ink-muted}"
    rounded: "{rounded.lg}"
    padding: "10px 16px"
  input:
    backgroundColor: "{colors.surface}"
    textColor: "{colors.ink}"
    rounded: "{rounded.lg}"
    padding: "10px 16px"
  chip:
    textColor: "{colors.ink-muted}"
    typography: "{typography.body-sm}"
    rounded: "{rounded.full}"
    padding: "4px 12px"
  chip-pressed:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
  panel:
    backgroundColor: "{colors.surface}"
    rounded: "{rounded.xl}"
  day-on:
    backgroundColor: "{colors.ink}"
    textColor: "{colors.ground}"
    rounded: "{rounded.block}"
    size: "20px"
  day-off:
    backgroundColor: "{colors.surface-raised}"
    textColor: "{colors.ink-faint}"
    rounded: "{rounded.block}"
    size: "20px"
  seat-open:
    backgroundColor: "{colors.open-green-fill}"
    rounded: "{rounded.seat}"
  seat-limited:
    backgroundColor: "{colors.limited-orange-fill}"
    rounded: "{rounded.seat}"
  seat-taken:
    backgroundColor: "{colors.empty-seat}"
    rounded: "{rounded.seat}"
  grade-bar:
    backgroundColor: "{colors.old-gold}"
    rounded: "{rounded.seat}"
---

# Design System: BoilerSnipe

## Overview

**Creative North Star: "The Game-Day Seating Chart"**

BoilerSnipe reads like the seating chart at a Purdue home game.
Seats are drawn as seats: lit cells are open, dark cells are taken, and a course row carries a strip of section cells the way a stadium map carries sections.
Numbers that matter (seats left, meeting times, course codes, GPAs) are set large in Barlow Condensed, like the figures on a ticket stub, and everything around them stays quiet.

The site plays two games from one set of tokens.
Day game is concrete and ink: a warm grey ground (#ecebe6) with off-white surfaces.
Night game is the near-black (#0f1012) of a lit stadium, chosen for the student checking registration on a phone at midnight.
Theme follows the system by default, with a remembered three-way toggle (system, light, dark), applied before first paint so neither game flashes into the other.
The top bar follows the theme like every other surface.

Structure comes from 1px hairlines and tonal steps, not from boxes or shadows.
Search results refuse the SaaS card grid with status pills: they are one panel of course rows divided by hairlines, each row opening in place into a week grid, a grade chart, and a dense section table.

**Key Characteristics:**
- Seat state is drawn, never only described: seat blocks, mix bars, and colored week-grid blocks.
- Condensed numerals for every figure a student scans; regular Barlow for every sentence.
- Ticket field labels (SEATS / CRN / DAYS / TIME) in small uppercase condensed type over their values.
- Hairline rules and tonal surfaces carry the structure; the interface is flat.
- One action color, one brand color, three seat-state colors, nothing decorative.

## Colors

A neutral concrete-and-ink palette with Purdue old gold for brand, Rush gold for the single action, and green, orange, and grey reserved for seat state.
Every color is a CSS custom property holding RGB channels (`frontend/src/index.css`), redefined under `[data-theme='dark']`, so Tailwind opacity modifiers work in both games.
Frontmatter lists the day-game value under the plain name and the night-game value under the `night-` prefix.

### Primary
- **Rush Gold** (#daaa00, hover #e8ba16 day / #ecc01e night): The primary action fill (Search, Sign up, Add a section, Find another section) with night text (#0f1012) on it.
  Also the "you are pointing at this" color: focus outlines, input caret, text selection at 35%, the checked toggle track, the active section row at 10%, and the ring on an active week-grid block.

### Secondary
- **Old Gold** (#cfb991, both games): Purdue brand gold as a fill. Grade-distribution bars and instructor GPA bars.
- **Old Gold Ink** (#7a5c00 day / #cfb991 night): Old gold as text. The "Snipe" half of the wordmark and "Teaching this term" markers.

### Seat State
- **Open Green** (fill #237a4c; text #196e40 day / #5fbf86 night): More than five seats remain. Seat cells, mix-bar cells, week-grid blocks (white text), and open counts in summaries.
- **Limited Orange** (fill #e88014; text #9e4b00 day / #f59a3e night): One to five seats remain. Fills carry night text.
- **Full Grey** (#78766f) and **Empty Seat** (#d9d7d0 day / #2c2f34 night): No seats remain. Empty Seat is the unlit seat cell, the full share of a mix bar, and the track of GPA bars.
- **Danger** (#b42318 day / #f97066 night, tint #fdecea / #341816): Cancelled sections, errors, and the destructive Remove confirmation. Tint backgrounds with a danger border at 40%.

### Neutral
- **Concrete Ground / Night** (#ecebe6 / #0f1012): Page background and top bar.
- **Surface** (#fbfaf7 / #17191c): Panels, cards, inputs, secondary buttons.
- **Surface Raised** (#f3f2ee / #1e2024): Hover fills, expanded course detail (at 60%), skeletons, off days in the day strip.
- **Hairline** (#d9d7d0 / #2a2d31) and **Hairline Strong** (#bdbab2 / #3e4147): Hairline divides rows and frames panels; Hairline Strong borders controls (inputs, chips, secondary buttons) and draws chart baselines.
- **Ink** (#141517 / #ebe9e3), **Ink Muted** (#4a4944 / #a8a59d), **Ink Faint** (#68665f / #8a877f): Primary text, secondary text, and labels or metadata.

### Named Rules
**The One Action Rule.** Rush gold fills only the primary action and marks focus or the item under the pointer; it never carries seat state, brand, or decoration.

**The Seat Colors Mean Seats Rule.** Green, orange, and grey appear only where they report a section's seats (more than five, one to five, none); unchecked sections draw dashed outlines instead of any state color.

**The Fixed Scale Rule.** Every grade chart uses one fixed 0 to 60% scale, so two charts compare by eye across courses and instructors; a bar past 60% draws full height with a notch at its top.

## Typography

**UI Font:** Barlow (400, 500, 600), falling back to system-ui, -apple-system, Segoe UI, sans-serif.
**Figure Font:** Barlow Condensed (500, 600, 700), falling back to Barlow.
**Mono:** ui-monospace, SFMono-Regular, Menlo, for code on long-form pages only.

Both families are self-hosted from `frontend/public/fonts` as latin and latin-ext woff2 subsets with `font-display: swap`.
Barlow is a sturdy grotesque with the feel of stadium signage; its condensed cut packs large numerals into tight table columns.
Tabular figures (`tnum`) are on for the whole body so counts and times align.

### Hierarchy
- **Display** (Condensed 700, 3rem mobile / 4.5rem desktop, line-height 0.95, -0.01em): The home hero headline only.
- **Headline** (Condensed 600, 1.875rem mobile / 2.25rem desktop): Page titles (Search courses, Your sections).
- **Title** (Condensed 600, 1.5rem, line-height 1.25): Course codes on tracking cards, step titles, long-form h2; 1.25rem for panel headings such as "Your week".
- **Seat Count** (Condensed 700, 3rem, line-height 1): The remaining-seat figure on tracking cards, with "/ capacity seats" in 1.125rem medium faint; 1.5rem in section rows.
- **Course Code** (Condensed 700, 1.25rem, line-height 1): Course codes on search rows.
- **Time** (Condensed 600, 1.125rem): Meeting times and GPA figures in tables.
- **Body** (Barlow 400, 1rem, line-height 1.5): Sentences; long-form paragraphs capped at 70ch.
- **Body Small** (Barlow 400, 0.875rem): Metadata, summaries, buttons, chips, nav links.
- **Label** (Condensed 600, 0.75rem, 0.08em tracking, uppercase, Ink Faint): Ticket field labels, table headers, week-grid day headers, panel captions; seat-state labels tint it with the state color.

### Named Rules
**The Figures Are Condensed Rule.** Any number a student scans (seats, CRN in labels, times, GPA, course codes) is set in Barlow Condensed; any sentence is set in Barlow.

## Layout

Content sits in a centered 72rem column (`max-w-6xl`) with 16px gutters on phones and 24px from 640px up.
Pages open with 24px vertical padding on phones and 40px from 640px; the home page uses 56px and 80px bands divided by a hairline.
Tailwind's default breakpoints apply (sm 640px, md 768px, lg 1024px); the search row grid switches on at md and the course detail's three columns at lg.

Search is one bordered panel of full-width course rows (14px vertical padding).
At md a row is a fixed grid: course code (6.5rem), title, summary (13rem), section-mix bar (11rem), chevron.
The expanded detail lays out instructors, week grid, and grades in three columns (1fr, 1.15fr, 1fr); on phones the week grid comes first.
The section table below uses fixed columns (seats 7.5rem, CRN 4.5rem, days 8.5rem, time 10rem, instructor, action 7.5rem) and stacks into a two-column layout under md.

The dashboard places tracking cards in a 1 / 2 / 3 column grid with 16px gaps under a collapsible week schedule.
Density is high in tables and generous in sentences; the tightest spacing in the system is between seat cells (2px and 3px).

## Elevation & Depth

The interface is flat.
Depth comes from tonal steps (ground, surface, surface raised) and 1px hairlines, not from shadows.

**Shadow Vocabulary** (each is a single, functional exception):
- `0 18px 50px rgb(0 0 0 / 0.12)` day, `0 24px 60px rgb(0 0 0 / 0.45)` night: Lifts the illustrative example ticket on the home hero, the one object presented as a physical thing.
- `0 2px 8px rgb(0 0 0 / 0.25)` with a 2px Rush ring: The active block in a week grid, raised above overlapping neighbors.
- `0 1px 2px rgb(0 0 0 / 0.12)`: The selected segment of the theme toggle.
- `0 1px 2px rgb(0 0 0 / 0.3)`: The thumb of the notification switch.

### Named Rules
**The Hairline Rule.** Separate with a 1px hairline or a tonal step; a shadow is allowed only to lift something the student is actively pointing at or that stands for a physical object.

## Shapes

Corners are softly squared, and they get smaller as the element gets more data-like.
Panels and tracking cards use 12px; buttons, inputs, notices, and the framed week grid use 8px; nav links and toggle segments use 6px.
Day-strip boxes and week-grid blocks use 4px, seat cells and grade bars 2px (top corners only on bars), and mix-bar cells 1px.
Chips, switches, and GPA bars are fully round.

Borders are 1px everywhere except the 2px ink rule over each home "How it works" step.
Unchecked seat cells use a dashed Hairline Strong border, and the empty week-grid state uses a dashed box, so "not known" reads differently from "empty".

## Components

### Buttons
Sturdy and short, like ticket-window buttons.
- **Shape:** 8px radius, 10px by 16px padding, Body Small at 600, 8px gap for an optional 16px icon.
- **Primary:** Rush gold fill, night text, hover to the lighter Rush. Search uses a 48px height with 24px padding and 1rem text.
- **Secondary:** Surface fill, Hairline Strong border, ink text, hover to Surface Raised.
- **Quiet:** No fill, Ink Muted text, hover to Surface Raised with ink text. Remove buttons on tracking cards hover to danger text.
- **Destructive confirm:** Danger fill with white text, shown only after a "Stop tracking?" step.
- **Disabled:** 50% opacity, not-allowed cursor. Focus is the global 2px Rush outline with 2px offset.

### Track Button
The per-section action in search tables.
Secondary button at 6px by 12px with a bell icon; once tracked it becomes a non-interactive bordered "Tracking" label with a green check.

### Chips
Filters and section-type tabs.
Fully round, Hairline Strong border, Ink Muted Body Small, 4px by 12px.
Hover darkens border and text; pressed (`aria-pressed`) inverts to an ink fill with ground text.
Groups of chips are separated by a 1px vertical hairline.

### Inputs
Surface fill, Hairline Strong border, 8px radius, 10px by 16px, 1rem text with Ink Faint placeholder.
Focus turns the border Rush with a 2px Rush ring at 30%; the caret is Rush.
The search field is 48px tall at 17px text with a leading 20px search icon.

### Panels and Tracking Cards
- **Panel:** Surface fill, Hairline border, 12px radius. Holds search results, empty states, and the week schedule.
- **Tracking Card:** A ticket stub. A seat-state label (Label, state color) over a Seat Count figure, then a 40-cell seat block, then a hairline and the course code, title, a day strip with time between hairlines, notification switches, and Remove. Cancelled cards switch to a danger border at 50% and a danger tint notice. A card reached from the week schedule gets a 2px Rush ring with a ground-colored offset for 1.6 seconds.

### Navigation
Sticky 56px top bar on the theme's ground with a bottom hairline.
Mark and wordmark ("Boiler" in ink, "Snipe" in Old Gold Ink, Condensed 700 at 22px) on the left, text links in Body Small 500 (Ink Faint, active and hover to ink), theme toggle and account on the right.
Under 640px a 40px menu button opens a stacked list separated by hairlines.

### Theme Toggle
A three-segment radio group (system, light, dark) of 28px icon buttons inside a Hairline Strong border; the selected segment takes Surface Raised and a 1px shadow.

### Signature: Seat Block
A grid of square cells (2px radius) drawing a section's seats.
Lit cells take the state fill, unlit cells take Empty Seat, and unchecked sections draw dashed outlines.
Large sections scale down to the cell count (40 cells in 20 columns on cards; 20 cells in 10 columns in tables), but any open seat lights at least one cell.

### Signature: Section-Mix Bar
A 10px strip on each course row: one cell per section (up to 40), sorted open, limited, full, with 2px gaps; larger courses switch to proportional bands.

### Signature: Day Strip
M T W R F as 20px or 24px condensed boxes (4px radius); meeting days invert to ink with ground text, others sit on Surface Raised; weekend meetings append as "+S".

### Signature: Week Grid
A Monday to Friday time grid (8am to 5pm minimum, hour hairlines at 60%) with Label day headers.
Blocks are 4px-radius condensed labels colored by seat state (open green with white text, limited orange with night text, full on Empty Seat, cancelled on danger tint).
Overlapping meetings share the column in lanes.
Hovering a block or its section row highlights both; the others dim to 40%.

### Signature: Grade Chart
Old gold bars on the fixed 0 to 60% scale, with plus, plain, and minus bars side by side under each letter and the letter's total above its tallest bar.
W and U bars use Hairline Strong.
When an instructor is selected, a 2px ink tick on each bar marks the course average.
Bars sit on a Hairline Strong baseline with 11px condensed letter labels.

## Do's and Don'ts

### Do:
- **Do** draw seat state with Seat Blocks, mix bars, or colored week-grid blocks, and give each drawing an `aria-label` sentence such as "3 of 120 seats open".
- **Do** use Rush gold (#daaa00) for the one primary action in a view, and for focus, selection, and active highlights.
- **Do** keep limited seats on their own orange (#e88014 fill) so they never read as the action color.
- **Do** set every scanned figure in Barlow Condensed and every sentence in Barlow, with tabular figures on.
- **Do** label values with ticket field labels (0.75rem condensed 600, 0.08em, uppercase, Ink Faint).
- **Do** divide with 1px hairlines (#d9d7d0 day / #2a2d31 night) and tonal steps.
- **Do** put every grade chart on the shared 0 to 60% scale.
- **Do** define new colors as RGB-channel custom properties in both `:root` and `[data-theme='dark']`.
- **Do** show "Not checked" or "Checking" instead of a number when a count is not live.

### Don't:
- **Don't** render search results as a grid of cards with status pills; they are course rows in one panel.
- **Don't** use Rush gold, old gold, or any accent for seat state, and don't use green, orange, or grey for anything except seats.
- **Don't** give a chart its own scale.
- **Don't** add shadows for general elevation; separate with hairlines and tonal steps.
- **Don't** nest a bordered panel inside another; an inner region takes a tonal fill (Surface Raised at 60%) or a hairline, and the only bordered box allowed inside a card is a danger-tint notice.
- **Don't** use icon packages or glyph icons; add paths to `Icon.jsx` on its 24px grid with a 1.75 stroke.
