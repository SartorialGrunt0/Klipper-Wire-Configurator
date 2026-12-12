import { describe, expect, it } from 'vitest';

import { captureViewport, restoreOffset } from '@/utils/viewMemory';

describe('captureViewport', () => {
  it('maps a DOM caret to 1-based line and column without ghosts', () => {
    // Line starts at offsets 0, 5, 9, 13, 17 — caret at line 5 col 3 = offset 20.
    const value = 'aaaa\nbbb\nccc\nddd\neeeee';
    expect(captureViewport(value, 20, 123, [])).toEqual({ line: 5, col: 3, scrollTop: 123 });
  });

  it('converts display rows to live lines by the ghost anchor law, not identity', () => {
    // Ghost rows 4-5 showing: caret on display row 7 col 2 is live line 5.
    const value = 'l1\nl2\nG1\nG2\nl3\nl4\nl5rest';
    // Line starts: 0, 3, 6, 9, 12, 15, 18 — row 7 col 2 = offset 20.
    expect(captureViewport(value, 20, 0, [4, 5])).toEqual({ line: 5, col: 2, scrollTop: 0 });
  });

  it('puts a caret resting on a ghost row on the line it previews', () => {
    // Ghost rows [4, 5]: display row 4 starts at offset 9, col 1 = offset 10.
    // displayLineToLiveLine([4,5], 4) = 4 − (ghosts strictly above 4) = 4.
    const value = 'l1\nl2\nG1\nG2\nl3';
    expect(captureViewport(value, 10, 0, [4, 5]).line).toBe(4);
  });

  it('stores column 0 for a caret resting on a ghost row (review B3)', () => {
    // Offset 10 is col 1 inside the GHOST text 'G1' — a column belonging to
    // fiction. The restored caret must land at the anchor line's start, not
    // at a column measured through removed text.
    const value = 'l1\nl2\nG1\nG2\nl3';
    expect(captureViewport(value, 10, 0, [4, 5])).toEqual({ line: 4, col: 0, scrollTop: 0 });
  });

  it('reports line 1 col 0 for empty text', () => {
    expect(captureViewport('', 0, 0, [])).toEqual({ line: 1, col: 0, scrollTop: 0 });
  });

  it('does not go negative for a caret at offset 0 of text starting with a newline', () => {
    // String#lastIndexOf clamps a negative fromIndex to 0 — without the
    // caret === 0 branch, '\nfoo' would report lineStart 1 (col −1).
    expect(captureViewport('\nfoo', 0, 0, [])).toEqual({ line: 1, col: 0, scrollTop: 0 });
    // Caret at offset 1 (start of line 2): lineStart must be 1, col 0.
    expect(captureViewport('\nfoo', 1, 0, [])).toEqual({ line: 2, col: 0, scrollTop: 0 });
  });
});

describe('restoreOffset', () => {
  const lines = ['a', 'bb', 'ccc'];

  it('walks to the line start and adds the column', () => {
    // 'a\nbb\nccc': line 3 starts at offset 5; col 1 → 6. Line 1 col 1 → 1.
    expect(restoreOffset(lines, { line: 3, col: 1, scrollTop: 0 }, 3)).toBe(6);
    expect(restoreOffset(lines, { line: 1, col: 1, scrollTop: 0 }, 1)).toBe(1);
  });

  it('clamps a column beyond the line end', () => {
    expect(restoreOffset(['ab'], { line: 1, col: 99, scrollTop: 0 }, 1)).toBe(2);
  });

  it('returns null for a display line past EOF (the file shrank)', () => {
    expect(restoreOffset(lines, { line: 3, col: 0, scrollTop: 0 }, 4)).toBeNull();
    expect(restoreOffset(lines, { line: 2, col: 0, scrollTop: 0 }, 0)).toBeNull();
  });

  it('restores into an empty document', () => {
    expect(restoreOffset([''], { line: 1, col: 0, scrollTop: 0 }, 1)).toBe(0);
  });
});
