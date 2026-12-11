import { describe, expect, it } from 'vitest';

import { isSaveShortcut, matchCommentToggle, matchEditorShortcut } from '@/utils/editorShortcuts';

function key(over: Partial<{ key: string; ctrlKey: boolean; metaKey: boolean; shiftKey: boolean; altKey: boolean }> = {}) {
  return { key: '', ctrlKey: false, metaKey: false, shiftKey: false, altKey: false, ...over };
}

describe('matchEditorShortcut', () => {
  it('matches Ctrl+F as find', () => {
    expect(matchEditorShortcut(key({ key: 'f', ctrlKey: true }))).toBe('find');
  });

  it('matches Cmd+F as find (Mac)', () => {
    expect(matchEditorShortcut(key({ key: 'F', metaKey: true }))).toBe('find');
  });

  it('matches Ctrl+H as replace', () => {
    expect(matchEditorShortcut(key({ key: 'h', ctrlKey: true }))).toBe('replace');
  });

  it('matches Cmd+H as replace (Mac)', () => {
    expect(matchEditorShortcut(key({ key: 'H', metaKey: true }))).toBe('replace');
  });

  it('ignores bare letters — no modifier means plain typing', () => {
    expect(matchEditorShortcut(key({ key: 'f' }))).toBeNull();
    expect(matchEditorShortcut(key({ key: 'h' }))).toBeNull();
  });

  it('ignores Ctrl+Shift+F and Ctrl+Shift+H — those stay unbound', () => {
    expect(matchEditorShortcut(key({ key: 'f', ctrlKey: true, shiftKey: true }))).toBeNull();
    expect(matchEditorShortcut(key({ key: 'h', ctrlKey: true, shiftKey: true }))).toBeNull();
  });

  it('ignores Alt combos — Alt belongs to the OS/browser', () => {
    expect(matchEditorShortcut(key({ key: 'f', ctrlKey: true, altKey: true }))).toBeNull();
  });

  it('ignores other Ctrl letters', () => {
    expect(matchEditorShortcut(key({ key: 's', ctrlKey: true }))).toBeNull();
    expect(matchEditorShortcut(key({ key: ' ', ctrlKey: true }))).toBeNull();
  });

  it('ignores Ctrl+/ — comment toggling must never ride the find/replace union', () => {
    // The window chord effect (TextEditor.tsx:1677-1689) opens the Search
    // panel on ANY matchEditorShortcut hit, so 'comment' stays out of this
    // union entirely; matchCommentToggle is a separate matcher.
    expect(matchEditorShortcut(key({ key: '/', ctrlKey: true }))).toBeNull();
    expect(matchEditorShortcut(key({ key: '/', metaKey: true }))).toBeNull();
  });
});

describe('matchCommentToggle', () => {
  it('matches Ctrl+/ and Cmd+/ (Mac)', () => {
    expect(matchCommentToggle(key({ key: '/', ctrlKey: true }))).toBe(true);
    expect(matchCommentToggle(key({ key: '/', metaKey: true }))).toBe(true);
  });

  it('accepts Shift when Ctrl/Cmd is present — layouts where "/" is shift-produced report the same char', () => {
    // NOT "US Ctrl+Shift+/": that keystroke produces key:'?' on US layouts
    // (pinned false below). This case stands for layouts where the browser
    // reports '/' WITH shift while Ctrl is held.
    expect(matchCommentToggle(key({ key: '/', ctrlKey: true, shiftKey: true }))).toBe(true);
    expect(matchCommentToggle(key({ key: '/', metaKey: true, shiftKey: true }))).toBe(true);
  });

  it('rejects Alt (AltGr guard), bare "/", other chords, and the US "?" variant', () => {
    expect(matchCommentToggle(key({ key: '/', ctrlKey: true, altKey: true }))).toBe(false);
    expect(matchCommentToggle(key({ key: '/' }))).toBe(false); // bare slash = typing
    expect(matchCommentToggle(key({ key: '/', shiftKey: true }))).toBe(false); // no Ctrl/Cmd
    expect(matchCommentToggle(key({ key: 'f', ctrlKey: true }))).toBe(false);
    expect(matchCommentToggle(key({ key: '?', ctrlKey: true, shiftKey: true }))).toBe(false); // US Ctrl+Shift+/
  });
});

describe('isSaveShortcut', () => {
  it('matches Ctrl+S and Cmd+S', () => {
    expect(isSaveShortcut(key({ key: 's', ctrlKey: true }))).toBe(true);
    expect(isSaveShortcut(key({ key: 'S', metaKey: true }))).toBe(true);
  });

  it('ignores bare s — plain typing', () => {
    expect(isSaveShortcut(key({ key: 's' }))).toBe(false);
  });

  it('ignores modifier variants — only the plain chord is bound', () => {
    expect(isSaveShortcut(key({ key: 's', ctrlKey: true, shiftKey: true }))).toBe(false);
    expect(isSaveShortcut(key({ key: 's', ctrlKey: true, altKey: true }))).toBe(false);
  });
});
