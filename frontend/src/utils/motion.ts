/**
 * Single source of truth for UI motion durations and easings.
 *
 * These numbers drive BOTH the JS unmount timers (useDialogMotion) and the
 * CSS transitions (published as `--kl-*` custom properties on the animated
 * subtree), so the DOM and the timer can never drift — a CSS rule must read
 * the vars, never a literal duration.
 *
 * House law (mirrors kl-fold, index.css): opacity + transform only —
 * composited properties, no per-frame layout work on Pi-class hosts.
 * Exits are always faster than enters; nothing on a control exceeds ~200ms.
 */

export const MOTION = {
  /** overlay/dialog entrance */
  enterMs: 160,
  /** overlay/dialog exit ("dying panel" window, Sir-approved ~100ms) */
  exitMs: 110,
  /** small menus/popovers entrance (exit is fade-only, same duration) */
  menuMs: 130,
  /** dock fold + view swap */
  panelMs: 220,
  /** panel FOLD-AWAY: ease-in burns its first third doing nothing, so an
   *  equal duration reads slower than the unfold (measured: 50% distance at
   *  111ms vs 183ms). 150ms restores the perceptual match — house law:
   *  exits are faster than enters. */
  panelExitMs: 170,
  /** Extra mounted time past the CSS duration: backgrounded tabs silently
   *  drop frames and never fire animationend, so the timer, not an event
   *  listener, is the unmount authority. */
  exitBufferMs: 20,
} as const;

/** Fast start, gentle settle (ease-out-quint-ish). */
export const EASE_OUT = 'cubic-bezier(0.22, 1, 0.36, 1)';
/** Accelerate away (ease-in-quad): the exit should feel dismissed. */
export const EASE_IN = 'cubic-bezier(0.4, 0, 1, 1)';
/** Width folds only: a layout fold cannot wait-and-sprint like a fading
 *  panel — the idle first third reads as sluggish (measured 183ms vs 111ms
 *  to 50% distance at equal duration). Symmetric standard ease puts the
 *  half-way point where the eye expects it. */
export const EASE_FOLD = 'cubic-bezier(0.4, 0, 0.2, 1)';

/** The custom properties the [data-phase] rules in index.css read. */
export function motionVars(enterMs: number, exitMs: number): Record<string, string> {
  return {
    '--kl-enter-ms': `${enterMs}ms`,
    '--kl-exit-ms': `${exitMs}ms`,
    '--kl-enter-ease': EASE_OUT,
    '--kl-exit-ease': EASE_IN,
    '--kl-fold-ease': EASE_FOLD,
  };
}
