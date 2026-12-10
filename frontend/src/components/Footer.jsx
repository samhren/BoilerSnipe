import { Link } from 'react-router-dom';

const Footer = () => (
  <footer className="mt-auto border-t border-line">
    <div className="mx-auto flex max-w-6xl flex-col gap-4 px-4 py-8 text-sm text-faint sm:flex-row sm:items-center sm:justify-between sm:px-6">
      <p>&copy; {new Date().getFullYear()} BoilerSnipe. Not affiliated with Purdue University.</p>
      <div className="flex flex-wrap gap-x-6 gap-y-2">
        <Link to="/about" className="transition-colors hover:text-ink">About &amp; Transparency</Link>
        <Link to="/privacy" className="transition-colors hover:text-ink">Privacy Policy</Link>
        <Link to="/terms" className="transition-colors hover:text-ink">Terms of Service</Link>
      </div>
    </div>
  </footer>
);

export default Footer;
