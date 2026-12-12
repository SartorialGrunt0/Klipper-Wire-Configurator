import { describe, expect, it } from 'vitest';

import { matchPairKey, pairActionAt, pairKeyDecision, type PairAction } from '@/utils/editorPairs';

/** Simulate one keystroke: the pair action when there is one, else literal typing. */
function typeChar(value: string, caret: number, ch: string): { value: string; caret: number } {
  const action = pairActionAt(value, caret, caret, ch);
  if (!action) return { value: value.slice(0, caret) + ch + value.slice(caret), caret: caret + 1 };
  if (action.kind === 'insert') return { value: action.text, caret: action.caret };
  return { value, caret: action.caret }; // skip: type-over
}

const ev = (
  key: string,
  mods: Partial<{ ctrlKey: boolean; metaKey: boolean; altKey: boolean }> = {},
) => ({ key, ctrlKey: false, metaKey: false, altKey: false, ...mods });

describe('pairActionAt — insert', () => {
  it('inserts [] at line start with the caret between', () => {
    expect(pairActionAt('', 0, 0, '[')).toEqual({ kind: 'insert', text: '[]', caret: 1 });
  });

  it('inserts after whitespace — every pair, quotes included (B1)', () => {
    expect(pairActionAt('a ', 2, 2, '[')).toEqual({ kind: 'insert', text: 'a []', caret: 3 });
    expect(pairActionAt('a ', 2, 2, '{')).toEqual({ kind: 'insert', text: 'a {}', caret: 3 });
    expect(pairActionAt('a ', 2, 2, '(')).toEqual({ kind: 'insert', text: 'a ()', caret: 3 });
    // B1 regression: quotes are their own closers — a CLOSERS pre-check
    // stranded them on the type-over path and they NEVER inserted.
    expect(pairActionAt('a ', 2, 2, '"')).toEqual({ kind: 'insert', text: 'a ""', caret: 3 });
    expect(pairActionAt('a ', 2, 2, "'")).toEqual({ kind: 'insert', text: "a ''", caret: 3 });
  });

  it('inserts after an autoCloseBefore char (: = prose-free value start)', () => {
    expect(pairActionAt('key:', 4, 4, '[')).toEqual({ kind: 'insert', text: 'key:[]', caret: 5 });
  });
});

describe('pairActionAt — type-over (skip)', () => {
  it('skips a closer sitting on its own closer', () => {
    expect(pairActionAt(']', 0, 0, ']')).toEqual({ kind: 'skip', caret: 1 });
    expect(pairActionAt('}', 0, 0, '}')).toEqual({ kind: 'skip', caret: 1 });
    expect(pairActionAt(')', 0, 0, ')')).toEqual({ kind: 'skip', caret: 1 });
  });

  it('skips a quote sitting on itself (quotes are their own closers)', () => {
    expect(pairActionAt('"', 0, 0, '"')).toEqual({ kind: 'skip', caret: 1 });
    expect(pairActionAt("'", 0, 0, "'")).toEqual({ kind: 'skip', caret: 1 });
  });

  it('an opener whose next char is its closer skips — no [[] (opener-skip)', () => {
    expect(pairActionAt(']', 0, 0, '[')).toEqual({ kind: 'skip', caret: 1 });
    expect(pairActionAt('x]', 1, 1, '[')).toEqual({ kind: 'skip', caret: 2 });
    // Same law for quotes: a caret before an EXISTING apostrophe types over.
    expect(pairActionAt("don't", 3, 3, "'")).toEqual({ kind: 'skip', caret: 4 });
  });
});

describe('pairActionAt — literal (null)', () => {
  it('a closer with a different next char types literally', () => {
    expect(pairActionAt('x', 0, 0, ']')).toBeNull();
    expect(pairActionAt('abc', 3, 3, '}')).toBeNull();
  });

  it("an apostrophe in prose stays literal (don't)", () => {
    // Typing into 'dont' at the 'n|t' boundary: prev 'n' is not welcome,
    // so the pair gate keeps the apostrophe literal (no auto-close).
    expect(pairActionAt('dont', 3, 3, "'")).toBeNull();
  });

  it('a quote mid-word stays literal', () => {
    // Prev 'a' (word char), next 'x' (not a quote): the gate holds.
    expect(pairActionAt('axb', 1, 1, '"')).toBeNull();
    // Caret right after an EXISTING quote: prev '"' is not welcome either.
    expect(pairActionAt('a"b', 2, 2, '"')).toBeNull();
  });

  it('an opener after a word char stays literal', () => {
    expect(pairActionAt('ab', 2, 2, '[')).toBeNull();
    expect(pairActionAt('foo', 1, 1, '(')).toBeNull();
  });
});

describe('pairActionAt — selection', () => {
  it('types literally for every pair key when a selection is present (v1: no wrap)', () => {
    for (const key of ['[', ']', '{', '}', '(', ')', '"', "'"]) {
      expect(pairActionAt('[sel]', 1, 5, key)).toBeNull();
    }
  });
});

describe('pairActionAt / matchPairKey — key ownership', () => {
  it('non-pair keys are null', () => {
    expect(pairActionAt('a', 1, 1, 'a')).toBeNull();
    expect(pairActionAt('a', 1, 1, ';')).toBeNull();
    expect(pairActionAt('a', 1, 1, '#')).toBeNull();
    expect(pairActionAt('a', 1, 1, '=')).toBeNull();
  });

  it('matchPairKey owns the bare pair chars', () => {
    expect(matchPairKey(ev('['))).toBe(true);
    expect(matchPairKey(ev(']'))).toBe(true);
    expect(matchPairKey(ev('{'))).toBe(true);
    // '"' is Shift+' on US layouts — shift is deliberately NOT disqualifying.
    expect(matchPairKey(ev('"'))).toBe(true);
    expect(matchPairKey(ev("'"))).toBe(true);
    expect(matchPairKey(ev('a'))).toBe(false);
    expect(matchPairKey(ev(';'))).toBe(false);
  });

  it('matchPairKey disqualifies Ctrl/Cmd/Alt (Ctrl+[ stays a chord)', () => {
    expect(matchPairKey(ev('[', { ctrlKey: true }))).toBe(false);
    expect(matchPairKey(ev('[', { metaKey: true }))).toBe(false);
    expect(matchPairKey(ev('[', { altKey: true }))).toBe(false);
  });
});

describe('pairActionAt — bounds', () => {
  it('caret at end of text: opener after a space inserts, closer types literally', () => {
    expect(pairActionAt('ab ', 3, 3, '[')).toEqual({ kind: 'insert', text: 'ab []', caret: 4 });
    expect(pairActionAt('ab ', 3, 3, ']')).toBeNull();
  });

  it('a caret beyond the length clamps without crashing', () => {
    expect(() => pairActionAt('ab', 9, 9, '[')).not.toThrow();
    expect(pairActionAt('', 0, 0, ']')).toBeNull(); // closer at EOF: nothing to skip
  });
});

describe('pairActionAt — Jinja opener law (round-1 A-01)', () => {
  it('the second { of {{ types literally — it must NOT skip the auto-inserted }', () => {
    // Type '{' on an empty buffer -> auto-pair '{}' with the caret between.
    // The second '{' arriving there must be a literal insert: skipping ate
    // it and corrupted every Jinja expression ('{} x }}').
    expect(pairActionAt('{}', 1, 1, '{')).toBeNull();
  });

  it('a { typed right after any existing { is literal (it opens Jinja)', () => {
    expect(pairActionAt('{', 1, 1, '{')).toBeNull();
    expect(pairActionAt('{{}', 2, 2, '{')).toBeNull();
  });

  it('the [ opener-skip law is UNCHANGED — no [[] (the asymmetry is the point)', () => {
    expect(pairActionAt('[]', 1, 1, '[')).toEqual({ kind: 'skip', caret: 2 });
  });

  it('typing {{ x }} char-by-char yields exactly {{ x }}', () => {
    let value = '';
    let caret = 0;
    for (const ch of '{{ x }}') ({ value, caret } = typeChar(value, caret, ch));
    expect(value).toBe('{{ x }}');
    expect(caret).toBe(7);
  });

  it('typing {% if x %} char-by-char yields exactly {% if x %}', () => {
    let value = '';
    let caret = 0;
    for (const ch of '{% if x %}') ({ value, caret } = typeChar(value, caret, ch));
    expect(value).toBe('{% if x %}');
    expect(caret).toBe(10);
  });

  it('typing a full Jinja value keeps every closer balanced', () => {
    const typed = 'speed: {{ printer.toolhead.speed }}';
    let value = '';
    let caret = 0;
    for (const ch of typed) ({ value, caret } = typeChar(value, caret, ch));
    expect(value).toBe(typed);
    expect(caret).toBe(typed.length);
  });
});

describe('pairKeyDecision — ghost disposition table (round-1 A-02)', () => {
  const insert: PairAction = { kind: 'insert', text: '[]', caret: 1 };
  const skip: PairAction = { kind: 'skip', caret: 1 };

  it('no action is literal — the browser types', () => {
    expect(pairKeyDecision(null, false, false)).toBe('literal');
    expect(pairKeyDecision(null, true, true)).toBe('literal');
  });

  it('a ghost-TOUCHED key refuses unswallowed (the beforeinput veto answers)', () => {
    expect(pairKeyDecision(insert, true, true)).toBe('refuse-unswallowed');
    expect(pairKeyDecision(skip, true, true)).toBe('refuse-unswallowed');
  });

  it('a skip refused while ghosts show refuses SWALLOWED — never doubles', () => {
    // The defect this table exists for: the old code returned without
    // preventDefault, so the browser natively inserted the closer (`[]]`).
    expect(pairKeyDecision(skip, false, true)).toBe('refuse-swallowed');
  });

  it('everything else applies: insert in ghost mode converts through the strip path; skip applies when display==live', () => {
    expect(pairKeyDecision(insert, false, true)).toBe('apply');
    expect(pairKeyDecision(skip, false, false)).toBe('apply');
    expect(pairKeyDecision(insert, false, false)).toBe('apply');
  });
});

describe('round-trips (typed char-by-char through the same maths)', () => {
  it('typing [foo] char-by-char yields [foo] with the caret after ]', () => {
    let value = '';
    let caret = 0;
    for (const ch of '[foo]') ({ value, caret } = typeChar(value, caret, ch));
    expect(value).toBe('[foo]');
    expect(caret).toBe(5);
  });

  it("typing 'a' after a space yields 'a' (quote round-trip, round-2 m8)", () => {
    let value = ' ';
    let caret = 1;
    for (const ch of "'a'") ({ value, caret } = typeChar(value, caret, ch));
    expect(value).toBe(" 'a'");
    expect(caret).toBe(4);
  });
});
