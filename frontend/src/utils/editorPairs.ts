/**
 * Bracket/quote auto-close maths for the text view. Pure string/offset
 * arithmetic, mirroring textIndent.ts: the component decides what to DO,
 * these functions pin WHAT happens.
 */

/** Pairs that auto-close. Quotes are their own closers (type-over). */
export const PAIRS: ReadonlyArray<readonly [string, string]> = [
  ['[', ']'],
  ['{', '}'],
  ['(', ')'],
  ['"', '"'],
  ["'", "'"],
];

/** opener → closer ('[' → ']'; '"' → '"'). */
const OPEN_TO_CLOSE = new Map(PAIRS);
/** Every closer char, for type-over tests. */
const CLOSERS = new Set(PAIRS.map(([, close]) => close));
/** Chars after which an opener may auto-close (VS Code's autoCloseBefore). */
const AUTO_CLOSE_BEFORE = new Set([';', ':', '.', ',', '=', '}', ']', ')', '>']);

export type PairAction =
  | { kind: 'insert'; text: string; caret: number }
  | { kind: 'skip'; caret: number };

/** True for keys the auto-close branch owns: pair characters with no
 *  Ctrl/Cmd/Alt. Shift is allowed (quotes are Shift+' on US layouts). */
export function matchPairKey(e: {
  key: string; ctrlKey: boolean; metaKey: boolean; altKey: boolean;
}): boolean {
  if (e.ctrlKey || e.metaKey || e.altKey) return false;
  return OPEN_TO_CLOSE.has(e.key) || CLOSERS.has(e.key);
}

/**
 * What pressing `key` at the caret should do, or null to let the browser
 * type literally. Branches on ROLE (opener via OPEN_TO_CLOSE first, then
 * closer-only keys) — NOT on membership: quotes are both openers and
 * closers, so a `CLOSERS.has(key)` pre-check strands them on the type-over
 * path and they never insert (round-2 blocker B1).
 * - An OPENER whose next char is its closer: skip over it (no `[[]…`).
 *   EXCEPTION (round-1 A-01): `{` typed right after a `{` types literally —
 *   that is `{{` opening Jinja, see the guard below.
 * - An OPENER elsewhere: insert the pair, caret between — but only where an
 *   auto-close is welcome (line start, after whitespace, after autoCloseBefore
 *   chars), so `don't` and mid-word quotes stay literal.
 * - A CLOSER-ONLY key (']' '}' ')') whose next char is itself: skip over it.
 *   Closers never insert.
 * A selection always types literally (v1: no wrap).
 */
export function pairActionAt(value: string, pos: number, end: number, key: string): PairAction | null {
  if (pos !== end) return null;
  const at = Math.max(0, Math.min(pos, value.length));
  const next = value[at];
  const closer = OPEN_TO_CLOSE.get(key);
  if (closer !== undefined) {
    // Opener (quotes included — they are their own closer).
    const prev = at > 0 ? value[at - 1] : undefined;
    // Jinja law (round-1 A-01): a '{' typed right after another '{' is
    // opening '{{' — literal insert, even when the next char is the
    // auto-inserted '}'. Skipping there ate the second brace and corrupted
    // the expression ('{} x }}'). Braces only: `[[` is not syntax anywhere
    // in Klipper, so the '[' opener-skip law stays untouched.
    if (key === '{' && prev === key) return null;
    if (next === closer) return { kind: 'skip', caret: at + 1 };
    const welcome = prev === undefined || /\s/.test(prev) || AUTO_CLOSE_BEFORE.has(prev);
    if (!welcome) return null; // prose gate: don't, mid-word quotes
    return { kind: 'insert', text: value.slice(0, at) + key + closer + value.slice(at), caret: at + 1 };
  }
  // Closer-only key: type-over only.
  return next === key ? { kind: 'skip', caret: at + 1 } : null;
}

/** Where a pair keystroke lands relative to review ghosts — the WHOLE table
 *  TextEditor's pair branch acts on, extracted so the round-1 A-02
 *  asymmetry is pinned by tests instead of prose. */
export type PairKeyDecision = 'literal' | 'refuse-unswallowed' | 'refuse-swallowed' | 'apply';

/**
 * - 'literal': no action — the browser types (selection present, gated,
 *   or not a pair position).
 * - 'refuse-unswallowed': do nothing WITHOUT preventDefault — the mutation
 *   would touch a ghost row and the native beforeinput veto answers for it
 *   (the Enter-branch law).
 * - 'refuse-swallowed': preventDefault and do nothing — a type-over needs
 *   display==live, but the key's NATIVE action is inserting the closer, so
 *   an unswallowed refusal would land a doubled char (`[]]`) on a live row
 *   where no veto exists (round-1 A-02).
 * - 'apply': preventDefault and carry out the action.
 */
export function pairKeyDecision(
  action: PairAction | null,
  ghostTouched: boolean,
  ghostsShowing: boolean,
): PairKeyDecision {
  if (!action) return 'literal';
  if (ghostTouched) return 'refuse-unswallowed';
  if (action.kind === 'skip' && ghostsShowing) return 'refuse-swallowed';
  return 'apply';
}
