import { describe, it, expect } from 'vitest';
import {
  hoverRevealTransition,
  HOVER_ACTIONS_SHOW_DELAY_MS,
  type HoverRevealState,
} from '../hoverReveal';

// Policy under test (#102): showing the hover action row is DEBOUNCED
// (enter starts a timer; only the timer tick reveals); HIDING is immediate
// (leave always drops to hidden and cancels any armed timer). This is what
// stops a fast mouse sweep from flickering the actions in and out.

const hidden: HoverRevealState = { shown: false, pending: false };
const pending: HoverRevealState = { shown: false, pending: true };
const shown: HoverRevealState = { shown: true, pending: false };

describe('hoverRevealTransition', () => {
  it('enter arms the show delay from hidden', () => {
    const r = hoverRevealTransition(hidden, 'enter');
    expect(r.state).toEqual(pending);
    expect(r.armDelay).toBe(true);
    expect(r.cancelDelay).toBe(false);
  });

  it('the delay tick reveals a pending hover', () => {
    const r = hoverRevealTransition(pending, 'delayElapsed');
    expect(r.state).toEqual(shown);
    expect(r.armDelay).toBe(false);
  });

  it('leave hides immediately and cancels an armed timer', () => {
    const r = hoverRevealTransition(pending, 'leave');
    expect(r.state).toEqual(hidden);
    expect(r.cancelDelay).toBe(true);
  });

  it('leave from shown hides immediately (no delay on hide)', () => {
    const r = hoverRevealTransition(shown, 'leave');
    expect(r.state).toEqual(hidden);
    expect(r.cancelDelay).toBe(true);
  });

  it('re-enter while pending does NOT double-arm', () => {
    const r = hoverRevealTransition(pending, 'enter');
    expect(r.state).toEqual(pending);
    expect(r.armDelay).toBe(false);
  });

  it('enter while already shown is a no-op', () => {
    const r = hoverRevealTransition(shown, 'enter');
    expect(r.state).toEqual(shown);
    expect(r.armDelay).toBe(false);
  });

  it('a stray delay tick on hidden state cannot reveal', () => {
    const r = hoverRevealTransition(hidden, 'delayElapsed');
    expect(r.state).toEqual(hidden);
    expect(r.armDelay).toBe(false);
  });

  it('the show delay is in the 100-150 ms guidance band from issue #102', () => {
    expect(HOVER_ACTIONS_SHOW_DELAY_MS).toBeGreaterThanOrEqual(100);
    expect(HOVER_ACTIONS_SHOW_DELAY_MS).toBeLessThanOrEqual(150);
  });

  it('a sweep pattern settles: enter/leave/enter/leave… never reaches shown', () => {
    // The bug's shape: a fast sweep crosses boundaries faster than the delay,
    // so actions must never mount at all.
    let s: HoverRevealState = hidden;
    for (let i = 0; i < 8; i++) {
      s = hoverRevealTransition(s, 'enter').state;   // no timer tick
      s = hoverRevealTransition(s, 'leave').state;
    }
    expect(s).toEqual(hidden);
  });

  it('a settled hover reveals: enter, tick, stays shown across internal leaves of nothing', () => {
    let s = hoverRevealTransition(hidden, 'enter').state;
    s = hoverRevealTransition(s, 'delayElapsed').state;
    expect(s).toEqual(shown);
  });
});
