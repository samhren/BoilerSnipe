import { useEffect, useRef, useState } from 'react';
import { Link } from 'react-router-dom';
import { tracksAPI } from '../services/api';
import rybbit from '../services/rybbit';
import TrackCard from '../components/TrackCard';
import WeeklySchedule from '../components/WeeklySchedule';
import Icon from '../components/Icon';
import { seatState } from '../lib/seats';

// Cancelled first (they need action), then by how close you are to a seat.
const ORDER = { cancelled: 0, open: 1, limited: 2, full: 3, updating: 4, unchecked: 5 };

const Dashboard = () => {
  const [tracks, setTracks] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [highlighted, setHighlighted] = useState(null);
  const trackRefs = useRef({});

  useEffect(() => {
    tracksAPI
      .getAll()
      .then((res) => setTracks(res.data))
      .catch((err) => {
        setError('Could not load your tracked sections. Refresh to try again.');
        console.error(err);
      })
      .finally(() => setLoading(false));
  }, []);

  const handleDelete = async (trackId) => {
    const track = tracks.find((t) => t.id === trackId);
    try {
      await tracksAPI.delete(trackId);
      setTracks((prev) => prev.filter((t) => t.id !== trackId));
      if (track) {
        rybbit.event('course_tracking_stopped', {
          course_code: track.course.course_code,
          term_code: track.course.term_code,
        });
      }
    } catch (err) {
      setError('Could not remove that section. Try again.');
      console.error(err);
    }
  };

  const handleUpdate = async (trackId, updateData) => {
    const track = tracks.find((t) => t.id === trackId);
    try {
      const response = await tracksAPI.update(trackId, updateData);
      setTracks((prev) => prev.map((t) => (t.id === trackId ? response.data : t)));
      const [preference, enabled] = Object.entries(updateData)[0] || [];
      if (track && preference) {
        rybbit.event('notification_preference_changed', {
          course_code: track.course.course_code,
          preference,
          enabled,
        });
      }
    } catch (err) {
      setError('Could not save that setting. Try again.');
      console.error(err);
    }
  };

  const handleEventClick = (trackId) => {
    trackRefs.current[trackId]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
    setHighlighted(trackId);
    setTimeout(() => setHighlighted((cur) => (cur === trackId ? null : cur)), 1600);
  };

  // A cancelled section has no live seat count, so it is never tallied as open or full.
  const states = tracks.map((t) => seatState(t.course).kind);
  const count = (kinds) => states.filter((k) => kinds.includes(k)).length;
  const openCount = count(['open', 'limited']);
  const fullCount = count(['full']);
  const cancelledCount = count(['cancelled']);
  const liveTracks = tracks.filter((t) => t.course.is_listed !== false);
  const sorted = [...tracks].sort((a, b) => ORDER[seatState(a.course).kind] - ORDER[seatState(b.course).kind]);

  return (
    <div className="mx-auto max-w-6xl px-4 py-6 sm:px-6 sm:py-10">
      <div className="mb-5 flex flex-wrap items-end justify-between gap-4">
        <div>
          <h1 className="font-cond text-3xl font-semibold sm:text-4xl">Your sections</h1>
          {!loading && tracks.length > 0 && (
            <p className="mt-1 text-ink-2">
              {tracks.length} tracked
              {openCount > 0 && <> · <b className="font-semibold text-open">{openCount} with open seats</b></>}
              {fullCount > 0 && <> · {fullCount} full</>}
              {cancelledCount > 0 && <> · <b className="font-semibold text-danger">{cancelledCount} cancelled</b></>}
            </p>
          )}
        </div>
        <Link to="/search" className="btn-primary">
          <Icon name="plus" className="h-4 w-4" />
          Add a section
        </Link>
      </div>

      {error && (
        <div className="mb-5 rounded-lg border border-danger/40 bg-danger-tint px-4 py-3 text-sm text-danger" role="alert">
          {error}
        </div>
      )}

      {/* Cancelled sections are not being watched at all, so say so once at the top. */}
      {!loading && cancelledCount > 0 && (
        <div className="mb-6 flex items-start gap-3 rounded-xl border border-danger/40 bg-danger-tint px-4 py-3 text-sm text-danger">
          <Icon name="alert" className="mt-0.5 h-5 w-5 shrink-0" />
          <p>
            <strong className="font-semibold">
              {cancelledCount === 1 ? '1 tracked section is no longer offered.' : `${cancelledCount} tracked sections are no longer offered.`}
            </strong>{' '}
            Purdue removed {cancelledCount === 1 ? 'it' : 'them'} from the schedule, so we have stopped checking{' '}
            {cancelledCount === 1 ? 'it' : 'them'} and no alerts will be sent. Remove {cancelledCount === 1 ? 'the track' : 'those tracks'} or
            find a replacement section below.
          </p>
        </div>
      )}

      {loading && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3" aria-label="Loading">
          {[0, 1, 2].map((i) => (
            <div key={i} className="h-72 animate-pulse rounded-xl border border-line bg-surface" />
          ))}
        </div>
      )}

      {!loading && liveTracks.length > 0 && <WeeklySchedule tracks={liveTracks} onEventClick={handleEventClick} />}

      {!loading && !error && tracks.length === 0 && (
        <div className="panel px-6 py-10 sm:px-10">
          <h2 className="font-cond text-2xl font-semibold">Nothing tracked yet</h2>
          <p className="mt-2 max-w-prose text-ink-2">
            Find a full section in search and press Track. It shows up here with its live seat count, and we email you
            the moment a seat opens.
          </p>
          <Link to="/search" className="btn-primary mt-5">
            <Icon name="search" className="h-4 w-4" />
            Search courses
          </Link>
        </div>
      )}

      {!loading && tracks.length > 0 && (
        <div className="grid items-start gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {sorted.map((track) => (
            <TrackCard
              key={track.id}
              ref={(el) => { trackRefs.current[track.id] = el; }}
              track={track}
              highlighted={highlighted === track.id}
              onDelete={handleDelete}
              onUpdate={handleUpdate}
            />
          ))}
        </div>
      )}
    </div>
  );
};

export default Dashboard;
