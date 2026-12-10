/**
 * Pure enter/exit state machine for conditionally-mounted overlays
 * (dialogs, menus, nested confirms).
 *
 * The DOM problem this solves: React removes a node in the same commit
 * `open` flips false, so an exit animation has nothing left to animate.
 * The machine keeps the node MOUNTED through a short `closing` phase and
 * lets the hook (`useDialogMotion`) unmount it when the CSS transition's
 * duration has elapsed.
 *
 * Phase contract (CSS: [data-phase] rules in index.css):
 *  - 'closed'   — not mounted
 *  - 'entering' — mounted at the closed styles, transitions DISABLED for
 *                 one frame; the hook flips to 'open' on the next rAF so
 *                 the transition runs (works everywhere, unlike
 *                 @starting-style)
 *  - 'open'     — mounted at rest styles
 *  - 'closing'  — mounted at the closed styles WITH transitions; the hook
 *                 unmounts at exitMs + exitBufferMs unless cancelled
 *
 * The `epoch` counts open episodes. Timers/rAF callbacks captured at an
 * old epoch are no-ops, which is what makes reopen-during-closing safe:
 * the reopen takes phase 'open' (NOT 'entering', so the transition
 * reverses mid-flight instead of snapping), and the old close timer's
 * epoch check stops it from ever unmounting the live panel.
 */

export type MotionPhase = 'closed' | 'entering' | 'open' | 'closing';

export interface MotionState {
  phase: MotionPhase;
  epoch: number;
}

export const initialMotionState = (open: boolean, instant = false): MotionState =>
  open
    ? { phase: instant ? 'open' : 'entering', epoch: 1 }
    : { phase: 'closed', epoch: 0 };

/**
 * @param instant true under prefers-reduced-motion: phase mirrors `open`
 *                directly, so no hidden node ever lingers.
 * Pure: returns `prev` (same reference) when nothing changes.
 */
export function nextMotionState(
  prev: MotionState,
  open: boolean,
  instant = false,
): MotionState {
  if (instant) {
    if (open) {
      switch (prev.phase) {
        case 'closed':
        case 'closing':
          return { phase: 'open', epoch: prev.epoch + 1 };
        case 'entering':
          return { phase: 'open', epoch: prev.epoch };
        default:
          return prev;
      }
    }
    return prev.phase === 'closed' ? prev : { phase: 'closed', epoch: prev.epoch };
  }
  switch (prev.phase) {
    case 'closed':
      return open ? { phase: 'entering', epoch: prev.epoch + 1 } : prev;
    case 'entering':
    case 'open':
      return open ? prev : { phase: 'closing', epoch: prev.epoch };
    case 'closing':
      return open ? { phase: 'open', epoch: prev.epoch + 1 } : prev;
  }
}
