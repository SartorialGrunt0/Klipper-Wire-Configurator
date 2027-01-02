/**
 * Hover-reveal policy (issue #102).
 *
 * Graph node cards reveal their copy/delete actions on hover. Mounted
 * in-flow and toggled raw, that mount/unmount is a LAYOUT EVENT: the header
 * row's content height changes and the header text + React Flow handle dots
 * bounce vertically on every card-boundary crossing during a mouse sweep.
 *
 * The layout half is fixed by rendering the actions into an
 * absolutely-positioned overlay (.kwc-node-actions-overlay). This module is
 * the timing half: SHOWING is debounced (enter arms a delay; only the timer
 * tick reveals), HIDING is immediate. A sweep faster than the delay therefore
 * never mounts the actions at all, while holding still still reveals.
 *
 * The state machine is pure so the sweep-settling law is testable in node.
 */

export const HOVER_ACTIONS_SHOW_DELAY_MS = 120;

export interface HoverRevealState {
  /** Actions are visible. */
  shown: boolean;
  /** Pointer is inside the card and the show-delay timer is armed. */
  pending: boolean;
}

export type HoverRevealEvent = 'enter' | 'leave' | 'delayElapsed';

export interface HoverRevealTransition {
  state: HoverRevealState;
  /** Caller must (re)arm the show-delay timer. */
  armDelay: boolean;
  /** Caller must cancel any armed timer. */
  cancelDelay: boolean;
}

export function hoverRevealTransition(
  state: HoverRevealState,
  event: HoverRevealEvent,
): HoverRevealTransition {
  switch (event) {
    case 'leave':
      // Hide is never delayed — and a pending reveal must die with the hover.
      return { state: { shown: false, pending: false }, armDelay: false, cancelDelay: true };
    case 'enter':
      // Already shown (or arming): never re-arm. The `state.shown` branch
      // makes a spurious 'enter' on a shown card return state unchanged.
      if (state.shown) return { state, armDelay: false, cancelDelay: false };
      if (state.pending) return { state, armDelay: false, cancelDelay: false }; // already armed
      return { state: { shown: false, pending: true }, armDelay: true, cancelDelay: false };
    case 'delayElapsed':
      if (!state.pending) return { state, armDelay: false, cancelDelay: false }; // stray tick
      return { state: { shown: true, pending: false }, armDelay: false, cancelDelay: false };
  }
}
