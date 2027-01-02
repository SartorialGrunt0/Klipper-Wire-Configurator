import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

// Hook-level timer plumbing tests for issue #102 (review round 1, finding:
// the pure-machine tests alone cannot detect a leaked, double-armed, or
// leave-armed timer). No DOM needed: react is mocked with a tiny ref/effect
// shim so the REAL hook body runs under fake timers.

const H = vi.hoisted(() => ({
  state: { shown: false, pending: false } as any,
  history: [] as any[],
  refs: [] as any[],
  refIdx: 0,
  first: true,
  cleanup: null as null | (() => void),
}));

vi.mock('react', () => ({
  useState: (init: any) => {
    if (H.first) H.state = init;
    const api = { get shown() { return H.state.shown; }, get pending() { return H.state.pending; } };
    return [api, (v: any) => { H.state = v; H.history.push(v); }];
  },
  useRef: (init: any) => {
    const i = H.refIdx++;
    if (!(i in H.refs)) H.refs[i] = { current: init };
    return H.refs[i];
  },
  useCallback: (fn: any) => fn,
  useEffect: (fn: any) => {
    const ret = fn();
    if (H.first && typeof ret === 'function') H.cleanup = ret;
  },
}));

import { useHoverReveal } from '../useHoverReveal';

// Controller over the REAL hook body. Every action re-invokes the hook (a
// "render") so `shown` reads post-update, like a real re-render would.
function makeHook(delay?: number) {
  const call = () => {
    H.refIdx = 0;
    const r = useHoverReveal(delay as number);
    H.first = false;
    return r;
  };
  call();
  return {
    enter: () => { const r = call(); r.enter(); },
    leave: () => { const r = call(); r.leave(); },
    get shown() { return H.state.shown; },
    get pending() { return H.state.pending; },
    get timerRef() { return H.refs[1]; }, // useRef order: stateRef[0], timerRef[1], delayRef[2]
  };
}
const unmount = () => { const c = H.cleanup; if (c) c(); };
const revealed = () => H.history.some((s) => s && s.shown === true);

function reset() {
  H.state = { shown: false, pending: false };
  H.history.length = 0;
  H.refs = [];
  H.refIdx = 0;
  H.first = true;
  H.cleanup = null;
}
beforeEach(() => { vi.useFakeTimers(); reset(); });
afterEach(() => { vi.useRealTimers(); });

describe('useHoverReveal — real hook body, fake timers', () => {
  it('arms exactly one timer; re-enter while pending neither double-arms nor reveals early', () => {
    const h = makeHook();
    h.enter();
    expect(vi.getTimerCount()).toBe(1);
    h.enter();
    h.enter();
    expect(vi.getTimerCount()).toBe(1);
    expect(h.shown).toBe(false);
    vi.advanceTimersByTime(119);
    expect(h.shown).toBe(false);
    vi.advanceTimersByTime(1);
    expect(h.shown).toBe(true);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('leave during pending hides instantly, cancels, no stray tick can reveal', () => {
    const h = makeHook();
    h.enter();
    vi.advanceTimersByTime(60);
    h.leave();
    expect(h.shown).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
    vi.advanceTimersByTime(10_000);
    expect(h.shown).toBe(false);
    expect(revealed()).toBe(false);
  });

  it('a 60ms sweep across 20 cards never reveals', () => {
    const h = makeHook();
    for (let i = 0; i < 20; i++) {
      h.enter();
      vi.advanceTimersByTime(60);
      if (h.shown) throw new Error('revealed mid-sweep');
      h.leave();
    }
    vi.advanceTimersByTime(10_000);
    expect(revealed()).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('enter -> leave -> enter re-arms from the LAST enter', () => {
    const h = makeHook();
    h.enter();
    vi.advanceTimersByTime(50);
    h.leave();
    h.enter();
    expect(vi.getTimerCount()).toBe(1);
    vi.advanceTimersByTime(70);
    expect(h.shown).toBe(false);
    vi.advanceTimersByTime(50);
    expect(h.shown).toBe(true);
  });

  it('shown -> enter starts no timer; shown -> leave hides instantly', () => {
    const h = makeHook();
    h.enter();
    vi.advanceTimersByTime(200);
    expect(h.shown).toBe(true);
    h.enter();
    expect(vi.getTimerCount()).toBe(0);
    h.leave();
    expect(h.shown).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('unmount cleanup kills a pending timer and nulls the id; nothing reveals after unmount', () => {
    const h = makeHook();
    h.enter();
    expect(vi.getTimerCount()).toBe(1);
    unmount();
    expect(vi.getTimerCount()).toBe(0);
    expect(h.timerRef.current).toBeNull(); // "timerRef !== null" must mean "armed"
    vi.advanceTimersByTime(10_000);
    expect(revealed()).toBe(false);
  });

  it('leave() after unmount is safe and cannot leak a timer', () => {
    const h = makeHook();
    h.enter();
    unmount();
    h.leave();
    vi.advanceTimersByTime(10_000);
    expect(revealed()).toBe(false);
    expect(vi.getTimerCount()).toBe(0);
  });

  it('delayMs override is honored', () => {
    const h = makeHook(30);
    h.enter();
    vi.advanceTimersByTime(29);
    expect(h.shown).toBe(false);
    vi.advanceTimersByTime(2);
    expect(h.shown).toBe(true);
  });

  it('enter/leave storm: never reveals unless >=120ms passed since the last enter', () => {
    const h = makeHook();
    let lastEnter = -9999;
    let clock = 0;
    let bad = false;
    for (let i = 0; i < 200; i++) {
      const gap = (i * 37) % 201;
      clock += gap;
      vi.advanceTimersByTime(gap);
      if (h.shown && clock - lastEnter < 120) bad = true;
      if (i % 2 === 0) { lastEnter = clock; h.enter(); } else { h.leave(); }
    }
    expect(bad).toBe(false);
  });
});
