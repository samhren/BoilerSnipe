import { LETTER_BARS, PASS_BARS, formatShare } from '../lib/grades';

const STEP_LABELS = ['+', '', '−'];

/**
 * Grade distribution on one fixed scale (0 to CEILING) used by every chart on
 * the site, so any two charts compare by eye across courses and instructors.
 * A bar past the ceiling is drawn full height with a break mark at its top.
 * Each letter column holds its plus / plain / minus bars side by side, with
 * the letter's total sitting just above its tallest bar. `compare` draws a
 * tick at the course-wide value on each bar.
 */
const CEILING = 0.6;
const LABEL_SPACE = 18;

const pct = (v) => Math.min(100, Math.max(((v || 0) / CEILING) * 100, 1));

const GradeChart = ({ summary, compare, height = 128 }) => {
  if (!summary) return null;
  const bars = summary.isPassFail ? PASS_BARS : LETTER_BARS;
  const stepsFor = (s, b) => (!s.isPassFail && s.steps?.[b] ? s.steps[b] : null);
  const describe = bars
    .map((b) => {
      const steps = stepsFor(summary, b);
      const parts = steps ? ` (${STEP_LABELS.map((l, i) => `${b}${l} ${formatShare(steps[i])}`).join(', ')})` : '';
      return `${b} ${formatShare(summary.buckets[b])}${parts}`;
    })
    .join('; ');

  return (
    <figure>
      <div
        className="flex items-end gap-2"
        style={{ height, paddingTop: LABEL_SPACE }}
        role="img"
        aria-label={`Grade distribution: ${describe}`}
      >
        {bars.map((b) => {
          const steps = stepsFor(summary, b);
          const values = steps || [summary.buckets[b] || 0];
          const refs = compare ? (steps ? compare.steps?.[b] : [compare.buckets[b]]) : null;
          const top = Math.max(...values.map(pct));
          return (
            <div key={b} className="relative flex h-full flex-1 items-end gap-[2px]">
              <span
                className="absolute inset-x-0 mb-1 text-center text-xs font-semibold text-ink"
                style={{ bottom: `${top}%` }}
              >
                {formatShare(summary.buckets[b] || 0)}
              </span>
              {values.map((v, i) => (
                <div key={i} className="relative flex h-full flex-1 items-end">
                  <div
                    className={`relative w-full rounded-t-[2px] ${b === 'W' || b === 'U' ? 'bg-line-strong' : 'bg-gold'} ${steps && i !== 1 ? 'opacity-70' : ''}`}
                    style={{ height: `${pct(v)}%` }}
                    title={`${b}${steps ? STEP_LABELS[i] : ''} ${formatShare(v || 0)}`}
                  >
                    {(v || 0) > CEILING && (
                      <span className="absolute inset-x-0 top-1.5 h-[3px] -skew-y-12 bg-surface" aria-hidden="true" />
                    )}
                  </div>
                  {refs?.[i] != null && (
                    <span className="absolute inset-x-0 h-0.5 bg-ink" style={{ bottom: `${pct(refs[i])}%` }} aria-hidden="true" />
                  )}
                </div>
              ))}
            </div>
          );
        })}
      </div>
      <div className="mt-1 flex gap-2 border-t border-line-strong pt-1" aria-hidden="true">
        {bars.map((b) =>
          stepsFor(summary, b) ? (
            <div key={b} className="flex flex-1 gap-[2px] font-cond text-[11px] font-semibold leading-4 text-ink-2">
              {STEP_LABELS.map((l, i) => (
                <span key={i} className="flex-1 text-center">{b}{l}</span>
              ))}
            </div>
          ) : (
            <span key={b} className="flex-1 text-center font-cond text-[11px] font-semibold leading-4 text-ink-2">{b}</span>
          ),
        )}
      </div>
    </figure>
  );
};

export default GradeChart;
