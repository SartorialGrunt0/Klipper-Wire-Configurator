/**
 * Comment toggling for the text-view editor.
 *
 * Pure string/offset arithmetic mirroring textIndent.ts: the component
 * decides what to DO (which chord, which display/live space), these
 * functions pin WHAT happens. Offsets are UTF-16 string offsets matching
 * `HTMLTextAreaElement.selectionStart/selectionEnd` (textIndent.ts:9-10 law).
 */

import { lineRangeForSelection, type TextEdit } from './textIndent';

/**
 * Toggle `#` comments across every line the selection covers.
 *
 * Strip mode when every non-blank line already starts with `#`, else add
 * `# ` after each line's leading whitespace. Blank lines are never touched.
 * Caret mapping follows the outdentSelection law (textIndent.ts:128-134):
 * offsets before the marker are unchanged, offsets inside a removed marker
 * clamp to the marker position, offsets after it shift by the delta (an
 * offset exactly at the marker does not shift — strict `>`).
 *
 * The toggle is deliberately NOT round-trip for lone `#` markers: stripping
 * `#` leaves an empty line, and add mode skips empty lines.
 */
export function toggleComment(text: string, start: number, end: number): TextEdit {
  const range = lineRangeForSelection(text, start, end);
  const lo = Math.min(start, end);
  const hi = Math.max(start, end);
  const lines = text.slice(range.start, range.end).split('\n');
  const nonBlank = lines.filter((l) => l.trim().length > 0);
  const strip = nonBlank.length > 0 && nonBlank.every((l) => /^\s*#/.test(l));

  const nextLines: string[] = [];
  let beforeLo = 0; // net chars this range's changes remove/insert before `lo`
  let beforeHi = 0;
  let lineAbs = range.start;

  for (const line of lines) {
    const indentLen = line.length - line.trimStart().length;
    const markerAt = lineAbs + indentLen; // where the marker lands / leaves
    let next = line;
    let removed = 0;
    if (line.trim().length > 0) {
      if (strip) {
        const m = /^(\s*)# ?/.exec(line);
        if (m) {
          removed = m[0].length - indentLen; // 1 or 2
          next = line.slice(0, indentLen) + line.slice(indentLen + removed);
        }
      } else {
        next = line.slice(0, indentLen) + '# ' + line.slice(indentLen);
      }
    }
    if (strip) {
      if (lo > markerAt) beforeLo += Math.min(removed, lo - markerAt);
      if (hi > markerAt) beforeHi += Math.min(removed, hi - markerAt);
    } else if (next !== line) {
      if (lo > markerAt) beforeLo += 2;
      if (hi > markerAt) beforeHi += 2;
    }
    nextLines.push(next);
    lineAbs += line.length + 1;
  }

  const nextText = text.slice(0, range.start) + nextLines.join('\n') + text.slice(range.end);
  return {
    text: nextText,
    start: strip ? lo - beforeLo : lo + beforeLo,
    end: strip ? hi - beforeHi : hi + beforeHi,
  };
}
