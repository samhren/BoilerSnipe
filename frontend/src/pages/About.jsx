import { Link } from 'react-router-dom';

const About = () => {
  return (
    <div>
      <div className="mx-auto max-w-3xl px-4 py-10 sm:px-6 sm:py-14">
        <h1 className="mb-2 font-cond text-4xl font-semibold">About &amp; Transparency</h1>
        <p className="mb-8 text-lg text-ink-2">
          How BoilerSnipe works, exactly what it accesses, and how to reach us.
        </p>

        <div className="doc space-y-9 border-t border-line pt-8">
          <p className="text-sm text-faint">Last updated: December 2026</p>

          <section>
            <h2>What BoilerSnipe is</h2>
            <p>
              BoilerSnipe is a free tool built by a Purdue student. It watches Purdue course
              sections that a student has asked it to watch, and sends that student an email when
              a section goes from full to having an open seat.
            </p>
            <p className="mt-2">
              It is free to use, it is not a business, and we have no plans to charge for it or to
              sell anything.
            </p>
          </section>

          <section>
            <h2>What data we access</h2>
            <p className="mb-2">
              We read Purdue's public "Browse Classes" class search at{' '}
              <code className="break-all">apps.mypurdue.purdue.edu/StudentRegistrationSsb</code>,
              which is served to anyone on the internet without logging in.
            </p>
            <p className="mb-2">From its search results we keep only:</p>
            <ul>
              <li>The course listing (CRN, course code, title, instructor, meeting time, section)</li>
              <li>Seat counts (capacity, seats taken, seats available, and the cross-list pool's seats available)</li>
            </ul>
            <p className="mt-2">
              We do not read, store, or transmit any personal information about any student from
              Purdue's systems, because none is present in the results we read.
            </p>
          </section>

          <section>
            <h2>How often we request pages</h2>
            <ul>
              <li>
                Seat checks run continuously, and only for course sections that at least one
                signed-in user is actively tracking. Instead of looking each section up on its own,
                we search the subjects that contain tracked sections, up to 500 sections per
                request, and start a new round at most once a minute. That takes a few dozen
                requests per round where one-by-one lookups took over a thousand.
              </li>
              <li>
                All requests share one adaptive limit: at most 0.9 requests per second, usually
                0.5, slowing down immediately if Purdue's servers push back.
              </li>
              <li>
                A course listing for the current term is collected when the term changes, and
                optionally on a weekly schedule, to keep search results current.
              </li>
            </ul>
            <p className="mt-2">
              If Purdue would prefer a lower rate, different hours, or a different approach
              entirely, we will change it. See below.
            </p>
          </section>

          <section>
            <h2>How to identify our traffic</h2>
            <p className="mb-2">
              Our requests identify themselves rather than imitating a web browser. They are sent
              with this user agent:
            </p>
            <pre><code>BoilerSnipe/1.0 (+https://boilersnipe.com/about; contact@boilersnipe.com)</code></pre>
          </section>

          <section>
            <h2>What we never do</h2>
            <ul>
              <li>We never ask for, store, or use a student's Purdue credentials or Career Account.</li>
              <li>We never log in to myPurdue or any authenticated Purdue system.</li>
              <li>
                We never register, drop, or hold a seat for anyone. BoilerSnipe only sends a
                notification. Registering is something the student does themselves, through Purdue's
                own system.
              </li>
              <li>We never access data that is not already public.</li>
              <li>We never sell user data or share it with advertisers.</li>
            </ul>
          </section>

          <section>
            <h2>Relationship to Purdue University</h2>
            <p>
              BoilerSnipe is not affiliated with, endorsed by, sponsored by, or connected to Purdue
              University in any way. "Purdue," "Boilermaker," and related names and logos are
              trademarks of their respective owners. We use the name "Purdue" only to describe
              which university's course data the tool covers.
            </p>
          </section>

          <section className="rounded-xl border border-line-strong bg-surface p-5 sm:p-6">
            <h2>For Purdue faculty, staff, and IT</h2>
            <p className="mb-2">
              If you work for Purdue and have any concern about this tool, please contact us at{' '}
              <a href="mailto:contact@boilersnipe.com">
                contact@boilersnipe.com
              </a>
              . We will respond quickly.
            </p>
            <p className="mb-2">
              <strong>
                If Purdue asks us to reduce our request rate, change how the tool works, or shut it
                down entirely, we will comply immediately and without argument.
              </strong>{' '}
              We would rather be asked than blocked.
            </p>
            <p>
              If Purdue has an official course data feed or API we should be using instead of
              reading public pages, we would much prefer to use it. Please tell us and we will
              migrate.
            </p>
          </section>

          <section>
            <h2>Open source</h2>
            <p>
              BoilerSnipe is open source under the MIT license. Anyone can read exactly what it
              does at{' '}
              <a
                href="https://github.com/samhren/BoilerSnipe"
                target="_blank"
                rel="noopener noreferrer"
               
              >
                github.com/samhren/BoilerSnipe
              </a>
              .
            </p>
          </section>

          <section>
            <h2>Contact</h2>
            <p>
              General questions:{' '}
              <a href="mailto:contact@boilersnipe.com">
                contact@boilersnipe.com
              </a>
              <br />
              Privacy:{' '}
              <a href="mailto:privacy@boilersnipe.com">
                privacy@boilersnipe.com
              </a>
            </p>
            <p className="mt-2">
              See also our{' '}
              <Link to="/privacy">
                Privacy Policy
              </Link>{' '}
              and{' '}
              <Link to="/terms">
                Terms of Service
              </Link>
              .
            </p>
          </section>
        </div>
      </div>
    </div>
  );
};

export default About;
