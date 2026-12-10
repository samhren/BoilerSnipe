import { forwardRef, useState } from 'react';
import { Link } from 'react-router-dom';
import SeatBlock from './SeatBlock';
import DayStrip from './DayStrip';
import Icon from './Icon';
import { seatState, SEAT_TEXT } from '../lib/seats';
import { formatTimeRange } from '../lib/schedule';
import { displayListingName } from '../lib/grades';

const formatDate = (value) => {
  if (!value) return null;
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' });
};

const Toggle = ({ label, checked, onChange }) => (
  <label className="flex cursor-pointer items-center justify-between gap-3 py-1.5 text-sm text-ink-2 hover:text-ink">
    {label}
    <span className="relative inline-flex">
      <input type="checkbox" checked={checked} onChange={(e) => onChange(e.target.checked)} className="peer sr-only" />
      <span className="h-5 w-9 rounded-full bg-line-strong transition-colors duration-150 peer-checked:bg-rush peer-focus-visible:ring-2 peer-focus-visible:ring-rush peer-focus-visible:ring-offset-2 peer-focus-visible:ring-offset-surface" />
      <span className="absolute left-0.5 top-0.5 h-4 w-4 rounded-full bg-white shadow-[0_1px_2px_rgb(0_0_0/0.3)] transition-transform duration-150 ease-out peer-checked:translate-x-4" />
    </span>
  </label>
);

const TrackCard = forwardRef(({ track, highlighted, onDelete, onUpdate }, ref) => {
  const { course } = track;
  const state = seatState(course);
  const isCancelled = state.kind === 'cancelled';
  const live = ['open', 'limited', 'full'].includes(state.kind);
  const delistedOn = formatDate(course.delisted_at);
  const [confirming, setConfirming] = useState(false);

  return (
    <article
      ref={ref}
      className={`scroll-mt-24 overflow-hidden rounded-xl border bg-surface transition-shadow duration-300 ${
        isCancelled ? 'border-danger/50' : 'border-line'
      } ${highlighted ? 'ring-2 ring-rush ring-offset-2 ring-offset-ground' : ''}`}
    >
      <header className="flex items-end justify-between gap-3 px-4 pb-3 pt-4 sm:px-5">
        <div>
          <div className={`flex items-center gap-1.5 font-cond text-label font-semibold uppercase ${SEAT_TEXT[state.kind]}`}>
            {isCancelled && <Icon name="ban" className="h-3.5 w-3.5" />}
            {isCancelled ? 'Section cancelled' : state.kind === 'updating' ? 'Checking seats' : state.label}
          </div>
          {live ? (
            <div className="font-cond text-5xl font-bold leading-none">
              {state.remaining}
              <span className="text-lg font-medium text-faint"> / {course.seats_capacity} seats</span>
            </div>
          ) : (
            <div className="mt-1 text-sm text-faint">
              {isCancelled ? 'No longer offered' : 'First seat count arrives within a minute'}
            </div>
          )}
        </div>
        <span className="font-cond text-label font-semibold uppercase text-faint">CRN {course.crn}</span>
      </header>

      {live && (
        <div className="px-4 pb-4 sm:px-5">
          <SeatBlock state={state} capacity={course.seats_capacity} />
        </div>
      )}

      <div className="border-t border-line px-4 py-4 sm:px-5">
        <h3 className="font-cond text-2xl font-semibold leading-tight">{course.course_code}</h3>
        <p className="text-ink-2">{course.title}</p>
        <p className="text-sm text-faint">
          {course.schedule_type || 'Section'}
          {course.section ? ` ${course.section}` : ''} · {displayListingName(course.instructor)}
        </p>

        <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-2 border-y border-line py-2.5">
          <DayStrip days={course.days} size="sm" />
          <span className="font-cond text-lg font-semibold">{formatTimeRange(course.time)}</span>
        </div>

        {isCancelled && (
          <div className="mt-3 rounded-lg border border-danger/40 bg-danger-tint p-3 text-sm text-danger">
            <p>
              Purdue removed this section from the schedule{delistedOn ? ` on ${delistedOn}` : ''}. We have stopped
              checking it, so <strong className="font-semibold">you will not get any alerts for this CRN</strong>.
            </p>
            {course.seats_capacity > 0 && (
              <p className="mt-2 text-xs opacity-80">
                Last known before it was removed: {Math.max(0, course.seats_remaining)}/{course.seats_capacity} seats.
                These numbers are not live.
              </p>
            )}
          </div>
        )}

        {!isCancelled && (
          <div className="mt-2">
            <Toggle label="Email me when a seat opens" checked={track.notify_on_open} onChange={(v) => onUpdate(track.id, { notify_on_open: v })} />
            <Toggle label="Email me when it fills" checked={track.notify_on_close} onChange={(v) => onUpdate(track.id, { notify_on_close: v })} />
          </div>
        )}

        <div className="mt-3 flex gap-2">
          {confirming ? (
            <>
              <span className="flex-1 self-center text-sm text-ink-2">Stop tracking?</span>
              <button type="button" onClick={() => setConfirming(false)} className="btn-quiet px-3 py-2">Keep</button>
              <button
                type="button"
                onClick={() => onDelete(track.id)}
                className="btn px-3 py-2 bg-danger text-surface hover:bg-danger/90"
              >
                Remove
              </button>
            </>
          ) : (
            <>
              {isCancelled && (
                <Link to={`/search?q=${encodeURIComponent(course.course_code)}`} className="btn-primary flex-1 py-2">
                  Find another section
                </Link>
              )}
              <button
                type="button"
                onClick={() => setConfirming(true)}
                className={`btn-quiet py-2 hover:text-danger ${isCancelled ? 'flex-1' : 'w-full'}`}
              >
                Remove
              </button>
            </>
          )}
        </div>
      </div>
    </article>
  );
});

TrackCard.displayName = 'TrackCard';

export default TrackCard;
