const ITEMS = {
  open: { swatch: 'bg-open-fill', label: 'Open' },
  limited: { swatch: 'bg-limited-fill', label: 'Nearly full' },
  full: { swatch: 'bg-seat border border-faint/70', label: 'Full' },
  unchecked: { swatch: 'bg-surface border border-faint/70', label: 'Not checked' },
};

/** Key for week-grid block colors. */
const SeatLegend = ({ kinds = ['open', 'limited', 'full'], className = '' }) => (
  <ul className={`flex flex-wrap gap-x-4 gap-y-1.5 text-xs text-ink-2 ${className}`} aria-label="Block colors">
    {kinds.map((k) => (
      <li key={k} className="flex items-center gap-1.5">
        <span className={`h-3 w-3 rounded-[3px] ${ITEMS[k].swatch}`} aria-hidden="true" />
        {ITEMS[k].label}
      </li>
    ))}
  </ul>
);

export default SeatLegend;
