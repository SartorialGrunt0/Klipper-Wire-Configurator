import { displayLineToLiveLine } from './reviewDisplay';
import { lineIndexAt } from './textIndent';

export interface ViewMemory {
  /** 1-based LIVE line (a ghost-row caret maps to its anchor line). */
  line: number;
  /** In-line column — identical in display and live space (ghosts are whole
   *  lines); 0 when captured with the caret resting ON a ghost row. */
  col: number;
  scrollTop: number;
}

/**
 * Capture the caret's viewport position. Callers pass the textarea's CURRENT
 * (display) value and caret plus the ghost rows AS THEY ARE WHILE THE FILE IS
 * ON SCREEN — the conversion is only correct in that window (on a switch
 * render the ghosts are already gone, TextEditor reviewGhosts gate).
 */
export function captureViewport(
  value: string,
  caret: number,
  scrollTop: number,
  ghostDisplayLines: readonly number[],
): ViewMemory {
  const displayLine = lineIndexAt(value, caret) + 1; // 1-based
  // caret === 0 special case: String#lastIndexOf clamps a negative fromIndex
  // to 0, so a file starting with '\n' would report lineStart 1 and col -1.
  const lineStart = caret > 0 ? value.lastIndexOf('\n', caret - 1) + 1 : 0;
  // A caret resting ON a ghost row has no honest column: the offset is
  // measured through fiction (read-only law). Store 0 so the anchor line is
  // restored to its start (review B3). Off ghosts, col is identical in both
  // spaces — ghost rows are whole lines.
  const onGhost = ghostDisplayLines.includes(displayLine);
  return {
    line: displayLineToLiveLine(ghostDisplayLines, displayLine),
    col: onGhost ? 0 : caret - lineStart,
    scrollTop,
  };
}

/**
 * charPos (0-based offset into `lines`) for a memory entry landing on
 * display line `displayLine` (1-based), column clamped to the line. Null
 * when the line is past EOF (the file shrank).
 */
export function restoreOffset(
  lines: readonly string[],
  mem: ViewMemory,
  displayLine: number,
): number | null {
  if (displayLine < 1 || displayLine > lines.length) return null;
  let charPos = 0;
  for (let i = 0; i < displayLine - 1; i += 1) charPos += lines[i].length + 1;
  return charPos + Math.min(mem.col, lines[displayLine - 1].length);
}
