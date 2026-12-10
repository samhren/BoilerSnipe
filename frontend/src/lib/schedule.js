// Purdue meeting days use single letters: M T W R F S U.
export const WEEKDAYS = [
  { letter: 'M', short: 'Mon', long: 'Monday' },
  { letter: 'T', short: 'Tue', long: 'Tuesday' },
  { letter: 'W', short: 'Wed', long: 'Wednesday' },
  { letter: 'R', short: 'Thu', long: 'Thursday' },
  { letter: 'F', short: 'Fri', long: 'Friday' },
];

export const ALL_DAYS = [
  ...WEEKDAYS,
  { letter: 'S', short: 'Sat', long: 'Saturday' },
  { letter: 'U', short: 'Sun', long: 'Sunday' },
];

const parseClock = (value) => {
  const match = /^(\d{1,2}):(\d{2})\s*(am|pm)$/i.exec(value.trim());
  if (!match) return null;
  let hours = Number(match[1]) % 12;
  if (match[3].toLowerCase() === 'pm') hours += 12;
  return hours * 60 + Number(match[2]);
};

/** "10:30 am - 11:20 am" -> { start: 630, end: 680 } in minutes, or null for TBA / online. */
export const parseTimeRange = (time) => {
  if (!time) return null;
  const parts = time.split(' - ');
  if (parts.length !== 2) return null;
  const start = parseClock(parts[0]);
  const end = parseClock(parts[1]);
  if (start == null || end == null || end <= start) return null;
  return { start, end };
};

/** Minutes after midnight -> "10:30" (12-hour clock, no suffix). */
export const formatClock = (minutes) => {
  const h = Math.floor(minutes / 60) % 12 || 12;
  const m = minutes % 60;
  return `${h}:${String(m).padStart(2, '0')}`;
};

const suffix = (minutes) => (minutes >= 720 ? 'pm' : 'am');

/** "10:30 am - 11:20 am" -> "10:30 - 11:20 am", or the original text when it is not a time. */
export const formatTimeRange = (time) => {
  const range = parseTimeRange(time);
  if (!range) return time && time !== 'TBA' ? time : 'Time TBA';
  const sameHalf = suffix(range.start) === suffix(range.end);
  return sameHalf
    ? `${formatClock(range.start)} - ${formatClock(range.end)} ${suffix(range.end)}`
    : `${formatClock(range.start)} ${suffix(range.start)} - ${formatClock(range.end)} ${suffix(range.end)}`;
};

export const meetingDays = (days) =>
  !days || days === 'TBA' ? [] : ALL_DAYS.filter((d) => days.includes(d.letter)).map((d) => d.letter);

export const formatDays = (days) => {
  const letters = meetingDays(days);
  if (letters.length === 0) return 'Days TBA';
  return ALL_DAYS.filter((d) => letters.includes(d.letter)).map((d) => d.short).join(' ');
};
