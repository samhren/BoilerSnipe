import { SEAT_FILL } from '../lib/seats';

/**
 * A section's seats drawn as seats: lit cells are open, dark cells are taken.
 * Large sections are scaled down to `cells`, but an open seat always lights at
 * least one cell so "1 left" never draws as full.
 */
const SeatBlock = ({ state, capacity, cells = 40, columns = 20, className = '' }) => {
  const live = ['open', 'limited', 'full'].includes(state.kind);
  const lit = live && capacity > 0 && state.remaining > 0
    ? Math.max(1, Math.round((state.remaining / capacity) * cells))
    : 0;
  const label = live ? `${state.remaining} of ${capacity} seats open` : state.label;

  return (
    <div
      role="img"
      aria-label={label}
      className={`grid gap-[3px] ${className}`}
      style={{ gridTemplateColumns: `repeat(${Math.min(cells, columns)}, minmax(0, 1fr))` }}
    >
      {Array.from({ length: cells }, (_, i) => (
        <span
          key={i}
          className={`aspect-square rounded-[2px] ${
            i < lit ? SEAT_FILL[state.kind] : live ? 'bg-seat' : 'border border-dashed border-line-strong'
          }`}
        />
      ))}
    </div>
  );
};

export default SeatBlock;
