import { WEEKDAYS, meetingDays, formatDays } from '../lib/schedule';

/** M T W R F with the meeting days lit. Weekend meetings are rare and listed in text. */
const DayStrip = ({ days, size = 'md' }) => {
  const on = meetingDays(days);
  const weekend = on.filter((d) => d === 'S' || d === 'U');
  const box = size === 'sm' ? 'h-5 w-5 text-[11px]' : 'h-6 w-6 text-xs';

  return (
    <span className="inline-flex items-center gap-[3px]" aria-label={formatDays(days)} role="img">
      {WEEKDAYS.map((d) => (
        <span
          key={d.letter}
          className={`grid place-items-center rounded font-cond font-semibold ${box} ${
            on.includes(d.letter) ? 'bg-ink text-ground' : 'bg-surface-2 text-faint'
          }`}
        >
          {d.letter}
        </span>
      ))}
      {weekend.length > 0 && (
        <span className="ml-1 font-cond text-xs font-semibold text-ink-2">+{weekend.join('')}</span>
      )}
    </span>
  );
};

export default DayStrip;
