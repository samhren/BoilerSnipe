// Grade records are per-section shares (0 to 1) of each grade. Purdue publishes
// no enrollment counts with them, so every average here weights each section
// equally. The UI says so wherever an average appears.

const LETTER_POINTS = {
  grade_a_plus: 4.0,
  grade_a: 4.0,
  grade_a_minus: 3.7,
  grade_b_plus: 3.3,
  grade_b: 3.0,
  grade_b_minus: 2.7,
  grade_c_plus: 2.3,
  grade_c: 2.0,
  grade_c_minus: 1.7,
  grade_d_plus: 1.3,
  grade_d: 1.0,
  grade_d_minus: 0.7,
  grade_e: 0.0,
  grade_f: 0.0,
};

const FIELDS = [...Object.keys(LETTER_POINTS), 'grade_w', 'grade_s', 'grade_u'];

const BUCKETS = {
  A: ['grade_a_plus', 'grade_a', 'grade_a_minus'],
  B: ['grade_b_plus', 'grade_b', 'grade_b_minus'],
  C: ['grade_c_plus', 'grade_c', 'grade_c_minus'],
  D: ['grade_d_plus', 'grade_d', 'grade_d_minus'],
  F: ['grade_f', 'grade_e'],
  W: ['grade_w'],
  S: ['grade_s'],
  U: ['grade_u'],
};

export const LETTER_BARS = ['A', 'B', 'C', 'D', 'F', 'W'];
export const PASS_BARS = ['S', 'U', 'W'];

const average = (records) => {
  const totals = Object.fromEntries(FIELDS.map((f) => [f, 0]));
  records.forEach((r) => FIELDS.forEach((f) => { totals[f] += r[f] || 0; }));
  return Object.fromEntries(FIELDS.map((f) => [f, records.length ? totals[f] / records.length : 0]));
};

/** Summarise any set of section records into one distribution. */
export const summarize = (records) => {
  if (!records || records.length === 0) return null;
  const avg = average(records);
  const share = (keys) => keys.reduce((sum, k) => sum + avg[k], 0);
  const buckets = Object.fromEntries(Object.entries(BUCKETS).map(([k, keys]) => [k, share(keys)]));

  let points = 0;
  let lettered = 0;
  Object.entries(LETTER_POINTS).forEach(([k, p]) => {
    points += avg[k] * p;
    lettered += avg[k];
  });

  const passFail = buckets.S + buckets.U;
  const isPassFail = passFail > lettered;
  const periods = [...new Set(records.map((r) => r.academic_period).filter(Boolean))].sort();

  // Plus / plain / minus shares inside each letter, for the detailed chart.
  const steps = {
    A: [avg.grade_a_plus, avg.grade_a, avg.grade_a_minus],
    B: [avg.grade_b_plus, avg.grade_b, avg.grade_b_minus],
    C: [avg.grade_c_plus, avg.grade_c, avg.grade_c_minus],
    D: [avg.grade_d_plus, avg.grade_d, avg.grade_d_minus],
  };

  return {
    sections: records.length,
    steps,
    terms: periods.length,
    buckets,
    gpa: !isPassFail && lettered > 0 ? points / lettered : null,
    isPassFail,
    firstTerm: describePeriod(records, periods[0]),
    lastTerm: describePeriod(records, periods[periods.length - 1]),
  };
};

const describePeriod = (records, period) =>
  period ? records.find((r) => r.academic_period === period)?.academic_period_desc || period : null;

const tokens = (name) =>
  name
    .toLowerCase()
    .replace(/[^a-z\s-]/g, ' ')
    .split(/\s+/)
    .filter(Boolean);

/** Grade records name instructors "Last, First Middle". */
const splitRecordName = (name) => {
  const [last = '', rest = ''] = name.split(',');
  const lastTokens = tokens(last);
  return { first: tokens(rest)[0] || '', last: lastTokens[lastTokens.length - 1] || '' };
};

/** Purdue's class search names them "First Middle Last", several joined by commas. */
const splitListingName = (name) => {
  const t = tokens(name);
  return { first: t[0] || '', last: t[t.length - 1] || '' };
};

export const listingInstructors = (instructor) =>
  !instructor || instructor === 'TBA'
    ? []
    : instructor.split(',').map((n) => n.replace(/\s+/g, ' ').trim()).filter(Boolean);

/** Does a listing name ("Jeff  Turkstra") refer to a grade-record name ("Turkstra, Jeffrey A")? */
export const sameInstructor = (listingName, recordName) => {
  if (!listingName || !recordName) return false;
  const a = splitListingName(listingName);
  const b = splitRecordName(recordName);
  if (!a.last || a.last !== b.last) return false;
  if (!a.first || !b.first) return true;
  return a.first === b.first || a.first.startsWith(b.first) || b.first.startsWith(a.first);
};

/** "Turkstra, Jeffrey A" -> "Jeffrey Turkstra" */
export const displayRecordName = (name) => {
  const [last, rest] = name.split(',').map((s) => s?.trim());
  if (!rest) return name;
  return `${rest.split(/\s+/)[0]} ${last}`;
};

/** "Konstantinos   Ameranis" -> "Konstantinos Ameranis"; keeps only the first instructor. */
export const displayListingName = (instructor) => listingInstructors(instructor)[0] || 'Staff';

/** Group records by instructor, summarised, newest term history first. */
export const byInstructor = (records) => {
  const groups = new Map();
  records.forEach((r) => {
    if (!r.instructor) return;
    if (!groups.has(r.instructor)) groups.set(r.instructor, []);
    groups.get(r.instructor).push(r);
  });
  return [...groups.entries()].map(([name, recs]) => {
    const periods = [...new Set(recs.map((r) => r.academic_period))].sort().reverse();
    return {
      name,
      display: displayRecordName(name),
      summary: summarize(recs),
      history: periods.map((p) => {
        const termRecs = recs.filter((r) => r.academic_period === p);
        return { period: p, label: termRecs[0].academic_period_desc || p, summary: summarize(termRecs) };
      }),
    };
  });
};

export const formatGpa = (gpa) => (gpa == null ? null : gpa.toFixed(2));
export const formatShare = (value) => `${Math.round(value * 100)}%`;
