// The search API reports 999 for sections nobody tracks: their seats are not checked.
export const UNCHECKED = 999;

/**
 * One seat state for a section, shared by every view.
 * kind: open | limited | full | unchecked | updating | cancelled
 */
export const seatState = (course) => {
  if (course.is_listed === false) return { kind: 'cancelled', label: 'Cancelled' };
  if (course.seats_remaining === UNCHECKED || course.seats_capacity === UNCHECKED) {
    return { kind: 'unchecked', label: 'Not checked' };
  }
  if (course.seats_capacity === 0 && course.seats_remaining === 0) {
    return { kind: 'updating', label: 'Checking' };
  }
  const remaining = Math.max(0, course.seats_remaining);
  if (remaining > 5) return { kind: 'open', label: 'Open', remaining };
  if (remaining > 0) return { kind: 'limited', label: `${remaining} left`, remaining };
  return { kind: 'full', label: 'Full', remaining: 0 };
};

export const hasLiveSeats = (state) => ['open', 'limited', 'full'].includes(state.kind);
export const hasOpenSeats = (state) => state.kind === 'open' || state.kind === 'limited';

export const SEAT_TEXT = {
  open: 'text-open',
  limited: 'text-limited',
  full: 'text-full',
  unchecked: 'text-faint',
  updating: 'text-faint',
  cancelled: 'text-danger',
};

export const SEAT_FILL = {
  open: 'bg-open-fill',
  limited: 'bg-limited-fill',
  full: 'bg-seat',
  unchecked: 'bg-transparent',
  updating: 'bg-transparent',
  cancelled: 'bg-danger/40',
};
