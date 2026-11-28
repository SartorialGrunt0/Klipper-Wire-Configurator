import { useEffect, useMemo, useState, type CSSProperties } from 'react';
import {
  initialMotionState,
  nextMotionState,
  type MotionPhase,
} from '../utils/dialogMotion';
import { MOTION, motionVars } from '../utils/motion';

/** What a motion-aware component (Modal, a menu div) needs to render. */
export interface DialogMotion {
  /** Keep the node in the tree only while true: `{m.mounted && <X motion={m}/>}`. */
  mounted: boolean;
  phase: MotionPhase;
  /** Spread onto the animated subtree root; publishes --kl-* duration vars
   *  so CSS and the unmount timer share one source. */
  vars: CSSProperties;
}

/**
 * Bridges the pure dialogMotion machine to timers/rAF for one
 * conditionally-mounted overlay.
 *
 * Call site shape (parent owns the open boolean):
 *   const m = useDialogMotion(showImport);
 *   {m.mounted && <ImportDialog motion={m} onClose={() => setShowImport(false)} />}
 *
 * Every close path (backdrop, buttons, Escape) just flips the parent's
 * `open` — the machine reacts to the boolean, not to an intercepted call,
 * so no close path can bypass the exit.
 *
 * Unmount authority is a setTimeout, never animationend: a backgrounded
 * tab throttles timers but never fires transition events reliably, and a
 * missed event would strand a full-screen invisible backdrop over the app.
 */
export function useDialogMotion(
  open: boolean,
  opts?: { enterMs?: number; exitMs?: number },
): DialogMotion {
  const enterMs = opts?.enterMs ?? MOTION.enterMs;
  const exitMs = opts?.exitMs ?? MOTION.exitMs;
  const [reduced, setReduced] = useState(() =>
    typeof window !== 'undefined'
      ? window.matchMedia('(prefers-reduced-motion: reduce)').matches
      : true,
  );
  const [state, setState] = useState(() => initialMotionState(open, reduced));

  useEffect(() => {
    const mq = window.matchMedia('(prefers-reduced-motion: reduce)');
    const onChange = (e: MediaQueryListEvent) => setReduced(e.matches);
    mq.addEventListener('change', onChange);
    return () => mq.removeEventListener('change', onChange);
  }, []);

  // Target changes drive the machine (state updater form so rapid
  // open/close pairs compose instead of racing stale snapshots).
  useEffect(() => {
    setState((prev) => nextMotionState(prev, open, reduced));
  }, [open, reduced]);

  // entering -> open: one rAF so the closed styles paint first and the
  // transition has a start value. Epoch guard: if a close raced in, this
  // flip must not resurrect an open phase on a closing node.
  useEffect(() => {
    if (state.phase !== 'entering') return;
    const raf = requestAnimationFrame(() =>
      setState((prev) =>
        prev.phase === 'entering' && prev.epoch === state.epoch
          ? { phase: 'open', epoch: prev.epoch }
          : prev,
      ),
    );
    return () => cancelAnimationFrame(raf);
  }, [state.phase, state.epoch]);

  // closing -> closed: the timer, not an event listener, is the authority.
  useEffect(() => {
    if (state.phase !== 'closing') return;
    const t = setTimeout(
      () =>
        setState((prev) =>
          prev.phase === 'closing' && prev.epoch === state.epoch
            ? { phase: 'closed', epoch: prev.epoch }
            : prev,
        ),
      exitMs + MOTION.exitBufferMs,
    );
    return () => clearTimeout(t);
  }, [state.phase, state.epoch, exitMs]);

  const vars = useMemo(
    () =>
      motionVars(reduced ? 0 : enterMs, reduced ? 0 : exitMs) as unknown as CSSProperties,
    [reduced, enterMs, exitMs],
  );

  return { mounted: state.phase !== 'closed', phase: state.phase, vars };
}
