import { useTheme } from '../hooks/useTheme';
import Icon from './Icon';

const OPTIONS = [
  { value: 'system', icon: 'monitor', label: 'Match system' },
  { value: 'light', icon: 'sun', label: 'Light' },
  { value: 'dark', icon: 'moon', label: 'Dark' },
];

const ThemeToggle = ({ className = '' }) => {
  const { preference, setPreference } = useTheme();

  return (
    <div role="radiogroup" aria-label="Theme" className={`inline-flex rounded-lg border border-line-strong p-0.5 ${className}`}>
      {OPTIONS.map((o) => (
        <button
          key={o.value}
          type="button"
          role="radio"
          aria-checked={preference === o.value}
          aria-label={o.label}
          title={o.label}
          onClick={() => setPreference(o.value)}
          className={`grid h-7 w-7 place-items-center rounded-md transition-colors duration-150 ${
            preference === o.value ? 'bg-surface-2 text-ink shadow-[0_1px_2px_rgb(0_0_0/0.12)]' : 'text-faint hover:text-ink'
          }`}
        >
          <Icon name={o.icon} className="h-4 w-4" />
        </button>
      ))}
    </div>
  );
};

export default ThemeToggle;
