import { describe, expect, it } from 'vitest';
import {
  PANE_DIFF_CONTEXT,
  buildPendingDiffModel,
  livePendingLines,
  paneModeFor,
  selectionOverlapsChange,
  type PendingDiffModel,
} from '../pendingDiff';
import { APPROVAL_DIFF_MAX_LINES, buildApprovalDiffLines } from '../approvalDiff';
import { createConfigPatch, parsePatch } from '../configDiff';
import type { ApprovalCard } from '../../services/api';
import type { ChatReference } from '../chatReferences';

const BEFORE = `[printer]
kinematics: corexy
max_velocity: 300
max_accel: 8000
`;
const AFTER = `[printer]
kinematics: corexy
max_velocity: 300
max_accel: 12000
`;

const card = (over: Partial<ApprovalCard> = {}): ApprovalCard => ({
  approvalId: 'a1',
  file: 'printer.cfg',
  op: 'set_param',
  summary: 'set max_accel to 12000',
  diff: { file: 'printer.cfg', before: BEFORE, after: AFTER },
  advisories: [],
  timeoutSeconds: 90,
  ...over,
});

const lines = (startLine: number, endLine: number): ChatReference => ({
  id: `lines:printer.cfg:${startLine}-${endLine}`,
  kind: 'lines',
  file: 'printer.cfg',
  startLine,
  endLine,
  text: '',
});

describe('buildPendingDiffModel', () => {
  it('uses the card\'s builder, with the whole file as context', () => {
    const model = buildPendingDiffModel(card());
    expect(model).not.toBeNull();
    // Same builder + renderer as the card; the pane just widens the context
    // from the card's 2 lines to the entire file.
    expect(model!.lines).toEqual(
      parsePatch(createConfigPatch(
        'printer.cfg', BEFORE, AFTER, 'before', 'after', PANE_DIFF_CONTEXT,
      )),
    );
    expect(PANE_DIFF_CONTEXT).toBeGreaterThan(2);
  });

  it('shows the WHOLE file — untouched lines far from the change are present', () => {
    const before = [
      '# top of the file',
      '[printer]',
      'kinematics: corexy',
      ...Array.from({ length: 60 }, (_, i) => `filler_${i}: ${i}`),
      'max_accel: 8000',
      ...Array.from({ length: 20 }, (_, i) => `tail_${i}: ${i}`),
      '',
    ].join('\n');
    const after = before.replace('max_accel: 8000', 'max_accel: 12000');
    const model = buildPendingDiffModel(
      card({ diff: { file: 'printer.cfg', before, after } }),
    )!;
    const contents = model.lines.map((l) => l.content);
    const body = model.lines.filter((l) => l.type !== 'header').map((l) => l.content);
    expect(body[0]).toBe('# top of the file');
    expect(body[body.length - 1]).toBe('tail_19: 19');
    expect(contents).toContain('filler_0: 0');
    expect(contents).toContain('tail_19: 19');
    expect(model.added).toBe(1);
    expect(model.removed).toBe(1);
    // Every line of the file is represented (no hunk collapsing).
    expect(model.lines.filter((l) => l.type === 'header').length).toBe(1);
  });

  it('counts added/removed rows and finds the first changed row', () => {
    const model = buildPendingDiffModel(card())!;
    expect(model.added).toBe(1);
    expect(model.removed).toBe(1);
    expect(model.lines[model.firstChangedRow].type).toBe('removed');
  });

  it('maps the change onto the BEFORE file line numbers (editor coordinates)', () => {
    const model = buildPendingDiffModel(card())!;
    // max_accel is line 4 of the current text.
    expect(model.changedLines).toEqual([4]);
  });

  it('maps an APPENDED line onto its insertion point', () => {
    const before = '[gcode_macro PURGE]\ngcode:\n    G28\n';
    const after = '[gcode_macro PURGE]\ngcode:\n    G28\n    M117 Purging\n';
    const model = buildPendingDiffModel(card({
      op: 'patch_section',
      diff: { file: 'printer.cfg', before, after },
    }))!;
    expect(model.removed).toBe(0);
    expect(model.added).toBe(1);
    expect(model.changedLines).toEqual([4]);
  });

  it('is UNCAPPED where the card is capped, and carries no truncation row', () => {
    const before = Array.from({ length: 400 }, (_, i) => `param_${i}: ${i}`).join('\n');
    const after = Array.from({ length: 400 }, (_, i) => `param_${i}: ${i + 1}`).join('\n');
    const model = buildPendingDiffModel(card({ diff: { file: 'f.cfg', before, after } }))!;
    const cardLines = buildApprovalDiffLines(
      'f.cfg', before, after, APPROVAL_DIFF_MAX_LINES,
    );
    expect(model.lines.length).toBeGreaterThan(cardLines.length);
    expect(model.lines.some((l) => l.content.includes('more diff lines'))).toBe(false);
  });

  it('returns null when the card carries no diff', () => {
    expect(buildPendingDiffModel(card({ diff: null }))).toBeNull();
  });

  it('carries the card identity for stale-response guards', () => {
    const model = buildPendingDiffModel(card({ approvalId: 'a7' }))!;
    expect(model.approvalId).toBe('a7');
    expect(model.file).toBe('printer.cfg');
    expect(model.op).toBe('set_param');
  });
});

describe('selectionOverlapsChange', () => {
  const model = buildPendingDiffModel(card())!;

  it('is true when the highlighted range covers a changed line', () => {
    expect(selectionOverlapsChange(model, lines(4, 4))).toBe(true);
    expect(selectionOverlapsChange(model, lines(1, 5))).toBe(true);
    expect(selectionOverlapsChange(model, lines(5, 4))).toBe(true); // reversed range
  });

  it('is false for a highlight that avoids the changed lines', () => {
    expect(selectionOverlapsChange(model, lines(1, 3))).toBe(false);
    expect(selectionOverlapsChange(model, lines(6, 9))).toBe(false);
  });

  it('is false for a bare caret (no selection reference) or another kind', () => {
    expect(selectionOverlapsChange(model, null)).toBe(false);
    expect(selectionOverlapsChange(model, { ...lines(4, 4), kind: 'section' })).toBe(false);
    expect(selectionOverlapsChange(model, { ...lines(4, 4), startLine: undefined })).toBe(false);
  });
});

describe('paneModeFor', () => {
  const model = buildPendingDiffModel(card())!;
  const base = { isActive: true, selection: null } as const;

  it('stays on the editor with no card, or when the text view is not showing', () => {
    expect(paneModeFor({ ...base, model: null, takeover: 'auto' })).toBe('editor');
    expect(paneModeFor({ model, takeover: 'auto', isActive: false, selection: null })).toBe('editor');
    // Even an explicit request cannot force the takeover from another view.
    expect(paneModeFor({ model, takeover: 'shown', isActive: false, selection: null })).toBe('editor');
  });

  it('takes over by default, including with a bare caret elsewhere', () => {
    expect(paneModeFor({ ...base, model, takeover: 'auto' })).toBe('diff');
    expect(paneModeFor({ ...base, model, takeover: 'auto', selection: lines(1, 2) })).toBe('diff');
  });

  it('shows the chip instead when the highlight covers the changed lines', () => {
    expect(paneModeFor({ ...base, model, takeover: 'auto', selection: lines(4, 6) })).toBe('chip');
  });

  it('lets the user override in both directions', () => {
    expect(paneModeFor({ ...base, model, takeover: 'shown', selection: lines(4, 6) })).toBe('diff');
    expect(paneModeFor({ ...base, model, takeover: 'hidden', selection: null })).toBe('chip');
  });
});

describe('model ↔ card agreement on non-op payloads', () => {
  it('keeps working when the card is a new-file write', () => {
    // The model reads ONLY card.diff — never pendingEdits — so an op whose
    // after-text is a whole new file is just rows with nothing removed.
    const model = buildPendingDiffModel(card({
      op: 'new_file',
      diff: { file: 'macros.cfg', before: '', after: '[gcode_macro X]\ngcode:\n    G28\n' },
    })) as PendingDiffModel;
    expect(model.removed).toBe(0);
    expect(model.changedLines).toEqual([1]);
  });
});

describe('livePendingLines', () => {
  it('marks nothing when the frame equals the live text', () => {
    const marks = livePendingLines(BEFORE, BEFORE);
    expect(marks.addedLines.size).toBe(0);
    expect(marks.removedAnchors.size).toBe(0);
  });

  it("anchors a replacement's deletion at its OWN line, not the line below", () => {
    // Sir's bug report 2026-10-08: the old walk flushed at the next context
    // part, i.e. AFTER the added lines advanced the counter, so 'b'→'B'
    // painted the untouched 'c' red and left the green 'B' unmarked.
    const frame = 'a\nb\nc\n';
    const live = 'a\nB\nc\nd\n';
    const marks = livePendingLines(frame, live);
    expect([...marks.addedLines]).toEqual([2, 4]); // 'B' added; 'd' added
    expect(marks.removedAnchors.get(2)).toBe(1); // 'b' is gone at line 2 — where 'B' is
    expect(marks.removedAnchors.get(3)).toBeUndefined(); // 'c' is innocent
    expect(marks.removedContents.get(2)).toEqual(['b']);
  });

  it('anchors a pure deletion at the return line (unchanged by the fix)', () => {
    // Nothing in a pure-deletion run advances the live counter, so the
    // return line IS the run start — the law above, verbatim.
    const frame = 'a\nb\nc\n';
    const live = 'a\nc\n';
    const marks = livePendingLines(frame, live);
    expect(marks.removedAnchors.get(2)).toBe(1); // 'b' returns at line 2 ('c')
    expect([...marks.addedLines]).toEqual([]);
  });

  it('anchors a multi-line replacement run at its top line with the full count', () => {
    const frame = 'k = 1\nx = 2\ny = 3\nz = 4\n';
    const live = 'k = 1\nx = 20\ny = 30\nz = 4\n';
    const marks = livePendingLines(frame, live);
    expect([...marks.addedLines]).toEqual([2, 3]);
    expect(marks.removedAnchors.get(2)).toBe(2); // two frame lines gone, at the run top
    expect(marks.removedAnchors.get(4)).toBeUndefined();
  });

  it("shares the run's top-line anchor with the strip stop on del+add runs", () => {
    // Review-surface law 7: gutter mark, red row, strip stop, inline pair —
    // ONE coordinate (ReviewRun.liveStart). Deletion mid-file + addition
    // elsewhere must not smear the anchor.
    const frame = '[a]\nx = 1\ny = 2\nz = 3\n\n[b]\nk = 9\n';
    const live = '[a]\nx = 1\nz = 3\n\n[b]\nk = 9\nk2 = 10\n';
    const marks = livePendingLines(frame, live);
    expect(marks.removedAnchors.get(3)).toBe(1); // 'y = 2' returns at line 3 ('z = 3')
    expect([...marks.addedLines]).toEqual([7]);
  });

  it('tracks the marks as the user hand-edits ABOVE a pending change', () => {
    // The frame is the pre-review text; the live text grew a line at the top.
    // The pending mark must ride the added line, not stay at the old number.
    const frame = 'x = 1\n';
    const pending = 'x = 2\n';
    const marks1 = livePendingLines(frame, pending);
    expect([...marks1.addedLines]).toEqual([1]);
    const handEdited = '# note\nx = 2\n';
    const marks2 = livePendingLines(frame, handEdited);
    expect([...marks2.addedLines]).toEqual([1, 2]); // note (human) + x = 2 (AI)
  });

  it('anchors an end-of-file deletion to the last live line', () => {
    const marks = livePendingLines('a\nb\nc\n', 'a\nb\n');
    expect(marks.removedAnchors.get(2)).toBe(1);
  });

  it('anchors everything to line 1 when the live text is empty', () => {
    const marks = livePendingLines('a\nb\n', '');
    expect(marks.removedAnchors.get(1)).toBe(2);
  });

  it('counts a multi-line chunk, newline-terminated or not', () => {
    const marks = livePendingLines('a\n', 'a\nb\nc');
    expect([...marks.addedLines]).toEqual([2, 3]);
  });
});

describe('paneModeFor with the live (ledger) path', () => {
  const model = buildPendingDiffModel(card())!;
  const base = { isActive: true } as const;

  it('reviews in place, even while the highlight covers the changed lines', () => {
    // The tints paint the very lines the reader is pointing at — there is no
    // pane to take away from them, so the chip rule does not apply.
    expect(paneModeFor({ ...base, model, takeover: 'auto', selection: null, live: true })).toBe('review');
    expect(paneModeFor({ ...base, model, takeover: 'auto', selection: lines(4, 4), live: true })).toBe('review');
  });

  it('the chip click flips to the compact MIRROR; Back to editing lands on review', () => {
    // On the live path "Show diff" is the mini-diff mirror, never the
    // whole-document read-only takeover (that is the card path's).
    expect(paneModeFor({ ...base, model, takeover: 'shown', selection: null, live: true })).toBe('mirror');
    // 'hidden' is a card-path state (Sir, 2026-10-07): the live path has no
    // fold — its edit view IS the review. A stale 'hidden' (a card the user
    // folded, then a live review arrived) must not chip the buffer into an
    // uncolored pane; that was the "marks vanish on return" bug.
    expect(paneModeFor({ ...base, model, takeover: 'hidden', selection: null, live: true })).toBe('review');
  });

  it('a ledger review with no card model still reviews (hasReview)', () => {
    expect(paneModeFor({ ...base, model: null, takeover: 'auto', selection: null, live: true, hasReview: true })).toBe('review');
    expect(paneModeFor({ ...base, model: null, takeover: 'shown', selection: null, live: true, hasReview: true })).toBe('mirror');
    expect(paneModeFor({ ...base, model: null, takeover: 'hidden', selection: null, live: true, hasReview: true })).toBe('review');
  });

  it('removals review IN the text view — ghosts, not the mirror (Sir 2026-10-08)', () => {
    // The removal auto-open of the mirror was SUPERSEDED the same day: the
    // red old line rides inside the live editor as a ghost row above its
    // green replacement (reviewDisplay), gutter renumbered over the display
    // rows. `auto` therefore stays on `review` for every live review…
    expect(paneModeFor({ ...base, model: null, takeover: 'auto', selection: null, live: true, hasReview: true })).toBe('review');
    // …and an explicit 'shown' still flips to the mirror — the only way
    // there. 'hidden' is a card-path state (unchanged): it lands on review.
    expect(paneModeFor({ ...base, model: null, takeover: 'shown', selection: null, live: true, hasReview: true })).toBe('mirror');
    expect(paneModeFor({ ...base, model: null, takeover: 'hidden', selection: null, live: true, hasReview: true })).toBe('review');
    // Not active still wins over everything.
    expect(paneModeFor({ model: null, takeover: 'auto', isActive: false, selection: null, live: true, hasReview: true })).toBe('editor');
  });

  it('never reviews from another view or with no review at all', () => {
    expect(paneModeFor({ model, takeover: 'auto', isActive: false, selection: null, live: true })).toBe('editor');
    expect(paneModeFor({ model: null, takeover: 'auto', isActive: true, selection: null, live: true })).toBe('editor');
    expect(paneModeFor({ model: null, takeover: 'auto', isActive: true, selection: null, live: true, hasReview: false })).toBe('editor');
  });
});

