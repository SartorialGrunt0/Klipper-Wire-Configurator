import { useCallback, useEffect, useLayoutEffect, useRef, type RefObject } from 'react';
import { clampLeftToViewport, clampTopToViewport } from '../utils/viewportClamp';

/**
 * Short-viewport law (index.css): a fixed popover contributes no page
 * scroll, so a menu anchored at the cursor — or a confirm popover anchored
 * under a node near the canvas fold — must be MEASURED after layout and
 * pulled inside the viewport. The :where(.kl-menu) ceiling caps HEIGHT;
 * this caps POSITION. A ceiling alone cannot move a short menu that
 * already fits but starts too low.
 *
 * Why the layout effect has NO dependency array: it re-runs after every
 * commit, so any write to the inline position is re-clamped. (The older
 * rationale "React rewrites the inline top on every commit" was FALSE —
 * React only writes a style property whose value changed between renders,
 * verified against react-dom's setValueForStyles in the round-4 review.
 * That is benign here: the dep-free effect re-applies the clamp itself,
 * and a clamped value is never restored by React because the prop value
 * did not change.)
 *
 * The resize listener covers the remaining stale case: the viewport
 * SHRINKING while the popover is open. React rewrites nothing (the state
 * value did not change), so without the listener the clamp would sit at
 * the old, now-invalid position until the next commit.
 *
 * `axes` selects which edges to clamp:
 *  - 'xy' — for left/top-anchored surfaces (cursor menus, node confirms);
 *  - 'y'  — for RIGHT-anchored surfaces (HardwareNode confirm popover):
 *    writing `left` there would over-constrain the box and break the
 *    right anchor (left+right+width all set -> right is ignored).
 *
 * PRECONDITION for 'xy' (R5A-3): the element must be left-anchored with a
 * determinate width. On a right/bottom-anchored element with width:auto,
 * writing `left` stretches the box, the ResizeObserver re-fires on the size
 * change, and the fixed point diverges (each pass shifts further). No
 * in-tree consumer has that shape — HardwareNode passes 'y' — but a future
 * right-anchored 'xy' consumer must add a 'right'/'bottom' axis mode first.
 */
export function useViewportClamp(
  ref: RefObject<HTMLElement | null>,
  enabled: boolean,
  axes: 'xy' | 'y' = 'xy',
): void {
  const clampNow = useCallback(() => {
    const el = ref.current;
    if (!el) return;
    const rect = el.getBoundingClientRect();
    // POSITION from the rect: .kl-menu sets transform-origin: top left, so
    // the entering-phase scale(0.95) keeps the anchor corner exact.
    // SIZE from offsetWidth/offsetHeight: those are transform-INDEPENDENT
    // layout sizes — measuring through the entering scale under-measures by
    // 5% and lands the box ~5% of its size past the margin line (measured
    // in the round-4 fix probe: right edge 1600 vs the 1592 target, i.e.
    // zero visible margin). The margin exists to be visible.
    const top = clampTopToViewport(rect.top, el.offsetHeight, window.innerHeight);
    if (top !== rect.top) el.style.top = `${top}px`;
    if (axes === 'xy') {
      const left = clampLeftToViewport(rect.left, el.offsetWidth, window.innerWidth);
      if (left !== rect.left) el.style.left = `${left}px`;
    }
  }, [ref, axes]);

  useLayoutEffect(() => {
    if (enabled) clampNow();
  });

  useEffect(() => {
    if (!enabled) return;
    window.addEventListener('resize', clampNow);
    return () => window.removeEventListener('resize', clampNow);
  }, [enabled, clampNow]);

  // The clamp must also survive layout that settles AFTER the commit that
  // opened the menu: a webfont swap (measured: Inter landing grew this menu
  // 140px -> 156px wide between two clamp runs, leaving the right edge at
  // the viewport edge with zero margin) or a scrollbar appearing. A
  // ResizeObserver re-clamps whenever the box SIZE changes, with no React
  // commit involved; position-only writes don't change size, so this cannot
  // loop. The window-resize listener above still covers viewport changes,
  // which do not resize the element.
  //
  // Attachment is idempotent PER COMMIT (no dep array): the consumer's
  // element is usually gated behind a motion mount (useDialogMotion flips
  // `mounted` in an effect), so on the commit where `enabled` goes true the
  // element does not exist yet — a one-shot effect with stable deps would
  // attach to null and never retry (probe-proven: a forced width change
  // left the clamp untouched). Each commit instead ensures the observer
  // watches exactly the current element, or nothing when disabled.
  // The cleanup runs on every re-run AND on unmount (including StrictMode's
  // simulated unmount): it disconnects AND clears the slot, so the next
  // setup re-attaches instead of early-returning on a stale identity with a
  // dead observer (R5A-1). Churn is bounded to commits while the popover is
  // open — the effect body no-ops (null === null) while disabled.
  const observerRef = useRef<ResizeObserver | null>(null);
  const observedElRef = useRef<HTMLElement | null>(null);
  useLayoutEffect(() => {
    const el = enabled ? ref.current : null;
    if (observedElRef.current === el) return;
    observerRef.current?.disconnect();
    observedElRef.current = el;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const observer = new ResizeObserver(() => clampNow());
    observer.observe(el);
    observerRef.current = observer;
    return () => {
      observerRef.current?.disconnect();
      observerRef.current = null;
      observedElRef.current = null;
    };
  });
}
