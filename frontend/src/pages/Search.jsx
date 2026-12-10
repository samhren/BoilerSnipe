import { useEffect, useMemo, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { coursesAPI, termAPI, tracksAPI } from '../services/api';
import rybbit from '../services/rybbit';
import CourseGroup from '../components/CourseGroup';
import Icon from '../components/Icon';
import { ALL_DAYS } from '../lib/schedule';
import { hasOpenSeats, seatState } from '../lib/seats';

// The search API returns at most this many sections.
const RESULT_CAP = 50;

const EXAMPLES = [
  { q: 'CS 18000', note: 'one course' },
  { q: 'MA', note: 'a whole subject' },
  { q: 'data science', note: 'words in a title' },
];

const getQueryType = (query) => {
  const normalized = query.trim();
  if (/^\d{5}$/.test(normalized)) return 'crn';
  if (/^[a-zA-Z]{2,6}$/.test(normalized)) return 'subject';
  if (/^[a-zA-Z]{2,6}[\s-]*\d+$/.test(normalized)) return 'course_code';
  return 'text';
};

const groupByCourse = (sections) => {
  const groups = new Map();
  sections.forEach((s) => {
    const key = `${s.term_code}:${s.course_code}`;
    if (!groups.has(key)) groups.set(key, { key, code: s.course_code, title: s.title, sections: [] });
    groups.get(key).sections.push(s);
  });
  return [...groups.values()];
};

const splitParam = (value) => new Set(value ? value.split(',') : []);

const Search = () => {
  const [searchParams, setSearchParams] = useSearchParams();
  const initialQuery = searchParams.get('q') || '';

  const [query, setQuery] = useState(initialQuery);
  const [courses, setCourses] = useState([]);
  const [lastQuery, setLastQuery] = useState('');
  const [trackedKeys, setTrackedKeys] = useState(new Set());
  const [trackingKey, setTrackingKey] = useState(null);
  const [trackErrors, setTrackErrors] = useState({});
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState('');
  const [searched, setSearched] = useState(false);
  const [expanded, setExpanded] = useState(new Set());
  const [termName, setTermName] = useState('');

  const [selectedDays, setSelectedDays] = useState(() => splitParam(searchParams.get('days')));
  const [selectedTypes, setSelectedTypes] = useState(() => splitParam(searchParams.get('types')));
  const [openOnly, setOpenOnly] = useState(searchParams.get('open') === '1');

  useEffect(() => {
    tracksAPI
      .getAll()
      .then((res) => setTrackedKeys(new Set(res.data.map((t) => `${t.course.term_code}:${t.course.crn}`))))
      .catch((err) => console.error('Failed to load tracked courses:', err));
    termAPI
      .getCurrent()
      .then((res) => setTermName(res.data?.name || ''))
      .catch(() => {});
  }, []);

  useEffect(() => {
    const params = new URLSearchParams();
    if (query.trim()) params.set('q', query.trim());
    if (selectedDays.size) params.set('days', [...selectedDays].join(','));
    if (selectedTypes.size) params.set('types', [...selectedTypes].join(','));
    if (openOnly) params.set('open', '1');
    if (params.toString() !== searchParams.toString()) setSearchParams(params, { replace: true });
  }, [query, selectedDays, selectedTypes, openOnly, setSearchParams, searchParams]);

  const performSearch = async (q) => {
    if (!q.trim()) return;
    try {
      setLoading(true);
      setError('');
      setSearched(true);
      const response = await coursesAPI.search(q);
      setCourses(response.data);
      setLastQuery(q.trim());
      const groups = groupByCourse(response.data);
      // One course: open it. Several: let the student choose.
      setExpanded(new Set(groups.length === 1 ? [groups[0].key] : []));
      rybbit.event('course_search', {
        query_type: getQueryType(q),
        result_count: response.data.length,
        day_filter_count: selectedDays.size,
        type_filter_count: selectedTypes.size,
      });
    } catch (err) {
      setError('Search failed. Check your connection and try again.');
      console.error(err);
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (initialQuery) performSearch(initialQuery);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  const handleSearch = (e) => {
    e.preventDefault();
    performSearch(query);
  };

  const runExample = (q) => {
    setQuery(q);
    performSearch(q);
  };

  const handleTrack = async (course) => {
    const key = `${course.term_code}:${course.crn}`;
    setTrackingKey(key);
    setTrackErrors((prev) => ({ ...prev, [key]: undefined }));
    try {
      await tracksAPI.create({
        crn: course.crn,
        term_code: course.term_code,
        notify_on_open: true,
        notify_on_close: false,
      });
      setTrackedKeys((prev) => new Set([...prev, key]));
      rybbit.event('course_tracking_started', {
        course_code: course.course_code,
        term_code: course.term_code,
        schedule_type: course.schedule_type || 'unknown',
      });
    } catch (err) {
      setTrackErrors((prev) => ({ ...prev, [key]: err.response?.data?.detail || 'Could not track this section. Try again.' }));
      console.error(err);
    } finally {
      setTrackingKey(null);
    }
  };

  const availableTypes = useMemo(
    () => [...new Set(courses.map((c) => c.schedule_type).filter(Boolean))].sort(),
    [courses],
  );

  const filteredCourses = useMemo(
    () =>
      courses.filter((c) => {
        if (selectedDays.size && !(c.days && [...c.days].some((d) => selectedDays.has(d)))) return false;
        if (selectedTypes.size && !selectedTypes.has(c.schedule_type)) return false;
        if (openOnly && !hasOpenSeats(seatState(c))) return false;
        return true;
      }),
    [courses, selectedDays, selectedTypes, openOnly],
  );

  const groups = useMemo(() => groupByCourse(filteredCourses), [filteredCourses]);
  const truncated = courses.length >= RESULT_CAP;
  const lastCode = courses.length ? courses[courses.length - 1].course_code : null;
  const filterCount = selectedDays.size + selectedTypes.size + (openOnly ? 1 : 0);

  const toggleIn = (set, setter, value) => {
    const next = new Set(set);
    if (next.has(value)) next.delete(value);
    else next.add(value);
    setter(next);
  };

  const clearFilters = () => {
    setSelectedDays(new Set());
    setSelectedTypes(new Set());
    setOpenOnly(false);
  };

  const toggleGroup = (key) => toggleIn(expanded, setExpanded, key);

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 sm:py-10">
      <div className="mb-5 flex items-baseline justify-between gap-4">
        <h1 className="font-cond text-3xl font-semibold sm:text-4xl">Search courses</h1>
        {termName && <span className="text-sm text-faint">{termName} sections</span>}
      </div>

      <form onSubmit={handleSearch} className="mb-4 flex gap-2 sm:gap-3" role="search">
        <label className="relative flex-1">
          <span className="sr-only">Subject, course, CRN, or title</span>
          <Icon name="search" className="pointer-events-none absolute left-3.5 top-1/2 h-5 w-5 -translate-y-1/2 text-faint" />
          <input
            type="search"
            value={query}
            onChange={(e) => setQuery(e.target.value)}
            placeholder="CS 25200, MA, a CRN, or a title"
            className="input-field h-12 pl-11 text-[17px]"
            autoFocus={!initialQuery}
          />
        </label>
        <button type="submit" disabled={loading || !query.trim()} className="btn-primary h-12 px-6 text-base">
          {loading ? 'Searching' : 'Search'}
        </button>
      </form>

      {searched && !loading && courses.length > 0 && (
        <div className="mb-5 flex flex-wrap items-center gap-2">
          <button type="button" className="chip" aria-pressed={openOnly} onClick={() => setOpenOnly(!openOnly)}>
            Has open seats
          </button>
          <span className="mx-1 hidden h-5 w-px bg-line sm:block" aria-hidden="true" />
          {ALL_DAYS.slice(0, 5).map((d) => (
            <button
              key={d.letter}
              type="button"
              className="chip"
              aria-pressed={selectedDays.has(d.letter)}
              onClick={() => toggleIn(selectedDays, setSelectedDays, d.letter)}
            >
              {d.short}
            </button>
          ))}
          {availableTypes.length > 1 && <span className="mx-1 hidden h-5 w-px bg-line sm:block" aria-hidden="true" />}
          {availableTypes.length > 1 &&
            availableTypes.map((t) => (
              <button
                key={t}
                type="button"
                className="chip"
                aria-pressed={selectedTypes.has(t)}
                onClick={() => toggleIn(selectedTypes, setSelectedTypes, t)}
              >
                {t}
              </button>
            ))}
          {filterCount > 0 && (
            <button type="button" onClick={clearFilters} className="ml-1 text-sm font-medium text-ink-2 underline hover:text-ink">
              Clear filters
            </button>
          )}
        </div>
      )}

      {error && (
        <div className="mb-5 rounded-lg border border-danger/40 bg-danger-tint px-4 py-3 text-sm text-danger" role="alert">
          {error}
        </div>
      )}

      {loading && (
        <div className="panel overflow-hidden" aria-label="Loading results">
          {[0, 1, 2, 3].map((i) => (
            <div key={i} className="flex items-center gap-5 border-b border-line px-5 py-4 last:border-b-0">
              <div className="h-5 w-20 animate-pulse rounded bg-surface-2" />
              <div className="h-4 flex-1 animate-pulse rounded bg-surface-2" />
              <div className="hidden h-2.5 w-40 animate-pulse rounded bg-surface-2 md:block" />
            </div>
          ))}
        </div>
      )}

      {!loading && searched && courses.length > 0 && (
        <>
          <p className="mb-2 text-sm text-faint">
            {groups.length} {groups.length === 1 ? 'course' : 'courses'} · {filteredCourses.length}{' '}
            {filteredCourses.length === 1 ? 'section' : 'sections'}
            {filteredCourses.length !== courses.length && ` (of ${courses.length})`}
          </p>
          {truncated && (
            <div className="mb-3 flex items-start gap-2 rounded-lg border border-line bg-surface px-4 py-3 text-sm text-ink-2">
              <Icon name="alert" className="mt-0.5 h-4 w-4 shrink-0 text-limited" />
              {groupByCourse(courses).length === 1 ? (
                <span>
                  {lastCode} has more than {RESULT_CAP} sections and search shows the first {RESULT_CAP}. To find a
                  specific section, search its 5-digit CRN.
                </span>
              ) : (
                <span>
                  Showing the first {RESULT_CAP} sections for &ldquo;{lastQuery}&rdquo;. Search one course, like{' '}
                  <button type="button" className="font-medium text-ink underline" onClick={() => runExample(lastCode)}>
                    {lastCode}
                  </button>
                  , to see all of its sections.
                </span>
              )}
            </div>
          )}
          {groups.length > 0 ? (
            <div className="panel overflow-hidden">
              {groups.map((g) => (
                <CourseGroup
                  key={g.key}
                  group={g}
                  expanded={expanded.has(g.key)}
                  onToggle={() => toggleGroup(g.key)}
                  truncated={truncated && g.code === lastCode && groupByCourse(courses).length > 1}
                  trackedKeys={trackedKeys}
                  trackingKey={trackingKey}
                  trackErrors={trackErrors}
                  onTrack={handleTrack}
                />
              ))}
            </div>
          ) : (
            <div className="panel px-6 py-10 text-center">
              <p className="text-ink-2">No sections match these filters.</p>
              <button type="button" onClick={clearFilters} className="mt-2 font-medium text-ink underline">
                Clear filters
              </button>
            </div>
          )}
        </>
      )}

      {!loading && searched && !error && courses.length === 0 && (
        <div className="panel px-6 py-10 text-center">
          <p className="font-medium">No sections found for &ldquo;{lastQuery}&rdquo;.</p>
          <p className="mt-1 text-sm text-faint">Try a subject (CS), a course (CS 18000), a 5-digit CRN, or words from the title.</p>
        </div>
      )}

      {!loading && !searched && (
        <div className="panel px-5 py-6 sm:px-6">
          <p className="mb-4 text-ink-2">Search by subject, course number, CRN, or title. Some places to start:</p>
          <div className="flex flex-wrap gap-3">
            {EXAMPLES.map((ex) => (
              <button key={ex.q} type="button" onClick={() => runExample(ex.q)} className="btn-secondary">
                <span className="font-cond text-base font-semibold">{ex.q}</span>
                <span className="font-normal text-faint">{ex.note}</span>
              </button>
            ))}
          </div>
          <p className="mt-5 text-sm text-faint">
            Seat counts appear once a section is tracked by anyone. Open a course to see when its sections meet and how
            each instructor has graded it.
          </p>
        </div>
      )}
    </div>
  );
};

export default Search;
