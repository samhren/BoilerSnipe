import { useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { useAuth } from '../hooks/useAuth';
import { termAPI } from '../services/api';
import SeatBlock from '../components/SeatBlock';
import DayStrip from '../components/DayStrip';
import Icon from '../components/Icon';

// Illustrative only; labeled "Example" on the page.
const EXAMPLE_SEATS = { kind: 'limited', label: '3 left', remaining: 3 };
const EXAMPLE_GRADES = [
  ['A', 0.34], ['B', 0.31], ['C', 0.19], ['D', 0.06], ['F', 0.04], ['W', 0.06],
];

const ExampleTicket = () => (
  <div className="w-full max-w-sm rounded-xl border border-line bg-surface text-ink shadow-[0_18px_50px_rgb(0_0_0/0.12)] dark:shadow-[0_24px_60px_rgb(0_0_0/0.45)]">
    <div className="flex items-end justify-between px-5 pb-3 pt-4">
      <div>
        <div className="font-cond text-label font-semibold uppercase text-limited">3 seats left</div>
        <div className="font-cond text-5xl font-bold leading-none">
          3<span className="text-lg font-medium text-faint"> / 120 seats</span>
        </div>
      </div>
      <span className="rounded border border-line-strong px-1.5 py-0.5 font-cond text-label font-semibold uppercase text-faint">
        Example
      </span>
    </div>
    <div className="px-5 pb-4">
      <SeatBlock state={EXAMPLE_SEATS} capacity={120} />
    </div>
    <div className="border-t border-line px-5 py-4">
      <div className="font-cond text-2xl font-semibold">CS 25200</div>
      <div className="text-sm text-ink-2">Lecture · Systems Programming</div>
      <div className="mt-3 flex items-center gap-4 border-y border-line py-2.5">
        <DayStrip days="MWF" size="sm" />
        <span className="font-cond text-lg font-semibold">10:30 - 11:20 am</span>
      </div>
      <div className="mt-4 flex items-end gap-1.5" style={{ height: 80 }} aria-hidden="true">
        {EXAMPLE_GRADES.map(([g, v]) => (
          <div key={g} className="flex h-full flex-1 flex-col justify-end">
            <div className={`rounded-t-[2px] ${g === 'W' ? 'bg-line-strong' : 'bg-gold'}`} style={{ height: `${(v / 0.6) * 100}%` }} />
          </div>
        ))}
      </div>
      <div className="mt-1 flex gap-1.5 border-t border-line-strong pt-1 font-cond text-xs font-semibold text-ink-2">
        {EXAMPLE_GRADES.map(([g]) => <span key={g} className="flex-1 text-center">{g}</span>)}
      </div>
      <div className="mt-2 text-xs text-faint">Grade history for this instructor · avg GPA 2.94</div>
    </div>
  </div>
);

const STEPS = [
  { title: 'Search', body: 'Look up a subject, a course number, or a CRN. Courses open to show when every section meets and how each instructor has graded it.' },
  { title: 'Track', body: 'Press Track on the sections you want. We check them around the clock against Purdue’s public class search.' },
  { title: 'Get the email', body: 'The moment a full section has an open seat, you get an email. Then register for it in myPurdue yourself.' },
];

const Home = () => {
  const { user } = useAuth();
  const [termName, setTermName] = useState('');

  useEffect(() => {
    let cancelled = false;
    termAPI
      .getCurrent()
      .then((response) => { if (!cancelled) setTermName(response.data?.name || ''); })
      .catch((err) => console.error('Failed to load current term:', err));
    return () => { cancelled = true; };
  }, []);

  return (
    <div>
      <section className="border-b border-line">
        <div className="mx-auto grid max-w-6xl items-center gap-12 px-4 py-14 sm:px-6 sm:py-20 lg:grid-cols-[1.2fr_1fr]">
          <div>
            <h1 className="max-w-xl font-cond text-5xl font-bold leading-[0.95] tracking-[-0.01em] sm:text-7xl">
              Know the moment a seat opens.
            </h1>
            <p className="mt-5 max-w-lg text-lg text-ink-2">
              Get notified instantly when seats open up in your Purdue courses, with every instructor&rsquo;s grade
              history right beside the section.
            </p>
            <div className="mt-8 flex flex-col gap-3 sm:flex-row">
              {user ? (
                <>
                  <Link to="/search" className="btn-primary px-6 py-3 text-base">
                    <Icon name="search" className="h-4 w-4" /> Search courses
                  </Link>
                  <Link to="/dashboard" className="btn-secondary px-6 py-3 text-base">
                    Your sections
                  </Link>
                </>
              ) : (
                <>
                  <Link to="/register" className="btn-primary px-6 py-3 text-base">
                    Get started, it&rsquo;s free
                  </Link>
                  <Link to="/login" className="btn-secondary px-6 py-3 text-base">
                    Log in
                  </Link>
                </>
              )}
            </div>
            {termName && <p className="mt-5 text-sm text-faint">Search and tracking cover {termName} sections.</p>}
          </div>
          <div className="flex justify-center lg:justify-end">
            <ExampleTicket />
          </div>
        </div>
      </section>

      <section className="mx-auto max-w-6xl px-4 py-14 sm:px-6 sm:py-20">
        <h2 className="mb-8 font-cond text-3xl font-semibold">How it works</h2>
        <ol className="grid gap-8 sm:grid-cols-3">
          {STEPS.map((step, i) => (
            <li key={step.title} className="border-t-2 border-ink pt-4">
              <h3 className="font-cond text-2xl font-semibold">
                <span className="mr-2 text-faint">{i + 1}</span>
                {step.title}
              </h3>
              <p className="mt-2 text-ink-2">{step.body}</p>
            </li>
          ))}
        </ol>

        <div className="mt-14 flex flex-col gap-4 rounded-xl border border-line bg-surface p-6 sm:flex-row sm:items-center sm:justify-between">
          <p className="max-w-2xl text-ink-2">
            <strong className="font-semibold text-ink">Free, built by a Purdue student, and open source.</strong> We read only
            Purdue&rsquo;s public class search, and we publish exactly what we read and how often.
          </p>
          <Link to="/about" className="btn-secondary shrink-0">
            How BoilerSnipe works <Icon name="arrowRight" className="h-4 w-4" />
          </Link>
        </div>
      </section>
    </div>
  );
};

export default Home;
