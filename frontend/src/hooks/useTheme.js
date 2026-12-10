import { useCallback, useEffect, useState } from 'react';

const STORAGE_KEY = 'theme';
const PREFERENCES = ['system', 'light', 'dark'];

const systemQuery = () => window.matchMedia('(prefers-color-scheme: dark)');

const readPreference = () => {
  try {
    const saved = localStorage.getItem(STORAGE_KEY);
    return PREFERENCES.includes(saved) ? saved : 'system';
  } catch {
    return 'system';
  }
};

const apply = (preference) => {
  const dark = preference === 'dark' || (preference === 'system' && systemQuery().matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
};

/**
 * Theme preference: 'system' follows the OS, 'light' and 'dark' are pinned.
 * index.html applies the same rule before first paint; this keeps it in step
 * afterwards and follows OS changes while the preference is 'system'.
 */
export const useTheme = () => {
  const [preference, setPreferenceState] = useState(readPreference);

  useEffect(() => {
    apply(preference);
    if (preference !== 'system') return undefined;
    const query = systemQuery();
    const onChange = () => apply('system');
    query.addEventListener('change', onChange);
    return () => query.removeEventListener('change', onChange);
  }, [preference]);

  const setPreference = useCallback((next) => {
    try {
      if (next === 'system') localStorage.removeItem(STORAGE_KEY);
      else localStorage.setItem(STORAGE_KEY, next);
    } catch {
      // Storage can be unavailable (private mode); the choice still applies for this visit.
    }
    setPreferenceState(next);
  }, []);

  return { preference, setPreference };
};
