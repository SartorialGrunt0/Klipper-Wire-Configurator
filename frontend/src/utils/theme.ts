/**
 * Theme selection plumbing — the structural half of color theming.
 *
 * The palettes live in `index.css`: `:root` IS the default theme
 * ("current"), so it needs no attribute-keyed block; every other theme
 * (e.g. 'light') is one `[data-theme='<id>']` token block + an id in
 * THEME_IDS below. The attribute is set unconditionally at boot. Nothing
 * in the components changes between themes: they reference token names
 * only (roles, identity hues, surfaces — never raw palette values).
 *
 * Storage follows the uiStore house convention (`kwc.ui.*` keys,
 * safeStorage, read-once-at-boot); the theme must not depend on the
 * native layer because it describes the *person's* display, not the
 * printer host's.
 */

export const THEME_IDS = ['current', 'light'] as const;
export type ThemeId = (typeof THEME_IDS)[number];

export const THEME_STORAGE_KEY = 'kwc.ui.theme';
export const DEFAULT_THEME: ThemeId = 'current';

/** The label each theme shows in the settings menu (selection surface only). */
export const THEME_LABELS: Record<ThemeId, string> = {
  current: 'Dark',
  light: 'Light',
};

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
  for (const notify of [...themeListeners]) notify();
}

/** User-facing switch: persist, then apply. A storage failure still
 *  applies the theme for this session (the next boot just falls back to
 *  the default) — theming must never hard-fail. */
export function setTheme(id: ThemeId, storage: Storage | null = safeStorage()): void {
  try {
    storage?.setItem(THEME_STORAGE_KEY, id);
  } catch {
    // best-effort persistence
  }
  applyTheme(id);
}

/**
 * Theme-change pub/sub. applyTheme is the ONLY path that flips <html
 * data-theme>, so listeners live here rather than in a MutationObserver —
 * deterministic, node-testable, no DOM dependency. Consumers: render-time
 * cssVar readers that receive color as a PROP rather than a CSS var (the
 * ReactFlow Background dots kept stale colors across a theme switch,
 * PR #50 B8). Returns an unsubscribe function.
 */
const themeListeners = new Set<() => void>();

export function subscribeTheme(cb: () => void): () => void {
  themeListeners.add(cb);
  return () => {
    themeListeners.delete(cb);
  };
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
