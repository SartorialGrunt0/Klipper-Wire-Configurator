// Anchor-jump policy for the config reference dialog.
//
// A short scroll is pleasant as an animation; a long one is a delay —
// smooth-scrolling across a 10k-line document takes ~0.9 s on Pi-class
// hardware (probed 2026-12-10) and the user just waits for the travel.
// Cliff's call 2026-12-11: instant jumps, animation only for short hops.

export function anchorJumpBehavior(params: {
  /** Screen-space offset from the scroll pane's top edge to the target
   *  heading's current top edge (signed; magnitude is what matters). */
  distancePx: number;
  /** Scroll pane client height — how much one screen holds. */
  viewportPx: number;
}): ScrollBehavior {
  return Math.abs(params.distancePx) > 2 * params.viewportPx ? 'auto' : 'smooth';
}
