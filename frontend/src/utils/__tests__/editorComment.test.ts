import { describe, expect, it } from 'vitest';

import { toggleComment } from '@/utils/editorComment';

describe('toggleComment', () => {
  it('add mode: every non-blank line gains "# " after its indent; blank lines untouched', () => {
    const text = 'alpha: 1\n\nbeta: 2\ngamma: 3';
    const r = toggleComment(text, 0, text.length);
    expect(r.text).toBe('# alpha: 1\n\n# beta: 2\n# gamma: 3');
    // Caret law: lo=0 sits AT the first marker (no shift), hi shifts +2 per changed line.
    expect(r.start).toBe(0);
    expect(r.end).toBe(text.length + 6);
  });

  it('strip mode: "#" plus at most one following space removed; "#foo" (no space) -> "foo"', () => {
    const text = '# alpha: 1\n#beta: 2\n  # gamma: 3';
    const r = toggleComment(text, 0, text.length);
    expect(r.text).toBe('alpha: 1\nbeta: 2\n  gamma: 3');
  });

  it('mixed block (one uncommented line) -> add mode on all non-blank lines', () => {
    const text = '# one\ntwo\n# three';
    const r = toggleComment(text, 0, text.length);
    // VS Code parity: add mode touches EVERY non-blank line — an
    // already-commented line becomes "# #three" (simplest rule, pinned).
    expect(r.text).toBe('# # one\n# two\n# # three');
  });

  it('collapsed caret mid-line toggles its line; caret maps correctly in both modes', () => {
    const add = toggleComment('alpha: 1\nbeta: 2', 3, 3);
    expect(add.text).toBe('# alpha: 1\nbeta: 2');
    expect(add.start).toBe(5); // still on the same character ('h' of alpha)
    expect(add.end).toBe(5);

    const strip = toggleComment('# alpha: 1\nbeta: 2', 4, 4);
    expect(strip.text).toBe('alpha: 1\nbeta: 2');
    expect(strip.start).toBe(2); // still on the same character ('p' of alpha)
  });

  it('caret boundaries: strip clamps inside-marker offsets to the marker; add never shifts an offset AT the marker', () => {
    // Strip: selection start between '#' and ' ' clamps to the marker position.
    const inside = toggleComment('# alpha: 1', 1, 1);
    expect(inside.text).toBe('alpha: 1');
    expect(inside.start).toBe(0);
    expect(inside.end).toBe(0);

    // Add: an endpoint exactly at the marker does not shift (strict `>`, the
    // outdentSelection law — textIndent.ts:128-134).
    const atLine2 = toggleComment('alpha: 1\nbeta: 2', 9, 9);
    expect(atLine2.text).toBe('alpha: 1\n# beta: 2');
    expect(atLine2.start).toBe(9);
    expect(atLine2.end).toBe(9);

    // Add: multi-line endpoints shift +2 per changed line.
    const all = toggleComment('a: 1\nb: 2\nc: 3', 0, 14);
    expect(all.text).toBe('# a: 1\n# b: 2\n# c: 3');
    expect(all.start).toBe(0);
    expect(all.end).toBe(20);
  });

  it('selection ending exactly at a line start does not pull the next line in', () => {
    // lineRangeForSelection law (textIndent.ts:51-57): ending ON the newline
    // covers line 1 only.
    const text = 'a: 1\nb: 2';
    const r = toggleComment(text, 0, 4);
    expect(r.text).toBe('# a: 1\nb: 2');
  });

  it('tab-indented lines keep their tab; "# " lands after it', () => {
    const text = '\tfoo: 1\n\t\tbar: 2';
    const r = toggleComment(text, 0, text.length);
    expect(r.text).toBe('\t# foo: 1\n\t\t# bar: 2');
  });

  it('lone "#" line strips to empty and a second toggle does not re-add it', () => {
    const text = '#\nfoo: 1';
    const r1 = toggleComment(text, 0, 1);
    expect(r1.text).toBe('\nfoo: 1');
    // Empty lines are never touched in add mode either — the toggle is
    // deliberately NOT round-trip for lone markers (pinned).
    const r2 = toggleComment(r1.text, 0, 1);
    expect(r2.text).toBe('\nfoo: 1');
  });

  it('offsets are UTF-16 string offsets matching selectionStart/End', () => {
    // '🖨' is a surrogate pair (two UTF-16 units): offsets 1-2.
    const text = 'a🖨b: 1';
    const r = toggleComment(text, 3, 3); // caret on 'b'
    expect(r.text).toBe('# a🖨b: 1');
    expect(r.start).toBe(5); // shifted +2 — still on 'b'
  });
});
