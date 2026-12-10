import { useState } from 'react';
import WeekGrid from './WeekGrid';
import Icon from './Icon';
import SeatLegend from './SeatLegend';
import { WEEKDAYS, formatClock, meetingDays, parseTimeRange } from '../lib/schedule';
import { seatState } from '../lib/seats';

const WeeklySchedule = ({ tracks, onEventClick }) => {
  const [open, setOpen] = useState(true);

  const events = [];
  const codeCounts = {};
  tracks.forEach((t) => { codeCounts[t.course.course_code] = (codeCounts[t.course.course_code] || 0) + 1; });
  tracks.forEach((track) => {
    const { course } = track;
    const range = parseTimeRange(course.time);
    if (!range) return;
    meetingDays(course.days).forEach((letter) => {
      const day = WEEKDAYS.findIndex((d) => d.letter === letter);
      if (day < 0) return;
      events.push({
        key: `${track.id}-${day}`,
        id: track.id,
        day,
        ...range,
        kind: seatState(course).kind,
        // The course always leads. When a course appears more than once, its
        // start time follows on the same line so the blocks can be told apart.
        label: codeCounts[course.course_code] > 1 ? `${course.course_code} · ${formatClock(range.start)}` : course.course_code,
        shortLabel: course.course_code.replace(' ', ''),
        // Phones and narrow side-by-side blocks put the time on a second line.
        shortSublabel: codeCounts[course.course_code] > 1 ? formatClock(range.start) : null,
        sublabel: `${formatClock(range.start)} ${course.schedule_type || ''}`.trim(),
        title: `${course.course_code} ${course.title}, ${course.schedule_type || 'section'} at ${formatClock(range.start)}`,
      });
    });
  });

  if (events.length === 0) return null;

  return (
    <section className="panel mb-6 p-4 sm:p-5">
      <button
        type="button"
        onClick={() => setOpen(!open)}
        aria-expanded={open}
        className="flex w-full items-center justify-between text-left"
      >
        <h2 className="font-cond text-xl font-semibold">Your week</h2>
        <span className="flex items-center gap-1 text-sm text-faint">
          {open ? 'Hide' : 'Show'}
          <Icon name="chevronDown" className={`h-4 w-4 transition-transform duration-200 ${open ? 'rotate-180' : ''}`} />
        </span>
      </button>
      {open && (
        <div className="mt-3">
          <WeekGrid events={events} onSelect={onEventClick} height={420} framed={false} />
          <SeatLegend className="mt-3" />
        </div>
      )}
    </section>
  );
};

export default WeeklySchedule;
