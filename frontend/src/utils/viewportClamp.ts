/**
 * Pure coordinate math for the short-viewport clamp law (index.css):
 * a fixed-position popover contributes no page scroll, so anything past
 * a viewport edge is unreachable. Given the measured position and size
 * of a mounted element, return the corrected coordinate that keeps the
 * box inside the viewport with `margin` on every reachable side.
 *
 * A box that already fits is returned untouched (the clamp never moves
 * content that is already reachable); a box taller/wider than the
 * viewport is pinned to the margin — the global :where(.kl-menu) ceiling
 * keeps such boxes scrollable, so pinning the top/left edge is enough
 * to make every control reachable.
 *
 * The hook (useViewportClamp) owns the ref, the per-commit re-clamp, and
 * the resize listener; every landing decision goes through these two
 * functions, so the whole contract is testable in node (no jsdom).
 */

export const VIEWPORT_CLAMP_MARGIN = 8;

export function clampTopToViewport(
  top: number,
  height: number,
  viewportHeight: number,
  margin = VIEWPORT_CLAMP_MARGIN,
): number {
  if (top + height <= viewportHeight - margin) return top;
  return Math.max(margin, viewportHeight - margin - height);
}

export function clampLeftToViewport(
  left: number,
  width: number,
  viewportWidth: number,
  margin = VIEWPORT_CLAMP_MARGIN,
): number {
  if (left + width <= viewportWidth - margin) return left;
  return Math.max(margin, viewportWidth - margin - width);
}
