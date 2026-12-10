import { WEEKDAYS, formatClock } from '../lib/schedule';

const BLOCK = {
  open: 'bg-open-fill text-white border-transparent',
  limited: 'bg-limited-fill text-night border-transparent',
  full: 'bg-seat text-ink-2 border-line-strong',
  unchecked: 'bg-surface text-ink-2 border-line-strong',
  updating: 'bg-surface text-ink-2 border-line-strong',
  cancelled: 'bg-danger-tint text-danger border-danger/40',
};

// Overlapping meetings on one day share the column in lanes.
const layoutDay = (events) => {
  const sorted = [...events].sort((a, b) => a.start - b.start || b.end - a.end);
  const placed = [];
  let cluster = [];
  let clusterEnd = -1;
  const flush = () => {
    const lanes = [];
    cluster.forEach((ev) => {
      let lane = lanes.findIndex((end) => end <= ev.start);
      if (lane === -1) lane = lanes.length;
      lanes[lane] = ev.end;
      placed.push({ ...ev, lane });
    });
    const count = lanes.length;
    placed.slice(placed.length - cluster.length).forEach((p) => { p.lanes = count; });
    cluster = [];
  };
  sorted.forEach((ev) => {
    if (ev.start >= clusterEnd && cluster.length) flush();
    cluster.push(ev);
    clusterEnd = Math.max(clusterEnd, ev.end);
  });
  if (cluster.length) flush();
  return placed;
};

/**
 * A Monday to Friday grid of meetings.
 * events: [{ key, id, day (0-4), start, end (minutes), label, sublabel, kind, title }]
 */
const WeekGrid = ({ events, activeId, onHover, onSelect, height = 220, compact = false, framed = true }) => {
  if (events.length === 0) return null;

  const first = Math.min(8 * 60, ...events.map((e) => Math.floor(e.start / 60) * 60));
  const last = Math.max(17 * 60, ...events.map((e) => Math.ceil(e.end / 60) * 60));
  const span = last - first;
  const header = 22;
  const body = height - header;
  const hours = [];
  for (let m = first; m < last; m += 60) hours.push(m);
  const labelEvery = span / 60 > 10 ? 2 : 1;

  return (
    <div className={`flex overflow-hidden ${framed ? 'rounded-lg border border-line bg-surface' : 'border-y border-line'}`} style={{ height }}>
      <div className="relative w-9 shrink-0 border-r border-line" aria-hidden="true">
        {hours.map((m, i) =>
          i % labelEvery === 0 && i > 0 ? (
            <span
              key={m}
              className="absolute right-1.5 -translate-y-1/2 text-[10px] text-faint"
              style={{ top: header + ((m - first) / span) * body }}
            >
              {formatClock(m).replace(':00', '')}
              {m >= 720 ? 'p' : 'a'}
            </span>
          ) : null,
        )}
      </div>
      <div className="grid flex-1 grid-cols-5">
        {WEEKDAYS.map((day, dayIndex) => (
          <div key={day.letter} className="relative border-r border-line last:border-r-0">
            <div
              className="flex items-center justify-center border-b border-line font-cond text-label font-semibold uppercase text-faint"
              style={{ height: header }}
            >
              <span className="sm:hidden">{day.letter}</span>
              <span className="hidden sm:inline">{day.short}</span>
            </div>
            {hours.map((m) => (
              <div
                key={m}
                className="absolute inset-x-0 border-t border-line/60"
                style={{ top: header + ((m - first) / span) * body }}
                aria-hidden="true"
              />
            ))}
            {layoutDay(events.filter((e) => e.day === dayIndex)).map((ev) => {
              const width = 100 / ev.lanes;
              const active = activeId != null && ev.id === activeId;
              const blockHeight = Math.max(14, ((ev.end - ev.start) / span) * body - 2);
              const dim = activeId != null && !active;
              return (
                <button
                  type="button"
                  key={ev.key}
                  title={ev.title}
                  onMouseEnter={() => onHover?.(ev.id)}
                  onMouseLeave={() => onHover?.(null)}
                  onFocus={() => onHover?.(ev.id)}
                  onBlur={() => onHover?.(null)}
                  onClick={() => onSelect?.(ev.id)}
                  className={`absolute overflow-hidden rounded-[4px] border px-1 py-px text-left font-cond font-semibold leading-[1.15] transition-[opacity,box-shadow] duration-150 ${
                    BLOCK[ev.kind] || BLOCK.unchecked
                  } ${active ? 'z-10 shadow-[0_2px_8px_rgb(0_0_0/0.25)] ring-2 ring-rush' : ''} ${dim ? 'opacity-40' : ''}`}
                  style={{
                    top: header + ((ev.start - first) / span) * body + 1,
                    height: blockHeight,
                    left: `calc(${ev.lane * width}% + 2px)`,
                    width: `calc(${width}% - 4px)`,
                  }}
                >
                  <span className={`block truncate ${compact || ev.lanes > 1 ? 'text-[10px]' : 'text-xs'}`}>
                    {/* Narrow two-lane blocks on phones show color only; the title names them. */}
                    {ev.lanes > 1 ? (
                      <span className="hidden sm:inline">{ev.shortLabel || ev.label}</span>
                    ) : ev.shortLabel ? (
                      <>
                        <span className="hidden sm:inline">{ev.label}</span>
                        <span className="sm:hidden">{ev.shortLabel}</span>
                      </>
                    ) : (
                      ev.label
                    )}
                  </span>
                  {ev.shortSublabel && blockHeight >= 24 && (
                    <span className={`block truncate text-[10px] font-medium opacity-80 ${ev.lanes > 1 ? 'hidden sm:block' : 'sm:hidden'}`}>
                      {ev.shortSublabel}
                    </span>
                  )}
                  {ev.sublabel && !compact && ev.lanes === 1 && blockHeight >= 30 && (
                    <span className="block truncate text-[10px] font-medium opacity-80">{ev.sublabel}</span>
                  )}
                </button>
              );
            })}
          </div>
        ))}
      </div>
    </div>
  );
};

export default WeekGrid;
