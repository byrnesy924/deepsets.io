import { useCallback, useEffect, useState } from 'react';
import type { ThemeName } from '../graph/style';

const STORAGE_KEY = 'br-theme';

/** The viewer's explicit choice, if any. Storage can be blocked (private mode): then null. */
export function storedTheme(): ThemeName | null {
  try {
    const value = window.localStorage.getItem(STORAGE_KEY);
    return value === 'light' || value === 'dark' ? value : null;
  } catch {
    return null;
  }
}

function storeTheme(theme: ThemeName): void {
  try {
    window.localStorage.setItem(STORAGE_KEY, theme);
  } catch {
    // Not persisted; the toggle still works for this visit.
  }
}

/** The stored choice, else dark: light is opt-in via the toggle, whatever the system prefers. */
export function initialTheme(): ThemeName {
  return storedTheme() ?? 'dark';
}

/** index.css switches the DOM tokens on this attribute. */
export function applyThemeToDocument(theme: ThemeName): void {
  document.documentElement.dataset.theme = theme;
}

/**
 * The current theme and a toggle. Dark until the viewer picks light; the pick is remembered on
 * this device.
 */
export function useTheme(): [ThemeName, () => void] {
  const [theme, setTheme] = useState<ThemeName>(initialTheme);

  useEffect(() => applyThemeToDocument(theme), [theme]);

  const toggle = useCallback(() => {
    const next = theme === 'dark' ? 'light' : 'dark';
    storeTheme(next);
    setTheme(next);
  }, [theme]);

  return [theme, toggle];
}
