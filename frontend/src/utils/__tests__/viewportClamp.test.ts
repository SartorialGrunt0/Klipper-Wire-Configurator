import { describe, expect, it } from 'vitest';
import {
  VIEWPORT_CLAMP_MARGIN,
  clampLeftToViewport,
  clampTopToViewport,
} from '../viewportClamp';

/**
 * Pure coordinate math behind the short-viewport clamp law (index.css).
 * The hook (useViewportClamp) owns the ref, the per-commit re-clamp, and
 * the resize listener; every decision about where a clamped coordinate
 * lands goes through these two functions, so the whole contract is
 * testable in node.
 */

describe('clampTopToViewport', () => {
  it('leaves a box that fits with margin to spare untouched', () => {
    expect(clampTopToViewport(100, 80, 700)).toBe(100);
  });

  it('treats an exact fit (bottom == viewport - margin) as untouched', () => {
    // 612 + 80 = 692 = 700 - 8: the boundary is a fit, not an overflow
    expect(clampTopToViewport(612, 80, 700)).toBe(612);
  });

  it('keeps an exact-fit box whose top sits inside the margin band (<= vs < pin)', () => {
    // 2 + 690 = 692 = 700 - 8: an exact fit at top=2 (inside the 8px band).
    // A `<` boundary would push it to the margin (8); the law keeps it at 2.
    // This is the discriminative case for the comparison operator (R5A-2):
    // the 612 pin above returns 612 under BOTH operators.
    expect(clampTopToViewport(2, 690, 700)).toBe(2);
  });

  it('pulls a box past the bottom edge up so its bottom sits on the margin line', () => {
    // 620 + 80 = 700 > 692 -> top = 692 - 80 = 612
    expect(clampTopToViewport(620, 80, 700)).toBe(612);
  });

  it('pins a box taller than the viewport to the top margin', () => {
    // The kl-menu ceiling keeps such boxes scrollable; the clamp only
    // guarantees the top edge is reachable.
    expect(clampTopToViewport(650, 800, 700)).toBe(VIEWPORT_CLAMP_MARGIN);
  });

  it('never pushes a box that starts off-screen above further out', () => {
    expect(clampTopToViewport(-9999, 100, 700)).toBe(-9999);
  });

  it('honours a custom margin', () => {
    expect(clampTopToViewport(620, 80, 700, 20)).toBe(600); // 700 - 20 - 80
  });
});

describe('clampLeftToViewport', () => {
  it('leaves a box that fits untouched', () => {
    expect(clampLeftToViewport(100, 140, 1600)).toBe(100);
  });

  it('pulls a right-edge overflow back inside the margin line', () => {
    // The measured straggler (R4-7): file context menu opened at the right
    // edge landed left 1588, width 140 -> right 1728 vs innerWidth 1600.
    // limit = 1600 - 8 = 1592; left = 1592 - 140 = 1452.
    expect(clampLeftToViewport(1588, 140, 1600)).toBe(1452);
  });

  it('pins a box wider than the viewport to the left margin', () => {
    expect(clampLeftToViewport(1588, 2000, 1600)).toBe(VIEWPORT_CLAMP_MARGIN);
  });

  it('never pushes a box that starts off-screen left further out', () => {
    expect(clampLeftToViewport(-9999, 220, 1600)).toBe(-9999);
  });

  it('keeps an exact-fit box whose left sits inside the margin band (<= vs < pin)', () => {
    // 2 + 690 = 692 = 700 - 8: exact fit at left=2; a `<` boundary would
    // push it to 8. Mirrors the top-axis pin (R5A-2).
    expect(clampLeftToViewport(2, 690, 700)).toBe(2);
  });
});
