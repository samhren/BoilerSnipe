import Icon from './Icon';
import CourseDetail from './CourseDetail';
import { seatState } from '../lib/seats';

const MIX = {
  open: 'bg-open-fill',
  limited: 'bg-limited-fill',
  full: 'bg-seat',
};

const countStates = (sections) => {
  const counts = { open: 0, limited: 0, full: 0, unknown: 0 };
  sections.forEach((s) => {
    const { kind } = seatState(s);
    if (kind in MIX) counts[kind] += 1;
    else counts.unknown += 1;
  });
  return counts;
};

/** One section per cell for small courses; proportional bands for big ones. */
const MixBar = ({ sections }) => {
  const kinds = sections.map((s) => seatState(s).kind);
  const rank = { open: 0, limited: 1, full: 2 };
  kinds.sort((a, b) => (rank[a] ?? 3) - (rank[b] ?? 3));
  if (kinds.length <= 40) {
    return (
      <div className="flex h-2.5 gap-[2px]" aria-hidden="true">
        {kinds.map((k, i) => (
          <span key={i} className={`flex-1 rounded-[1px] ${MIX[k] || 'bg-line'}`} />
        ))}
      </div>
    );
  }
  const c = countStates(sections);
  return (
    <div className="flex h-2.5 gap-[2px]" aria-hidden="true">
      {['open', 'limited', 'full', 'unknown'].map((k) =>
        c[k] ? (
          <span key={k} className={`rounded-[1px] ${MIX[k] || 'bg-line'}`} style={{ flex: c[k] }} />
        ) : null,
      )}
    </div>
  );
};

const Summary = ({ sections }) => {
  const c = countStates(sections);
  const known = c.open + c.limited + c.full;
  if (known === 0) return <span className="text-faint">Seats not checked yet</span>;
  const parts = [];
  if (c.open + c.limited) parts.push(<b key="o" className="font-semibold text-open">{c.open + c.limited} open</b>);
  if (c.full) parts.push(<span key="f">{c.full} full</span>);
  if (c.unknown) parts.push(<span key="u" className="text-faint">{c.unknown} not checked</span>);
  return (
    <span className="text-ink-2">
      {parts.reduce((acc, p, i) => (i ? [...acc, ' · ', p] : [p]), [])}
    </span>
  );
};

const CourseGroup = ({ group, expanded, onToggle, truncated, ...detailProps }) => {
  const types = [...new Set(group.sections.map((s) => s.schedule_type).filter(Boolean))];
  const panelId = `course-${group.key.replace(/[^a-z0-9]/gi, '-')}`;

  return (
    <section className="border-b border-line last:border-b-0">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        aria-controls={panelId}
        className={`grid w-full grid-cols-[1fr_auto] items-center gap-x-5 gap-y-2 px-4 py-3.5 text-left transition-colors duration-150 sm:px-5 md:grid-cols-[6.5rem_minmax(0,1fr)_13rem_11rem_1.25rem] ${
          expanded ? 'bg-surface-2/60' : 'hover:bg-surface-2/50'
        }`}
      >
        <span className="font-cond text-xl font-bold leading-none">{group.code}</span>
        <span className="col-span-2 row-start-2 min-w-0 md:col-span-1 md:row-start-auto">
          <span className="block truncate font-medium">{group.title}</span>
          <span className="block text-sm text-faint">
            {types.join(' · ')} · {group.sections.length}
            {truncated ? '+' : ''} {group.sections.length === 1 ? 'section' : 'sections'}
          </span>
        </span>
        <span className="col-span-2 row-start-3 text-sm md:col-span-1 md:row-start-auto">
          <Summary sections={group.sections} />
        </span>
        <span className="col-span-2 row-start-4 md:col-span-1 md:row-start-auto">
          <MixBar sections={group.sections} />
        </span>
        <Icon
          name="chevronDown"
          className={`col-start-2 row-start-1 h-5 w-5 justify-self-end text-faint transition-transform duration-200 ease-out md:col-start-auto md:row-start-auto ${expanded ? 'rotate-180' : ''}`}
        />
      </button>
      {expanded && (
        <div id={panelId}>
          <CourseDetail group={group} truncated={truncated} {...detailProps} />
        </div>
      )}
    </section>
  );
};

export default CourseGroup;
