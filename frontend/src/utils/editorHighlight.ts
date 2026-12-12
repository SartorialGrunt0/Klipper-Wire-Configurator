import type { IssueSeverity } from './issueSummary';
import { insideGcodeBlock } from './configCompletion';

/**
 * Syntax highlighting for the text view's overlay `<pre>`.
 *
 * **The code is ONE continuous text block** (lines joined with `\n`). Wrapping
 * lines in their own block boxes — however convenient for painting a
 * full-width row tint — reintroduces the gutter drift fixed in e482e63:
 * per-line boxes round their offsets independently of the textarea's
 * continuous line boxes, so the numbers advance in increments slightly smaller
 * than the lines and the error grows with the document length.
 *
 * A floating band layer is no better: it computes a row's position from the
 * font metrics in a layer that is NOT the text, so anything that makes that
 * layer lay out differently (engine, zoom, display scaling) moves the tint off
 * its line without moving the text.
 *
 * So a tint is an **inline span wrapped around the line's own markup**: an
 * inline box adds no line box, the glyphs keep their exact positions, and the
 * background is painted by the same boxes that draw the characters — it cannot
 * end up on a different line than its text, in any engine, at any zoom.
 *
 * The trade-off is that the tint covers the line's text, not the full width of
 * the editor.
 */

export interface HighlightOptions {
  /**
   * 1-based line → severity. `error` tints the line red, `warning` yellow.
   * `info` is deliberately untinted: it is legal, order-dependent context, not
   * an alarm.
   */
  lineSeverities?: ReadonlyMap<number, IssueSeverity>;
  /**
   * Inline ghost suggestion drawn at the caret. Same rule as the tints: an
   * inline span inside the line's own markup, so it occupies the line box that
   * already exists and cannot move the text.
   */
  ghost?: { line: number; column: number; text: string } | null;
  /**
   * 1-based live lines that carry an undecided AI change (Zed-model review:
   * pending changes tint the LIVE buffer instead of replacing it). Same
   * inline-span rule as the severity tints.
   */
  pendingAdded?: ReadonlySet<number>;
  /**
   * 1-based lines where an undecided DELETION would return: painted with the
   * red row mark (`.kl-line-removed`). Like every other live-editor mark it
   * is INLINE — the text's own line box paints it, so it cannot drift from
   * the text at any zoom (the band layer this replaced computed row positions
   * outside the text and slid −13px by line 702 at 90% zoom, 2026-10-07).
   */
  pendingRemoved?: ReadonlySet<number>;
  /**
   * DISPLAY rows that are ghost rows — the deleted frame line re-inserted
   * INSIDE the textarea's own value above the live line that replaced it
   * (Sir, 2026-10-08). Painted as the mini-diff's red row (`.kl-line-ghost`,
   * red glyphs + full-row red tint): the ghost is a display fiction, so it
   * outranks every live-space tint and answers to none of them — severity,
   * pending, and current-line maps arrive re-keyed to display rows and can
   * never collide with a ghost row (liveLineToDisplayLine is strictly
   * monotonic around the inserted block).
   */
  ghostRows?: ReadonlySet<number>;
  /**
   * Lines that ANCHOR a pending run's inline Keep/Undo pair: 1-based live
   * line → run key. Emits a zero-width marker span (`kl-run-anchor`,
   * data-run-key) inside the line's own markup — invisible, layout-neutral,
   * and MEASURABLE: the floating decision pair positions itself from this
   * span's rect, so its vertical position comes from the text layout itself,
   * never from font-metric arithmetic outside the text (the inline law).
   */
  runAnchors?: ReadonlyMap<number, string>;
  /**
   * 1-based line holding the caret, highlighted so "where am I" is ambient
   * (Zed renders it even unfocused). The weakest tint in the stack — see
   * TINT PRECEDENCE on `buildHighlightedHtml`.
   */
  currentLine?: number | null;
  /** Focused editor: the caret line paints stronger than an unfocused one. */
  currentLineFocused?: boolean;
  /**
   * DISPLAY rows that are ghost rows, from the review display. The gcode
   * context walk blanks them (display fiction law — a removed frame line at
   * smaller indent would otherwise become the walk's stop and flip
   * `inGcode` for every following line, flickering highlights between
   * review states). Optional: callers without review state get the
   * identity walk (a required field would break the no-options pin).
   */
  ghostDisplayLines?: readonly number[];
}

/**
 * TINT PRECEDENCE — designed once, in the editable-pending round (2026-10-05),
 * so the highlights cannot fight one another as the stack grows:
 *
 *   error > warning > pending > current-line (focused or not)
 *
 * ONE tint class per line, strongest wins; a pending line that is also an
 * error line shows red (the AI's change being wrong IS the news), and a
 * pending line under the caret shows green — position loses to a claim about
 * the content, because the caret marker is ambient, not information.
 */
export const TINT_CLASS: Record<'error' | 'warning', string> = {
  error: 'kl-line-error',
  warning: 'kl-line-warning',
};
const PENDING_CLASS = 'kl-line-pending';
const REMOVED_CLASS = 'kl-line-removed';
const GHOST_CLASS = 'kl-line-ghost';
const CURRENT_CLASS = 'kl-line-current';
const CURRENT_UNFOCUSED_CLASS = 'kl-line-current-unfocused';

/** The tint class for one line under the precedence above, or null. */
export function tintClassFor(options: {
  severity?: IssueSeverity;
  pending?: boolean;
  removed?: boolean;
  ghost?: boolean;
  current?: boolean;
  focused?: boolean;
}): string | null {
  const { severity, pending, removed, ghost, current, focused } = options;
  // Ghost beats everything (Sir, 2026-10-08): the red old line is the whole
  // news of its row — a severity or caret claim about a display fiction
  // would rewrite the diff's own vocabulary. Callers re-key every live-space
  // map to display rows, where ghost rows occupy slots no live line maps to.
  if (ghost) return GHOST_CLASS;
  if (severity === 'error') return TINT_CLASS.error;
  if (severity === 'warning') return TINT_CLASS.warning;
  // Pending beats removed (Sir, 2026-10-08): on a REPLACEMENT run the two
  // coincide — the run's removal anchors at its own top live line (law of
  // `livePendingLines`), which is also the green line that replaced the old
  // text. That line EXISTS in the buffer with new content, so green owns the
  // row; the deletion it carries is not invisible — the gutter paints the
  // red −N with the removed-text tooltip on the same line. A PURE deletion
  // anchors on a context line no green claims, so it still gets the red row.
  if (pending) return PENDING_CLASS;
  if (removed) return REMOVED_CLASS;
  if (current) return focused ? CURRENT_CLASS : CURRENT_UNFOCUSED_CLASS;
  return null;
}

export function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;');
}

// ── G3: token rendering for fallback lines (Jinja, gcode bodies) ─────────

interface LineContext {
  /**
   * The line sits inside a `gcode:` / `gcode_on_error:` block. Computed with
   * the SAME `insideGcodeBlock` the completion uses — one definition of
   * "what is a gcode block", so the two cannot drift.
   */
  inGcode: boolean;
}

/**
 * Ghost rows are blanked in the WALK copy only (display fiction law — they
 * are not part of the live file): a removed frame line at smaller indent
 * would become the indent walk's stop and flip `inGcode` for every following
 * line. Rendering classification still uses the REAL lines; ghost rows keep
 * their text and the `.kl-line-ghost` !important law keeps them red.
 */
function lineContexts(lines: string[], ghostDisplayLines: readonly number[] = []): LineContext[] {
  const ghostSet = new Set(ghostDisplayLines);
  const walkLines = lines.map((l, i) => (ghostSet.has(i + 1) ? '' : l));
  return walkLines.map((line, i) => ({
    inGcode: line.trim() ? insideGcodeBlock(walkLines, i, line) : false,
  }));
}

/** The three Jinja branches: statement, comment, expression. Per-line input — multi-line Jinja stays plain by construction (v1 scope). */
const JINJA_RE = /\{%[\s\S]*?%\}|\{#[\s\S]*?#\}|\{\{[\s\S]*?\}\}/g;
/** "Line contains Jinja" probe (no /g — .test must not advance lastIndex). */
const HAS_JINJA_RE = /\{[%#]|\{\{/;

interface Token {
  text: string;
  /** CSS color variable; undefined = plain (primary) text, no span. */
  color?: string;
}

/**
 * Leading command word of a gcode line. B2 law: `^\s*` — real macro bodies
 * are INDENTED and insideGcodeBlock returns false at indent 0, so a regex
 * without the whitespace class would color nothing where it matters.
 */
const GCODE_LEAD_RE = /^(\s*)(G\d+|M\d+|T\d+|[A-Za-z_][A-Za-z0-9_]*)/;

/**
 * ONE pass over the line: Jinja spans first, then in each non-Jinja segment
 * the `;` tail, then the leading command word. The ghost-split path slices
 * THIS array at the caret column instead of re-running anchored regexes on a
 * suffix (which would re-color mid-line tokens and tear Jinja spans).
 */
function tokenizeGcodeLine(line: string): Token[] {
  const tokens: Token[] = [];
  let last = 0;
  for (const m of line.matchAll(JINJA_RE)) {
    const idx = m.index ?? 0;
    if (idx > last) pushPlainSegments(tokens, line.slice(last, idx));
    tokens.push({ text: m[0], color: 'var(--color-syntax-jinja)' });
    last = idx + m[0].length;
  }
  if (last < line.length) pushPlainSegments(tokens, line.slice(last));
  return tokens;
}

/**
 * Within a non-Jinja segment: the FIRST `;` splits the comment tail (it
 * carries the whitespace before it, so `G28 ; home` tails ` ; home`); the
 * head gets the leading command word.
 */
function pushPlainSegments(tokens: Token[], seg: string): void {
  const semi = seg.indexOf(';');
  if (semi === -1) {
    pushHead(tokens, seg);
    return;
  }
  let tailStart = semi;
  while (tailStart > 0 && (seg[tailStart - 1] === ' ' || seg[tailStart - 1] === '\t')) tailStart -= 1;
  pushHead(tokens, seg.slice(0, tailStart));
  tokens.push({ text: seg.slice(tailStart), color: 'var(--color-text-secondary)' });
}

function pushHead(tokens: Token[], head: string): void {
  const m = GCODE_LEAD_RE.exec(head);
  if (!m) {
    if (head) tokens.push({ text: head });
    return;
  }
  if (m[1]) tokens.push({ text: m[1] }); // leading whitespace: plain, never padded
  tokens.push({ text: m[2], color: 'var(--color-syntax-gcode)' });
  const rest = head.slice(m[0].length);
  if (rest) tokens.push({ text: rest });
}

function tokensHtml(tokens: readonly Token[]): string {
  return tokens
    .map((t) => (t.color ? `<span style="color: ${t.color}">${escapeHtml(t.text)}</span>` : escapeHtml(t.text)))
    .join('');
}

/** Split the token list at a CHARACTER column, cutting any straddling token. */
function sliceTokensAt(tokens: readonly Token[], column: number): [Token[], Token[]] {
  const before: Token[] = [];
  const after: Token[] = [];
  let consumed = 0;
  let splitting = false;
  for (const t of tokens) {
    if (splitting) { after.push({ ...t }); continue; }
    const end = consumed + t.text.length;
    if (end <= column) { before.push({ ...t }); consumed = end; continue; }
    const cut = Math.max(0, column - consumed);
    if (cut > 0) before.push({ text: t.text.slice(0, cut), color: t.color });
    const rest = t.text.slice(cut);
    if (rest) after.push({ text: rest, color: t.color });
    splitting = true;
  }
  return [before, after];
}

// The four legacy branches, extracted so the ghost-split path can ask which
// renderer owns a line without duplicating the regexes.
const COMMENT_RE = /^\s*#/;
const SECTION_RE = /^\s*(#?)\[([^\]]+)\]\s*$/;
const INCLUDE_RE = /^\s*\[include\s+[^\]]+\]\s*$/i;
const PARAM_RE = /^(\s*)(#?)([A-Za-z0-9_][A-Za-z0-9_\-]*)(\s*[:=]\s*)(.*)$/;

function renderLine(line: string, ctx: LineContext): string {
  const escaped = escapeHtml(line);
  if (COMMENT_RE.test(line)) {
    return `<span style="color: var(--color-text-secondary)">${escaped}</span>`;
  }
  const includeMatch = line.match(INCLUDE_RE);
  if (includeMatch) {
    // Round-1 A-03: this branch must run BEFORE the section branch —
    // SECTION_RE also matches `[include …]`, so with the old order the
    // include token was unreachable dead code. The whole line paints with
    // the include color (whitespace and case preserved; INCLUDE_RE has no
    // capture group to rebuild the header from).
    return `<span style="color: var(--color-syntax-include)">${escaped}</span>`;
  }
  const sectionMatch = line.match(SECTION_RE);
  if (sectionMatch) {
    const prefix = sectionMatch[1] ? '<span style="color: var(--color-text-secondary)">#</span>' : '';
    return `${prefix}<span style="color: var(--color-syntax-section)">[${escapeHtml(sectionMatch[2])}]</span>`;
  }
  const paramMatch = line.match(PARAM_RE);
  if (paramMatch) {
    const [, ws, hash, key, sep, rawValue] = paramMatch;
    return `${escapeHtml(ws)}${hash ? '<span style="color: var(--color-text-secondary)">#</span>' : ''}<span style="color: var(--color-syntax-key)">${escapeHtml(key)}</span><span style="color: var(--color-text-secondary)">${escapeHtml(sep)}</span><span style="color: var(--color-syntax-value)">${escapeHtml(rawValue)}</span>`;
  }
  // Fallback: Jinja or a gcode-body line renders through the token list;
  // everything else stays plain (the blank-line ' ' fallback law survives —
  // tokenizeGcodeLine of an empty line yields no tokens).
  if (HAS_JINJA_RE.test(line) || ctx.inGcode) {
    return tokensHtml(tokenizeGcodeLine(line)) || ' ';
  }
  return escaped || ' ';
}

/**
 * Ghost split: token-rendered lines tokenize ONCE and slice at the column —
 * never re-render the suffix through anchored regexes (mid-line words would
 * re-color and Jinja spans would tear). Legacy-branch lines keep today's
 * slice behavior: their regexes are line-anchored and the suffix divergence
 * is pre-existing law.
 */
function renderLineWithGhost(
  line: string,
  ghost: { column: number; text: string },
  ctx: LineContext,
): string {
  const tokenOwned = !COMMENT_RE.test(line) && !SECTION_RE.test(line) &&
    !INCLUDE_RE.test(line) && !PARAM_RE.test(line) &&
    (HAS_JINJA_RE.test(line) || ctx.inGcode);
  if (!tokenOwned) {
    return renderLine(line.slice(0, ghost.column), ctx) +
      ghostHtml(ghost.text) +
      renderLine(line.slice(ghost.column), ctx);
  }
  const [before, after] = sliceTokensAt(tokenizeGcodeLine(line), ghost.column);
  return tokensHtml(before) + ghostHtml(ghost.text) + (tokensHtml(after) || ' ');
}

/** Ghost span markup for a suggestion at `column` of the line. */
export function ghostHtml(text: string): string {
  return `<span class="kl-ghost">${escapeHtml(text)}</span>`;
}

export function buildHighlightedHtml(text: string, options: HighlightOptions = {}): string {
  const severities = options.lineSeverities;
  const ghost = options.ghost;
  const pending = options.pendingAdded;
  const removed = options.pendingRemoved;
  const ghostRows = options.ghostRows;
  const anchors = options.runAnchors;
  const current = options.currentLine ?? null;
  const escapeAttr = (value: string) => escapeHtml(value).replace(/"/g, '&quot;');
  const lines = text.split('\n');
  // G3 context pre-pass: computed ONCE per render from the ghost-blanked
  // walk copy, so the per-line upward walk cannot flicker between review
  // states (a removed frame line must never become an indent stop).
  const contexts = lineContexts(lines, options.ghostDisplayLines ?? []);
  return lines
    .map((line, idx) => {
      const lineNumber = idx + 1;
      const ctx = contexts[idx];
      // The ghost sits inside the line's markup at the caret column, so it
      // shares the line box and cannot shift the text that follows it.
      const atGhost = ghost && ghost.line === lineNumber && ghost.text.length > 0;
      let html = atGhost
        ? renderLineWithGhost(line, ghost, ctx)
        : renderLine(line, ctx);

      const isGhostRow = ghostRows?.has(lineNumber) ?? false;
      const tint = tintClassFor({
        severity: severities?.get(lineNumber),
        pending: pending?.has(lineNumber) ?? false,
        removed: removed?.has(lineNumber) ?? false,
        ghost: isGhostRow,
        current: current === lineNumber,
        focused: options.currentLineFocused,
      });
      // The pair's anchor marker: an EMPTY inline span at the line's start —
      // zero-width, so it cannot shift a glyph, but its rect is a DOM truth
      // the floating pair measures. Inside the tint wrapper when there is one
      // (so it belongs to the same line box the tint paints). NEVER on a
      // ghost row: a run's Keep/Undo pair belongs on its LIVE (green) line,
      // and the caller's live→display re-key skips the ghost slots anyway.
      const anchorKey = isGhostRow ? undefined : anchors?.get(lineNumber);
      const marker = anchorKey !== undefined
        ? `<span class="kl-run-anchor" data-run-key="${escapeAttr(anchorKey)}"></span>`
        : '';
      if (!tint) return marker + html;
      // Pending review marks paint the FULL row (the mini-diff's look) via
      // the horizontal-overflow trick: padding-right stretches the tint
      // across the row, the equal negative margin nets the advance back to
      // zero so the text after it never shifts. Vertical padding is FORBIDDEN
      // on these spans — inline vertical padding grows the line box and
      // changes the pitch (measured 22.75 → 28.6px, 2026-10-07), which is
      // exactly what the overlay must never do: it shares the textarea's
      // rhythm character for character.
      const fullRow = tint === PENDING_CLASS || tint === REMOVED_CLASS || tint === GHOST_CLASS;
      return `<span class="${tint}${fullRow ? ' kl-row-full' : ''}">${marker}${html}</span>`;
    })
    .join('\n');
}
