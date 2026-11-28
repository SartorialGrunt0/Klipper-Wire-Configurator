/**
 * Theme selection plumbing — the structural half of color theming.
 *
 * The palettes live in `index.css`: `:root` IS the default theme
 * ("current"), which is why no CSS block keyed by the id exists — the
 * attribute is set unconditionally and simply matches nothing until a
 * second theme ships. Adding a theme = one `[data-theme='<id>']` token
 * block in index.css + the id added to THEME_IDS here. Nothing in the
 * components changes: they reference token names only.
 *
 * Storage follows the uiStore house convention (`kwc.ui.*` keys,
 * safeStorage, read-once-at-boot); the theme must not depend on the
 * native layer because it describes the *person's* display, not the
 * printer host's.
 */

export const THEME_IDS = ['current'] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = 'kwc.ui.theme';
export const DEFAULT_THEME: ThemeId = 'current';

function safeStorage(): Storage | null {
  try {
    return typeof window !== 'undefined' ? window.localStorage : null;
  } catch {
    return null;
  }
}

/** Stored id if still known, else the default. An unknown stored value
 *  (theme removed in a later build) degrades to the default, never to a
 *  missing palette. */
export function readTheme(storage: Storage | null = safeStorage()): ThemeId {
  let raw: string | null = null;
  try {
    raw = storage?.getItem(THEME_STORAGE_KEY) ?? null;
  } catch {
    raw = null;
  }
  return (THEME_IDS as readonly string[]).includes(raw ?? '')
    ? (raw as ThemeId)
    : DEFAULT_THEME;
}

/** Resolve the stored theme onto <html data-theme>. Called once at module
 *  boot (before first paint) so there is no un-themed flash — same timing
 *  as readShowChatDock's read-at-mount pattern. */
export function applyTheme(
  id: ThemeId = readTheme(),
  doc: Document | null = typeof document !== 'undefined' ? document : null,
): void {
  if (doc) doc.documentElement.dataset.theme = id;
}

/** Read a CSS custom property's computed value (for the few call sites
 *  that cannot carry var(): SVG presentation attributes and ReactFlow's
 *  Background `color` prop resolve var() nowhere). */
export function cssVar(name: string, fallback = ''): string {
  if (typeof document === 'undefined') return fallback;
  try {
    const value = getComputedStyle(document.documentElement)
      .getPropertyValue(`--${name}`)
      .trim();
    return value || fallback;
  } catch {
    return fallback;
  }
}
