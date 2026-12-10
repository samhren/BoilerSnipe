import { useState } from 'react';
import { Link, NavLink } from 'react-router-dom';
import { useAuth } from '../hooks/useAuth';
import ThemeToggle from './ThemeToggle';
import Icon from './Icon';

export const Wordmark = ({ className = 'text-[22px]' }) => (
  <span className={`font-cond font-bold leading-none tracking-[0.01em] ${className}`}>
    Boiler<span className="text-gold-ink">Snipe</span>
  </span>
);

const navClass = ({ isActive }) =>
  `rounded-md px-3 py-2 text-sm font-medium transition-colors duration-150 ${
    isActive ? 'text-ink' : 'text-faint hover:text-ink'
  }`;

const Navbar = () => {
  const { user, logout } = useAuth();
  const [menuOpen, setMenuOpen] = useState(false);
  const close = () => setMenuOpen(false);

  return (
    <nav className="sticky top-0 z-50 border-b border-line bg-ground text-ink">
      <div className="mx-auto max-w-6xl px-4 sm:px-6">
        <div className="flex h-14 items-center gap-6">
          <Link to="/" className="flex items-center gap-2" onClick={close}>
            <img src="/boilersnipe.svg" alt="" className="h-6 w-6" />
            <Wordmark />
          </Link>

          {user && (
            <div className="hidden items-center gap-1 sm:flex">
              <NavLink to="/dashboard" className={navClass}>Dashboard</NavLink>
              <NavLink to="/search" className={navClass}>Search</NavLink>
            </div>
          )}

          <div className="ml-auto hidden items-center gap-3 sm:flex">
            <ThemeToggle />
            {user ? (
              <>
                <span className="max-w-[16rem] truncate text-sm text-faint">{user.email}</span>
                <button onClick={logout} className="rounded-md px-2 py-2 text-sm text-faint transition-colors hover:text-ink">
                  Log out
                </button>
              </>
            ) : (
              <>
                <Link to="/login" className="rounded-md px-2 py-2 text-sm text-ink-2 transition-colors hover:text-ink">
                  Log in
                </Link>
                <Link to="/register" className="btn-primary py-2">
                  Sign up
                </Link>
              </>
            )}
          </div>

          <button
            onClick={() => setMenuOpen(!menuOpen)}
            className="ml-auto grid h-10 w-10 place-items-center rounded-md text-ink-2 hover:text-ink sm:hidden"
            aria-label={menuOpen ? 'Close menu' : 'Open menu'}
            aria-expanded={menuOpen}
          >
            <Icon name={menuOpen ? 'x' : 'menu'} className="h-5 w-5" />
          </button>
        </div>

        {menuOpen && (
          <div className="space-y-1 border-t border-line py-3 sm:hidden">
            {user ? (
              <>
                <NavLink to="/dashboard" onClick={close} className={(p) => `block ${navClass(p)}`}>Dashboard</NavLink>
                <NavLink to="/search" onClick={close} className={(p) => `block ${navClass(p)}`}>Search</NavLink>
                <div className="my-2 border-t border-line" />
                <div className="truncate px-3 py-2 text-sm text-faint">{user.email}</div>
                <button onClick={() => { logout(); close(); }} className="block w-full px-3 py-2 text-left text-sm text-ink-2">
                  Log out
                </button>
              </>
            ) : (
              <>
                <Link to="/login" onClick={close} className="block px-3 py-2 text-sm text-ink-2">Log in</Link>
                <Link to="/register" onClick={close} className="block px-3 py-2 text-sm font-semibold text-gold-ink">Sign up</Link>
              </>
            )}
            <div className="flex items-center justify-between px-3 pt-2">
              <span className="text-sm text-faint">Theme</span>
              <ThemeToggle />
            </div>
          </div>
        )}
      </div>
    </nav>
  );
};

export default Navbar;
