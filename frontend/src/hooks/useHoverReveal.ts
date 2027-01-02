import { useCallback, useEffect, useRef, useState } from 'react';
import {
  HOVER_ACTIONS_SHOW_DELAY_MS,
  hoverRevealTransition,
  type HoverRevealEvent,
  type HoverRevealState,
} from '../utils/hoverReveal';

/**
 * Wires the pure hoverReveal state machine (utils/hoverReveal, issue #102)
 * to React state + timers. Returns `shown` plus `enter`/`leave` handlers for
 * the card's onMouseEnter/onMouseLeave. Hide is immediate; show is debounced
 * by `delayMs`. The timer is cancelled on unmount.
 */
export function useHoverReveal(delayMs: number = HOVER_ACTIONS_SHOW_DELAY_MS) {
  const [reveal, setReveal] = useState<HoverRevealState>({ shown: false, pending: false });
  const stateRef = useRef(reveal);
  const timerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  // Render-time sync, deliberately: there is NO delayMs-keyed effect here, so
  // a prop change can neither re-arm the reveal nor fire a spurious enter —
  // the next event just uses the new delay. (Round-1 review note.)
  const delayRef = useRef(delayMs);
  delayRef.current = delayMs;

  const dispatch = useCallback((event: HoverRevealEvent) => {
    if (event === 'delayElapsed') timerRef.current = null; // this callback IS the timer
    const t = hoverRevealTransition(stateRef.current, event);
    if (t.cancelDelay && timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
    if (t.state !== stateRef.current) {
      stateRef.current = t.state;
      setReveal(t.state);
    }
    if (t.armDelay) {
      timerRef.current = setTimeout(() => dispatch('delayElapsed'), delayRef.current);
    }
  }, []);

  useEffect(() => () => {
    // Null the id too: timerRef !== null must always mean "a timer is armed".
    if (timerRef.current !== null) {
      clearTimeout(timerRef.current);
      timerRef.current = null;
    }
  }, []);

  return {
    shown: reveal.shown,
    enter: useCallback(() => dispatch('enter'), [dispatch]),
    leave: useCallback(() => dispatch('leave'), [dispatch]),
  };
}
