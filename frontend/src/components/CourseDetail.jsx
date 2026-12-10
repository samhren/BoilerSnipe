import { useEffect, useMemo, useRef, useState } from 'react';
import { gradesAPI } from '../services/api';
import GradeChart from './GradeChart';
import WeekGrid from './WeekGrid';
import SectionRow from './SectionRow';
import SeatLegend from './SeatLegend';
import { seatState } from '../lib/seats';
import { parseTimeRange, WEEKDAYS, meetingDays } from '../lib/schedule';
import {
  byInstructor,
  displayListingName,
  formatGpa,
  formatShare,
  listingInstructors,
  sameInstructor,
  summarize,
} from '../lib/grades';

// Grades never change during a visit; fetch each course once.
const gradeCache = new Map();

const useGrades = (courseCode) => {
  const [state, setState] = useState(() => gradeCache.get(courseCode) || { status: 'loading' });
  const [attempt, setAttempt] = useState(0);

  useEffect(() => {
    if (gradeCache.has(courseCode)) {
      setState(gradeCache.get(courseCode));
      return undefined;
    }
    let cancelled = false;
    setState({ status: 'loading' });
    gradesAPI
      .getByCourseCode(courseCode)
      .then((res) => {
        const next = { status: 'ready', records: res.data.records || [] };
        gradeCache.set(courseCode, next);
        if (!cancelled) setState(next);
      })
      .catch((err) => {
        const next = err.response?.status === 404 ? { status: 'none' } : { status: 'error' };
        if (next.status === 'none') gradeCache.set(courseCode, next);
        if (!cancelled) setState(next);
      });
    return () => { cancelled = true; };
  }, [courseCode, attempt]);

  return [state, () => setAttempt((n) => n + 1)];
};

const scoreLabel = (summary) =>
  summary.isPassFail ? `${formatShare(summary.buckets.S)} S` : formatGpa(summary.gpa);

const InstructorList = ({ instructors, selected, onSelect, teaching }) => {
  const [showAll, setShowAll] = useState(false);
  const visible = showAll ? instructors : instructors.slice(0, 6);

  return (
    <div>
      <h4 className="field-label mb-2">Average GPA by instructor</h4>
      <ul className="divide-y divide-line border-y border-line">
        {visible.map((inst) => {
          const s = inst.summary;
          const isSelected = selected === inst.name;
          const isTeaching = teaching.has(inst.name);
          const width = s.isPassFail ? s.buckets.S * 100 : s.gpa != null ? Math.max(0, (s.gpa - 1.5) / 2.5) * 100 : 0;
          return (
            <li key={inst.name}>
              <button
                type="button"
                aria-pressed={isSelected}
                onClick={() => onSelect(isSelected ? null : inst.name)}
                className={`grid w-full grid-cols-[minmax(0,1fr)_4.5rem_2.75rem] items-center gap-3 px-2 py-2 text-left text-sm transition-colors duration-150 ${
                  isSelected ? 'bg-rush/15' : 'hover:bg-surface-2'
                }`}
              >
                <span className="min-w-0">
                  <span className="block truncate text-ink">{inst.display}</span>
                  <span className="block text-xs text-faint">
                    {isTeaching ? <span className="font-medium text-gold-ink">Teaching this term · </span> : null}
                    {s.terms} {s.terms === 1 ? 'term' : 'terms'}
                  </span>
                </span>
                <span className="relative h-1.5 rounded-full bg-seat" aria-hidden="true">
                  <span className="absolute inset-y-0 left-0 rounded-full bg-gold" style={{ width: `${width}%` }} />
                </span>
                <span className="text-right font-cond text-lg font-semibold">{scoreLabel(s)}</span>
              </button>
            </li>
          );
        })}
      </ul>
      {instructors.length > 6 && (
        <button type="button" onClick={() => setShowAll(!showAll)} className="mt-2 text-sm font-medium text-ink-2 hover:text-ink">
          {showAll ? 'Show fewer' : `Show all ${instructors.length} instructors`}
        </button>
      )}
    </div>
  );
};

const GradePanel = ({ grades, retry, instructors, courseSummary, selected, onSelect, teaching }) => {
  if (grades.status === 'loading') {
    return <div className="h-40 animate-pulse rounded-lg bg-surface-2" aria-label="Loading grades" />;
  }
  if (grades.status === 'error') {
    return (
      <p className="text-sm text-ink-2">
        Could not load grade history.{' '}
        <button type="button" onClick={retry} className="font-medium text-ink underline">Try again</button>
      </p>
    );
  }
  if (grades.status === 'none' || !courseSummary) {
    return <p className="text-sm text-faint">No grade history for this course. Purdue publishes grades for most undergraduate courses after each term.</p>;
  }

  const inst = instructors.find((i) => i.name === selected);
  const shown = inst ? inst.summary : courseSummary;

  return (
    <div>
      <div className="mb-2 flex items-baseline justify-between gap-3">
        <h4 className="field-label">{inst ? `${inst.display} vs course` : 'Course grades'}</h4>
        <span className="text-sm text-ink-2">
          {shown.isPassFail ? 'Pass / fail' : <>Avg GPA <b className="font-cond text-lg text-ink">{formatGpa(shown.gpa)}</b></>}
        </span>
      </div>
      <GradeChart summary={shown} compare={inst ? courseSummary : null} />
      <p className="mt-2 text-xs text-faint">
        {shown.sections} {shown.sections === 1 ? 'section' : 'sections'}, {shown.firstTerm}
        {shown.lastTerm !== shown.firstTerm ? ` to ${shown.lastTerm}` : ''}. Each section counts equally.
        {[...Object.values(shown.steps || {}).flat(), ...Object.values(shown.buckets)].some((v) => v > 0.6) && (
          <> Bars share one scale up to 60%; a notched bar goes past it.</>
        )}
        {inst && <> The dark tick on each bar is the course average.</>}
      </p>
      {inst && (
        <dl className="mt-3 grid grid-cols-2 gap-x-6 border-t border-line text-sm">
          {inst.history.map((h) => (
            <div key={h.period} className="flex items-baseline justify-between border-b border-line py-1.5">
              <dt className="text-ink-2">{h.label}</dt>
              <dd className="font-cond text-base font-semibold">{scoreLabel(h.summary)}</dd>
            </div>
          ))}
        </dl>
      )}
      {instructors.length > 0 && !inst && (
        <p className="mt-2 text-xs text-faint">Pick an instructor to compare them with the course.</p>
      )}
    </div>
  );
};

const CourseDetail = ({ group, trackedKeys, trackingKey, trackErrors, onTrack, truncated }) => {
  const types = useMemo(() => {
    const counts = new Map();
    group.sections.forEach((s) => counts.set(s.schedule_type || 'Other', (counts.get(s.schedule_type || 'Other') || 0) + 1));
    return [...counts.entries()].sort((a, b) => (a[0] === 'Lecture' ? -1 : b[0] === 'Lecture' ? 1 : b[1] - a[1]));
  }, [group.sections]);
  const [type, setType] = useState(types[0][0]);
  const [active, setActive] = useState(null);
  const [selected, setSelected] = useState(null);
  const [grades, retry] = useGrades(group.code);
  const rowRefs = useRef({});

  const sections = group.sections.filter((s) => (s.schedule_type || 'Other') === type);

  const records = grades.status === 'ready' ? grades.records : [];
  const courseSummary = useMemo(() => summarize(records), [records]);
  const instructors = useMemo(
    () => byInstructor(records).sort((a, b) => (b.summary.gpa ?? b.summary.buckets.S) - (a.summary.gpa ?? a.summary.buckets.S)),
    [records],
  );

  // Which grade-record instructors teach a section listed this term.
  const matchFor = useMemo(() => {
    const map = new Map();
    group.sections.forEach((s) => {
      const name = listingInstructors(s.instructor)[0];
      const inst = name && instructors.find((i) => sameInstructor(name, i.name));
      if (inst) map.set(s.crn, inst);
    });
    return map;
  }, [group.sections, instructors]);
  const teaching = useMemo(() => new Set([...matchFor.values()].map((i) => i.name)), [matchFor]);

  const events = [];
  const unscheduled = [];
  sections.forEach((s) => {
    const range = parseTimeRange(s.time);
    const days = meetingDays(s.days).map((d) => WEEKDAYS.findIndex((w) => w.letter === d)).filter((i) => i >= 0);
    if (!range || days.length === 0) {
      unscheduled.push(s);
      return;
    }
    const state = seatState(s);
    days.forEach((day) =>
      events.push({
        key: `${s.crn}-${day}`,
        id: s.crn,
        day,
        ...range,
        kind: state.kind,
        label: displayListingName(s.instructor).split(' ').pop(),
        sublabel: s.section ? `Sec ${s.section}` : s.crn,
        title: `${s.section ? `Section ${s.section}, ` : ''}CRN ${s.crn}: ${state.label}`,
      }),
    );
  });

  const scrollToRow = (crn) => {
    rowRefs.current[crn]?.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    setActive(crn);
  };

  return (
    <div className="border-t border-line bg-surface-2/60 px-4 pb-2 pt-4 sm:px-5">
      {types.length > 1 && (
        <div role="tablist" aria-label="Section type" className="mb-4 flex flex-wrap gap-2">
          {types.map(([t, n]) => (
            <button
              key={t}
              role="tab"
              type="button"
              aria-selected={t === type}
              aria-pressed={t === type}
              onClick={() => { setType(t); setActive(null); }}
              className="chip"
            >
              {t} <span className="text-faint">{n}</span>
            </button>
          ))}
        </div>
      )}

      <div className="grid gap-6 lg:grid-cols-[1fr_1.15fr_1fr]">
        <div className="order-3 lg:order-1">
          {grades.status === 'ready' && instructors.length > 0 ? (
            <InstructorList instructors={instructors} selected={selected} onSelect={setSelected} teaching={teaching} />
          ) : grades.status === 'loading' ? (
            <div className="h-40 animate-pulse rounded-lg bg-surface-2" />
          ) : null}
        </div>
        <div className="order-1 lg:order-2">
          <h4 className="field-label mb-2">When {type.toLowerCase()} sections meet</h4>
          {events.length > 0 ? (
            <WeekGrid events={events} activeId={active} onHover={setActive} onSelect={scrollToRow} height={280} compact={events.length > 24} framed={false} />
          ) : (
            <p className="rounded-lg border border-dashed border-line-strong p-4 text-sm text-faint">No set meeting times for these sections.</p>
          )}
          {events.length > 0 && (
            <SeatLegend
              className="mt-2"
              kinds={['open', 'limited', 'full', 'unchecked'].filter((k) => events.some((e) => e.kind === k))}
            />
          )}
          {events.length > 0 && unscheduled.length > 0 && (
            <p className="mt-2 text-xs text-faint">
              {unscheduled.length} {unscheduled.length === 1 ? 'section has' : 'sections have'} no set meeting time.
            </p>
          )}
        </div>
        <div className="order-2 lg:order-3">
          <GradePanel
            grades={grades}
            retry={retry}
            instructors={instructors}
            courseSummary={courseSummary}
            selected={selected}
            onSelect={setSelected}
            teaching={teaching}
          />
        </div>
      </div>

      <div className="mt-6 border-t border-line-strong">
        <div className="hidden grid-cols-[7.5rem_4.5rem_8.5rem_10rem_minmax(0,1fr)_7.5rem] gap-x-4 border-b border-line py-2 md:grid">
          {['Seats', 'CRN', 'Days', 'Time', 'Instructor', ''].map((h) => (
            <span key={h} className="field-label">{h}</span>
          ))}
        </div>
        {sections.map((s) => {
          const key = `${s.term_code}:${s.crn}`;
          return (
            <SectionRow
              key={key}
              ref={(el) => { rowRefs.current[s.crn] = el; }}
              course={s}
              instructorGpa={matchFor.get(s.crn)?.summary.gpa}
              active={active === s.crn}
              onHover={setActive}
              isTracked={trackedKeys.has(key)}
              isTracking={trackingKey === key}
              error={trackErrors[key]}
              onTrack={() => onTrack(s)}
            />
          );
        })}
      </div>
      {truncated && (
        <p className="mt-2 text-xs text-faint">
          This course may have more sections than shown. Search {group.code} on its own to see all of them.
        </p>
      )}
      <div className="h-3" />
    </div>
  );
};

export default CourseDetail;
