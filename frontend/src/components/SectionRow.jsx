import { forwardRef } from 'react';
import DayStrip from './DayStrip';
import SeatBlock from './SeatBlock';
import Icon from './Icon';
import { seatState, SEAT_TEXT } from '../lib/seats';
import { formatTimeRange } from '../lib/schedule';
import { displayListingName, formatGpa } from '../lib/grades';

export const TrackButton = ({ isTracked, isTracking, onTrack, className = '' }) => {
  if (isTracked) {
    return (
      <span className={`btn cursor-default border border-line px-3 py-1.5 text-ink-2 ${className}`}>
        <Icon name="check" className="h-4 w-4 text-open" />
        Tracking
      </span>
    );
  }
  return (
    <button
      type="button"
      onClick={onTrack}
      disabled={isTracking}
      className={`btn-secondary px-3 py-1.5 ${className}`}
    >
      <Icon name="bell" className="h-4 w-4" />
      {isTracking ? 'Adding...' : 'Track'}
    </button>
  );
};

const SeatCount = ({ course, state }) => {
  if (state.kind === 'unchecked') {
    return <span className="text-sm text-faint" title="Nobody tracks this section yet, so its seats are not being checked.">Not checked</span>;
  }
  if (state.kind === 'updating') return <span className="text-sm text-faint">Checking</span>;
  return (
    <span className="inline-flex flex-col gap-1.5">
      <span className={`font-cond text-2xl font-bold leading-none ${SEAT_TEXT[state.kind]}`}>
        {state.remaining}
        <span className="text-sm font-medium text-faint"> / {course.seats_capacity}</span>
      </span>
      <SeatBlock state={state} capacity={course.seats_capacity} cells={20} columns={10} className="w-[5.5rem] gap-[2px]" />
    </span>
  );
};

/** One section in a course's table. Highlights with its week-grid blocks. */
const SectionRow = forwardRef(({ course, instructorGpa, active, onHover, isTracked, isTracking, onTrack, error }, ref) => {
  const state = seatState(course);
  const gpa = formatGpa(instructorGpa);

  return (
    <div
      ref={ref}
      onMouseEnter={() => onHover(course.crn)}
      onMouseLeave={() => onHover(null)}
      className={`grid grid-cols-[1fr_auto] items-center gap-x-4 gap-y-2 border-b border-line py-3 transition-colors duration-150 md:grid-cols-[7.5rem_4.5rem_8.5rem_10rem_minmax(0,1fr)_7.5rem] ${
        active ? 'bg-rush/10' : ''
      }`}
    >
      <div className="col-start-1 row-start-1 flex items-baseline gap-3 md:col-start-auto md:row-start-auto md:block">
        <SeatCount course={course} state={state} />
        <span className="font-cond text-sm font-semibold uppercase tracking-[0.06em] text-faint md:hidden">
          {course.section ? `Sec ${course.section} · ` : ''}CRN {course.crn}
        </span>
      </div>

      <div className="hidden text-sm font-medium md:block">{course.crn}</div>

      <div className="order-3 col-span-2 flex items-center gap-3 md:order-none md:col-span-1">
        <DayStrip days={course.days} size="sm" />
      </div>

      <div className="order-4 col-span-2 -mt-1 font-cond text-lg font-semibold md:order-none md:col-span-1 md:mt-0">
        {formatTimeRange(course.time)}
      </div>

      <div className="order-5 col-span-2 min-w-0 text-sm md:order-none md:col-span-1">
        <span className="text-ink">{displayListingName(course.instructor)}</span>
        {gpa && <span className="ml-2 text-faint">{gpa} GPA</span>}
        {course.section && <span className="ml-2 hidden text-faint md:inline">Sec {course.section}</span>}
      </div>

      <div className="col-start-2 row-start-1 flex flex-col items-end gap-1 md:col-start-auto md:row-start-auto">
        <TrackButton isTracked={isTracked} isTracking={isTracking} onTrack={onTrack} />
        {error && <span className="max-w-[12rem] text-right text-xs text-danger" role="alert">{error}</span>}
      </div>
    </div>
  );
});

SectionRow.displayName = 'SectionRow';

export default SectionRow;
