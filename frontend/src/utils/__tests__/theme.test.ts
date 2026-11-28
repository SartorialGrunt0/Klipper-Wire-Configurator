import { describe, expect, it } from 'vitest';
import {
  applyTheme,
  cssVar,
  readTheme,
  setTheme,
  DEFAULT_THEME,
  THEME_IDS,
  THEME_STORAGE_KEY,
} from '../theme';

function memoryStorage(initial: Record<string, string> = {}): Storage {
  const map = new Map<string, string>(Object.entries(initial));
  return {
    getItem: (k: string) => map.get(k) ?? null,
    setItem: (k: string, v: string) => { map.set(k, v); },
    removeItem: (k: string) => { map.delete(k); },
    clear: () => map.clear(),
    key: (i: number) => Array.from(map.keys())[i] ?? null,
    get length() { return map.size; },
  } as Storage;
}

function fakeDoc(): { documentElement: { dataset: Record<string, string> } } {
  return { documentElement: { dataset: {} } };
}

describe('theme plumbing', () => {
  it('defaults to the only shipping theme', () => {
    expect(readTheme(memoryStorage())).toBe(DEFAULT_THEME);
    expect(THEME_IDS).toContain(DEFAULT_THEME);
    expect(THEME_IDS).toContain('light');
  });

  it('reads a stored known theme', () => {
    expect(readTheme(memoryStorage({ [THEME_STORAGE_KEY]: 'current' }))).toBe('current');
  });

  it('an unknown stored id degrades to the default, never to none', () => {
    // A theme removed in a later build must not leave the app un-themed.
    expect(readTheme(memoryStorage({ [THEME_STORAGE_KEY]: 'retired-theme' }))).toBe(DEFAULT_THEME);
    expect(readTheme(memoryStorage({ [THEME_STORAGE_KEY]: 'light' }))).toBe('light');
  });

  it('a throwing storage degrades to the default', () => {
    const hostile = { getItem: () => { throw new Error('blocked'); } } as unknown as Storage;
    expect(readTheme(hostile)).toBe(DEFAULT_THEME);
  });

  it('applyTheme writes the data-theme attribute (set even for the default)', () => {
    const doc = fakeDoc() as unknown as Document;
    applyTheme('current', doc);
    // Always set: a [data-theme] block added later must apply without a
    // code change telling us the default theme "wasn't set".
    expect((doc as unknown as ReturnType<typeof fakeDoc>).documentElement.dataset.theme).toBe('current');
  });

  it('setTheme persists the choice for the next boot', () => {
    const storage = memoryStorage();
    // Node environment: applyTheme is a no-op without a document; the
    // persistence half is what the boot path reads back.
    setTheme('light', storage);
    expect(storage.getItem(THEME_STORAGE_KEY)).toBe('light');
    expect(readTheme(storage)).toBe('light');
  });

  it('cssVar falls back when the document cannot answer', () => {
    // Node environment: getComputedStyle absent -> fallback, no throw.
    expect(cssVar('color-bg-primary', '#0f172a')).toBe('#0f172a');
  });
});
