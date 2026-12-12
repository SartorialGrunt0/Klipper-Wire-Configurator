import { describe, expect, it } from 'vitest';
import {
  initialMotionState,
  nextMotionState,
  shouldPublishDockHost,
  type MotionState,
} from '../dialogMotion';

/**
 * Pure state machine behind dialog/menu enter-exit. The hook
 * (useDialogMotion) owns timers and rAF; everything they decide goes
 * through these two functions, so the whole close/reopen/cancel contract
 * is testable in node.
 */

const S = (phase: MotionState['phase'], epoch = 1): MotionState => ({ phase, epoch });

describe('initialMotionState', () => {
  it('mounting with open=true starts an entering episode', () => {
    expect(initialMotionState(true)).toEqual({ phase: 'entering', epoch: 1 });
  });
  it('mounting with open=false is closed at epoch 0', () => {
    expect(initialMotionState(false)).toEqual({ phase: 'closed', epoch: 0 });
  });
});

describe('nextMotionState — normal durations', () => {
  it('closed + open starts entering with a fresh epoch', () => {
    expect(nextMotionState(S('closed', 0), true)).toEqual({ phase: 'entering', epoch: 1 });
  });

  it('entering stays entering while open stays true', () => {
    const prev = S('entering', 2);
    expect(nextMotionState(prev, true)).toBe(prev);
  });

  it('entering + close starts closing WITHOUT an epoch bump', () => {
    // The pending enter→open rAF flip belongs to this same episode and
    // must be superseded by the closing state, not epoch-guarded away.
    expect(nextMotionState(S('entering', 2), false)).toEqual({ phase: 'closing', epoch: 2 });
  });

  it('open + close starts closing keeping the epoch', () => {
    expect(nextMotionState(S('open', 3), false)).toEqual({ phase: 'closing', epoch: 3 });
  });

  it('closing + reopen goes straight to open, NOT entering', () => {
    // 'entering' paints the closed styles with transitions disabled, which
    // would snap a mid-fade node to invisible before fading back in.
    // Jumping to 'open' lets the transition reverse from current values.
    const next = nextMotionState(S('closing', 4), true);
    expect(next.phase).toBe('open');
  });

  it('reopen bumps the epoch so the old close timer cannot unmount', () => {
    const next = nextMotionState(S('closing', 4), true);
    expect(next.epoch).toBe(5);
  });

  it('closing stays closing while open stays false', () => {
    const prev = S('closing', 1);
    expect(nextMotionState(prev, false)).toBe(prev);
  });

  it('open/open and closed/closed are identity (no re-render churn)', () => {
    const openPrev = S('open', 7);
    expect(nextMotionState(openPrev, true)).toBe(openPrev);
    const closedPrev = S('closed', 0);
    expect(nextMotionState(closedPrev, false)).toBe(closedPrev);
  });

  it('epochs increase monotonically across an open/close/reopen cycle', () => {
    let s = initialMotionState(true);
    s = nextMotionState(s, false);
    s = nextMotionState(s, true);
    s = nextMotionState(s, false);
    expect(s).toEqual({ phase: 'closing', epoch: 2 });
  });
});

describe('nextMotionState — reduced motion (instant)', () => {
  it('open mirrors to open (never enters the entering phase)', () => {
    expect(nextMotionState(S('closed', 0), true, true).phase).toBe('open');
  });
  it('close mirrors to closed (never enters the closing phase)', () => {
    expect(nextMotionState(S('open', 1), false, true).phase).toBe('closed');
  });
  it('a closed target fully unmounts immediately, no phantom node', () => {
    const s = nextMotionState(S('open', 1), false, true);
    expect(s.phase).toBe('closed');
  });
  it('reduced motion completes an already-entering node to open', () => {
    // The OS preference can flip mid-episode; 'entering' paints the closed
    // styles, so a stuck entering node under reduced motion is invisible.
    expect(nextMotionState(S('entering', 1), true, true)).toEqual({ phase: 'open', epoch: 1 });
  });
  it('initialMotionState honors instant (reduced-motion mount)', () => {
    expect(initialMotionState(true, true)).toEqual({ phase: 'open', epoch: 1 });
  });
});

describe('shouldPublishDockHost', () => {
  // The fold/unfold blank-dock defect (2026-12-11) was exactly the (true,
  // false) cell: showPanel flips true one commit before the dock node
  // exists, and registering on that commit strands dockHost null forever.
  it('never publishes while folded or unconfigured', () => {
    expect(shouldPublishDockHost(false, true)).toBe(false);
    expect(shouldPublishDockHost(false, false)).toBe(false);
  });
  it('never publishes on the commit before the node mounts', () => {
    expect(shouldPublishDockHost(true, false)).toBe(false);
  });
  it('publishes exactly when the panel shows and the node exists', () => {
    expect(shouldPublishDockHost(true, true)).toBe(true);
  });
});
